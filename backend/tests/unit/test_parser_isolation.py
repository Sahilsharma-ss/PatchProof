"""
Per-file extraction budgets (app/services/parser/isolation.py): a file that does not finish in time is killed, the
repository scan goes on, and nothing is left running. These tests start real worker processes.

HOSTILE is a syntax-invalid file whose error recovery makes extraction quadratic: about 20 s unbudgeted (measured in M1
closure: 12.6 s at 64 KB, 4x per doubling), so a budget of 1-2 s is exceeded with a wide margin.
"""
import os
import pickle
import signal
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from app.services.parser import isolation
from app.services.parser.isolation import (CRASH_PREFIX, TIMEOUT_PREFIX, ExtractionBudget, ExtractionBudgetExceeded,
                                           IsolatedExtractor, loads_reply, resolve_budget)
from app.services.parser.models.parser_models import FileInfo
from app.services.parser.parser_manager import ParserManager

HOSTILE = ">" + "x&" * 40_000 + ">\n"


def make_repo(root: Path, files: dict[str, str]) -> list[tuple[Path, str]]:
    items = []
    for name, text in files.items():
        (root / name).write_text(text)
        items.append((root / name, "javascript" if name.endswith(".jsx") else "python"))
    return items


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class TestBudgetConfiguration(unittest.TestCase):
    def test_defaults_and_switch_off(self):
        b = resolve_budget({})
        self.assertEqual((b.timeout_seconds, b.workers, b.max_worker_losses), (30.0, 1, 25))
        for off in ("off", "0", "false", "NO", " Off "):
            self.assertIsNone(resolve_budget({"PARSER_ISOLATION": off}))

    def test_values_come_from_the_environment(self):
        b = resolve_budget({"PARSER_FILE_TIMEOUT_SECONDS": "2.5", "PARSER_WORKERS": "3", "PARSER_MAX_WORKER_LOSSES": "4"})
        self.assertEqual((b.timeout_seconds, b.workers, b.max_worker_losses), (2.5, 3, 4))

    def test_invalid_values_are_rejected_loudly(self):
        for env in ({"PARSER_FILE_TIMEOUT_SECONDS": "soon"}, {"PARSER_FILE_TIMEOUT_SECONDS": "0"},
                    {"PARSER_FILE_TIMEOUT_SECONDS": "-3"}, {"PARSER_WORKERS": "0"}, {"PARSER_WORKERS": "999"},
                    {"PARSER_MAX_WORKER_LOSSES": "0"}):
            with self.assertRaises(ValueError, msg=env):
                resolve_budget(env)


class TestTimeoutEnforcement(unittest.TestCase):
    def test_a_hostile_file_is_killed_at_its_budget_and_the_other_files_are_extracted(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"a.py": "def a():\n    return 1\n", "hostile.jsx": HOSTILE,
                                        "z.py": "def z():\n    return 2\n"})
            started = time.monotonic()
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=1.5), d) as iso:
                infos = iso.extract_many(items)
                stats = iso.stats
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 8)                                          # unbudgeted: ~20 s for the hostile file alone
        self.assertEqual([i.relative_path for i in infos], ["a.py", "hostile.jsx", "z.py"])    # order is kept
        self.assertIsNone(infos[0].parse_error)
        self.assertIsNone(infos[2].parse_error)
        self.assertEqual([s.name for s in infos[0].symbols] + [s.name for s in infos[2].symbols], ["a", "z"])
        self.assertTrue(infos[1].parse_error.startswith(TIMEOUT_PREFIX), infos[1].parse_error)
        self.assertEqual((stats.timeouts, stats.crashes, stats.files), (1, 0, 3))
        self.assertEqual(stats.workers_started, 2)                           # the killed worker was replaced

    def test_the_timed_out_file_has_no_extracted_content_and_names_its_language(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"hostile.jsx": HOSTILE})
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=1), d) as iso:
                (info,) = iso.extract_many(items)
        self.assertEqual((info.language, info.symbols, info.imports, info.content_hash), ("javascript", [], [], ""))

    def test_parallel_workers_enforce_their_budgets_concurrently(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"h1.jsx": HOSTILE, "h2.jsx": HOSTILE, "ok.py": "def f():\n    return 1\n"})
            started = time.monotonic()
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=2, workers=2), d) as iso:
                infos = iso.extract_many(items)
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 3.9)                                        # two budgets in parallel, not back to back
        self.assertEqual([bool(i.parse_error) for i in infos], [True, True, False])

    def test_a_normal_file_is_unchanged_by_isolation(self):
        src = "import os\n\n\ndef f(a, b=1):\n    return os.path.join(a, str(b))\n\n\nclass C:\n    def m(self):\n        return f(1)\n"
        with TemporaryDirectory() as d:
            (Path(d) / "m.py").write_text(src)
            direct = ParserManager(repo_root=d).parse_repository().files[0]
            isolated = ParserManager(repo_root=d, budget=ExtractionBudget(timeout_seconds=20)).parse_repository()
        self.assertEqual(isolated.files[0], direct)                          # dataclass equality: every field
        self.assertTrue(isolated.extraction["isolated"])


class TestWorkerRecovery(unittest.TestCase):
    def test_a_worker_that_died_while_idle_is_replaced_without_blaming_a_file(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"a.py": "def a():\n    return 1\n"})
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=10), d) as iso:
                iso.extract_many(items)
                (worker,) = list(iso._workers)
                os.kill(worker.proc.pid, signal.SIGKILL)
                worker.proc.wait()
                (info,) = iso.extract_many(items)
                self.assertIsNone(info.parse_error)
                self.assertEqual((iso.stats.timeouts, iso.stats.crashes, iso.stats.workers_started), (0, 0, 2))

    def test_a_worker_killed_during_a_file_is_reported_and_the_next_file_still_works(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"hostile.jsx": HOSTILE, "z.py": "def z():\n    return 2\n"})
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=30), d) as iso:
                def kill_soon():
                    time.sleep(0.8)
                    for w in list(iso._workers):
                        os.kill(w.proc.pid, signal.SIGKILL)
                threading.Thread(target=kill_soon, daemon=True).start()
                started = time.monotonic()
                infos = iso.extract_many(items)
                self.assertLess(time.monotonic() - started, 10)
                self.assertTrue(infos[0].parse_error.startswith(CRASH_PREFIX), infos[0].parse_error)
                self.assertIsNone(infos[1].parse_error)
                self.assertEqual((iso.stats.timeouts, iso.stats.crashes), (0, 1))

    def test_a_forbidden_reply_is_a_crash_not_code_execution(self):
        with TemporaryDirectory() as d:
            marker = Path(d) / "executed"

            class Evil:
                def __reduce__(self):
                    return os.system, (f"touch {marker}",)

            with self.assertRaises(pickle.UnpicklingError):
                loads_reply(pickle.dumps(("ok", Evil())))
            self.assertFalse(marker.exists())
            with self.assertRaises(pickle.UnpicklingError):
                loads_reply(pickle.dumps(("ok", {"not": "a FileInfo"})))
            good = FileInfo(file_path="a.py", language="python", relative_path="a.py")
            self.assertEqual(loads_reply(pickle.dumps(("ok", good), protocol=5)), good)

    def test_a_worker_gets_no_secrets_from_the_environment(self):
        captured = {}
        real_popen = isolation.subprocess.Popen

        def spy(*args, **kwargs):
            captured.update(kwargs["env"])
            return real_popen(*args, **kwargs)

        with mock.patch.dict(os.environ, {"DATABASE_URL": "postgresql://secret", "GITHUB_APP_PRIVATE_KEY": "pem",
                                          "GITHUB_CLIENT_SECRET": "s"}):
            with mock.patch.object(isolation.subprocess, "Popen", spy), TemporaryDirectory() as d:
                items = make_repo(Path(d), {"a.py": "x = 1\n"})
                with IsolatedExtractor(ExtractionBudget(timeout_seconds=10), d) as iso:
                    iso.extract_many(items)
        self.assertFalse({"DATABASE_URL", "GITHUB_APP_PRIVATE_KEY", "GITHUB_CLIENT_SECRET"} & set(captured))
        self.assertEqual(captured["PYTHONPATH"], str(isolation.BACKEND_ROOT))


class TestCleanup(unittest.TestCase):
    def _assert_all_gone(self, workers):
        self.assertTrue(workers)
        for w in workers:
            self.assertIsNotNone(w.proc.poll(), "worker was not reaped")
            self.assertFalse(alive(w.proc.pid), "worker process still exists")

    def test_no_worker_survives_the_context(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"a.py": "x = 1\n", "hostile.jsx": HOSTILE})
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=1, workers=2), d) as iso:
                iso.extract_many(items)
                seen = list(iso._workers)
                started_total = iso.stats.workers_started
            self._assert_all_gone(seen)
            self.assertEqual(iso._workers, [])
            self.assertGreaterEqual(started_total, 2)

    def test_no_worker_survives_an_exception_in_the_body(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"a.py": "x = 1\n"})
            seen = []
            with self.assertRaises(RuntimeError):
                with IsolatedExtractor(ExtractionBudget(timeout_seconds=10), d) as iso:
                    iso.extract_many(items)
                    seen = list(iso._workers)
                    raise RuntimeError("boom")
            self._assert_all_gone(seen)

    def test_a_killed_hostile_worker_is_reaped_at_once(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {"hostile.jsx": HOSTILE})
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=1), d) as iso:
                pids = []
                real_discard = iso._discard

                def spy(worker):
                    pids.append(worker.proc.pid)
                    real_discard(worker)
                    self.assertFalse(alive(worker.proc.pid))              # gone and reaped before the next file starts
                iso._discard = spy
                iso.extract_many(items)
            self.assertEqual(len(pids), 1)

    def test_a_worker_whose_parent_disappears_exits_by_itself(self):
        worker = isolation._Worker()
        pid = worker.proc.pid
        worker.proc.stdin.close()                                          # what the kernel does when the parent dies
        self.assertEqual(worker.proc.wait(timeout=10), 0)
        worker.kill()
        self.assertFalse(alive(pid))


class TestLossLimit(unittest.TestCase):
    def test_a_repository_full_of_hostile_files_is_abandoned_instead_of_running_for_hours(self):
        with TemporaryDirectory() as d:
            items = make_repo(Path(d), {f"h{i}.jsx": HOSTILE for i in range(6)})
            started = time.monotonic()
            with IsolatedExtractor(ExtractionBudget(timeout_seconds=1, max_worker_losses=2), d) as iso:
                with self.assertRaises(ExtractionBudgetExceeded):
                    iso.extract_many(items)
                seen = list(iso._workers)
            self.assertLess(time.monotonic() - started, 6)                 # 2 budgets, not 6
            for w in seen:
                self.assertFalse(alive(w.proc.pid))


class TestParserManagerIntegration(unittest.TestCase):
    def test_a_budget_needs_the_default_extractors(self):
        with TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text("x = 1\n")
            manager = ParserManager(repo_root=d, budget=ExtractionBudget(timeout_seconds=5))
            manager.register(manager.get_extractor("python"))
            with self.assertRaises(ValueError):
                manager.parse_repository()

    def test_without_a_budget_nothing_is_isolated(self):
        with TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text("x = 1\n")
            result = ParserManager(repo_root=d).parse_repository()
        self.assertEqual(result.extraction, {})

    def test_non_serialisable_extractor_options_fail_before_any_worker_starts(self):
        with TemporaryDirectory() as d:
            with self.assertRaises(TypeError):
                IsolatedExtractor(ExtractionBudget(timeout_seconds=5), d, {"bad": object()})


if __name__ == "__main__":
    unittest.main()
