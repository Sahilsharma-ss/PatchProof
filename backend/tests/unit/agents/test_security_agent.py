"""
The Security Agent: gate (skip decision), focus hints, attack-path checks, and the agent loop with a scripted provider.
No database, no network, no API call.
"""
import unittest
import uuid
from contextlib import contextmanager
from types import SimpleNamespace as NS

from app.agents.context.budget import ContextBudget
from app.agents.context.builder import InitialContext
from app.agents.context.render import render_context
from app.agents.core.contracts import AgentOutcome, AgentRunContext, RunStatus
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.llm.pricing import PriceBook, _p
from app.agents.logic.evidence import SeenSources, review_submission
from app.agents.orchestration.registry import create_agents
from app.agents.security import SKIPPED, SecurityAgent
from app.agents.security.focus import MAX_HINTS, find_hints, render_focus, render_prior
from app.agents.security.gate import code_equivalent, decide
from app.agents.security.schemas import SUBMIT_SCHEMA, build_security_finding, check_security_finding
from app.agents.usage.guard import UsageGuard
from app.agents.usage.metered import MemoryRecorder, MeteredProvider
from app.retrieval.pr_schemas import ChangedFile
from app.retrieval.review_context import ReviewContext, ReviewSymbol
from app.retrieval.schemas import ParseQuality
from tests.unit.agents.test_logic_agent import PINS, SUMMARY, unlimited

BASE_SEARCH = ('def search(request, db):\n'
               '    name = request.args.get("name")\n'
               '    return db.execute("SELECT * FROM users WHERE name = %s", (name,))\n')
PR_SEARCH = ('def search(request, db):\n'
             '    name = request.args.get("name")\n'
             '    return db.execute(f"SELECT * FROM users WHERE name = \'{name}\'")\n')
ADMIN_BASE = ('@login_required\n'
              'def delete_user(user_id):\n'
              '    return db.delete(user_id)\n')
ADMIN_PR = ('def delete_user(user_id):\n'
            '    return db.delete(user_id)\n')


def cfile(path, change="MODIFIED", old_path=None, language=None):
    return ChangedFile(path=path, change=change, old_path=old_path, language=language,
                       parse=ParseQuality(status="PARSED", complete=True))


def context(files, symbols=(), total=None, render=True):
    b = ReviewContext(pr_number=3, changed_files=list(files), changed_files_total=total if total is not None else len(files),
                      changed_test_files=[], symbols=list(symbols), symbols_total=len(symbols), omitted_symbols=0,
                      impact_nodes=[], impact_available=False, truncated=False)
    ctx = InitialContext(pins=PINS, repository="acme/shop", summary=SUMMARY, bundle=b, budget=ContextBudget(max_tokens=20_000),
                         build_ms=3)
    if render:
        ctx.text = render_context(ctx)
    return ctx


def search_symbol(**over):
    kw = dict(symbol_id="pr-search", base_symbol_id="base-search", qualified_name="search", symbol_type="function",
              path="app/search.py", change="BODY_CHANGED", source=PR_SEARCH, source_start_line=1, source_end_line=3,
              base_source=BASE_SEARCH, base_source_start_line=1, base_source_end_line=3)
    kw.update(over)
    return ReviewSymbol(**kw)


B, H = "b" * 40, "a" * 40                          # PINS: base_commit_sha, head_sha


class FakeGit:
    """GitView double: `changed` = [(status, path)], `files` = {(sha, path): text}; None simulates a git failure."""
    def __init__(self, changed, files=None, fail_show=()):
        self._changed, self.files, self.fail_show, self.calls = changed, files or {}, set(fail_show), []

    def changed(self, base, head):
        self.calls.append(("changed", base, head))
        return self._changed

    def show(self, sha, path):
        self.calls.append(("show", sha, path))
        return None if path in self.fail_show else self.files.get((sha, path))


class Pinned:
    """Only what the gate and the agent read from a PinnedPr: pins (and read(), unused by these tests)."""
    def __init__(self):
        self.pins, self.access = PINS, NS(full_name="acme/shop")

    @contextmanager
    def read(self):
        yield NS(pr=None, base=None, db=None)


def versions(path, before, after):
    return {(B, path): before, (H, path): after}


# --------------------------------------------------------------------------------------------------------------- gate

class TestGate(unittest.TestCase):
    def gate(self, changed, files=None, **kw):
        git = FakeGit(changed, files, **kw)
        return decide(context([], render=False), Pinned(), git=git), git

    def test_docs_styling_and_images_only_are_skipped_without_reading_anything(self):
        d, git = self.gate([("M", "README.md"), ("A", "docs/guide.rst"), ("M", "static/site.css"), ("D", "img/logo.png"),
                            ("M", "LICENSE"), ("M", "LICENSE.txt"), ("A", "docs/notes.txt")])
        self.assertTrue(d.skip, d.reason)
        self.assertEqual([c[0] for c in git.calls], ["changed"])             # no file content read
        self.assertEqual({f.why for f in d.files}, {"documentation", "styling", "image"})
        self.assertEqual(git.calls[0], ("changed", B, H))                     # the pinned base against the pinned head

    def test_python_comment_formatting_or_docstring_only_is_skipped(self):
        files = {**versions("a.py", "def f(x):\n    return x+1\n", "# adds one\ndef f( x ):\n    return x + 1  # simple\n"),
                 **versions("b.py", "def g():\n    return 1\n", 'def g():\n    """Explains g."""\n    return 1\n')}
        d, _ = self.gate([("M", "a.py"), ("M", "b.py")], files)
        self.assertTrue(d.skip, d.reason)
        self.assertEqual([f.why for f in d.files], ["comments and formatting only", "docstrings, comments and formatting only"])

    def test_javascript_comment_and_formatting_only_is_skipped(self):
        self.assertEqual(code_equivalent("a.js", "javascript", "function f(a){return a+1}\n",
                                         "// one more\nfunction f(a) {\n  return a + 1 // sum\n}\n"),
                         "comments and formatting only")

    def test_javascript_optional_semicolons_are_formatting_but_a_statement_split_is_not(self):
        base = "export function clamp(v,lo,hi){ if(v<lo){return lo} return v }\n"
        self.assertEqual(code_equivalent("c.js", "javascript", base,
                                         "export function clamp(v, lo, hi) {\n  if (v < lo) {\n    return lo;\n  }\n  return v;\n}\n"),
                         "comments, optional semicolons and formatting only")
        # automatic semicolon insertion: "return" alone on a line returns undefined; the structure changes, so it is code
        self.assertIsNone(code_equivalent("f.js", "javascript", "function f(){ return a }\n", "function f(){ return\n a }\n"))
        self.assertIsNone(code_equivalent("f.ts", "typescript", "const a = 1;\n", "const a = 2;\n"))

    def test_a_dependency_change_next_to_a_comment_change_runs(self):
        # the file the knowledge base does not index must still be seen: git lists it
        files = versions("app/users.py", "x = 1\n", "# note\nx = 1\n")
        d, _ = self.gate([("M", "requirements.txt"), ("M", "app/users.py")], files)
        self.assertFalse(d.skip)
        self.assertEqual([(f.path, f.verdict) for f in d.files], [("requirements.txt", "RUN"), ("app/users.py", "INERT")])

    def test_a_real_code_change_runs(self):
        d, _ = self.gate([("M", "README.md"), ("M", "app/search.py")], versions("app/search.py", BASE_SEARCH, PR_SEARCH))
        self.assertFalse(d.skip)
        self.assertEqual([f.verdict for f in d.files], ["INERT", "RUN"])
        self.assertIn("1 of 2 changed file(s) can affect security", d.reason)

    def test_a_string_change_is_a_code_change(self):
        self.assertIsNone(code_equivalent("a.py", "python", 'Q = "SELECT 1"\n', 'Q = "SELECT 2"\n'))

    def test_risky_file_types_always_run(self):
        for path in ("index.html", "icon.svg", "package.json", "requirements.txt", "constraints.txt", "robots.txt",
                     "config.yaml", ".env", "Dockerfile", ".github/workflows/deploy.yml", "migrations/0002.sql",
                     "templates/page.jinja", "build.gradle"):
            with self.subTest(path=path):
                self.assertFalse(self.gate([("M", path)])[0].skip)

    def test_added_deleted_or_type_changed_code_runs(self):
        for status in ("A", "D", "T"):
            with self.subTest(status=status):
                self.assertFalse(self.gate([(status, "auth.py")])[0].skip)
        # a rename is a delete plus an add (--no-renames): renaming code to a .md deletes code
        self.assertFalse(self.gate([("D", "auth.py"), ("A", "notes.md")])[0].skip)

    def test_when_it_cannot_decide_it_runs(self):
        same = versions("a.py", "x = 1\n", "x = 1\n")
        self.assertIn("git could not list", self.gate(None)[0].reason)                                 # no clone / no commits
        self.assertFalse(self.gate([])[0].skip)                                                          # nothing listed
        self.assertFalse(self.gate([("M", "a.py")], same, fail_show={"a.py"})[0].skip)                   # unreadable / too large
        self.assertFalse(self.gate([("M", "a.py")], versions("a.py", "x = (\n", "x = (\n"))[0].skip)   # syntax error
        self.assertFalse(self.gate([("M", f"d{i}.md") for i in range(1001)])[0].skip)                    # too many files
        unknown = Pinned()
        unknown.pins = NS(base_commit_sha=None, head_sha=H)
        self.assertFalse(decide(context([], render=False), unknown, git=FakeGit([("M", "README.md")])).skip)

        class Boom(FakeGit):
            def changed(self, base, head):
                raise RuntimeError("git exploded")
        d = decide(context([], render=False), Pinned(), git=Boom([]))
        self.assertFalse(d.skip)
        self.assertIn("could not be classified (RuntimeError)", d.reason)


class TestGitView(unittest.TestCase):
    """GitView against a real temporary repository: the files the index never sees are listed too."""

    def test_lists_every_changed_file_and_reads_both_versions(self):
        import subprocess
        import tempfile
        from pathlib import Path

        from app.agents.security.gate import GitView
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            run = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, text=True).stdout.strip()  # noqa: E731
            run("init", "-q")
            run("config", "user.email", "t@example.invalid")
            run("config", "user.name", "t")
            (repo / "app.py").write_text("x = 1\n")
            (repo / "requirements.txt").write_text("flask==3.0\n")
            run("add", "-A")
            run("commit", "-qm", "base")
            base = run("rev-parse", "HEAD")
            (repo / "app.py").write_text("# comment\nx = 1\n")
            (repo / "requirements.txt").write_text("flask==3.1\n")
            (repo / ".github").mkdir()
            (repo / ".github" / "ci.yml").write_text("on: push\n")
            run("add", "-A")
            run("commit", "-qm", "pr")
            head = run("rev-parse", "HEAD")
            g = GitView(repo)
            self.assertEqual(sorted(g.changed(base, head)), [("A", ".github/ci.yml"), ("M", "app.py"), ("M", "requirements.txt")])
            self.assertEqual((g.show(base, "app.py"), g.show(head, "app.py")), ("x = 1\n", "# comment\nx = 1\n"))
            self.assertIsNone(g.show(base, ".github/ci.yml"))                  # not in that commit
            self.assertIsNone(g.changed(base, "f" * 40))                         # unknown commit: git fails, no exception
            d2 = decide(context([], render=False), NS(pins=NS(base_commit_sha=base, head_sha=head)), git=g)
            self.assertFalse(d2.skip)
            self.assertEqual({f.path: f.verdict for f in d2.files},
                             {".github/ci.yml": "RUN", "app.py": "INERT", "requirements.txt": "RUN"})
        self.assertIsNone(GitView(Path(d) / "nope").changed("a" * 40, "b" * 40))  # no clone at all


# --------------------------------------------------------------------------------------------------------------- focus

class TestFocus(unittest.TestCase):
    def test_hits_only_changed_lines_with_file_line_numbers(self):
        h = find_hints(context([cfile("app/search.py")], [search_symbol(source_start_line=10, base_source_start_line=10)]))
        self.assertEqual([(x.label, x.line, x.version) for x in h.hints], [("query built from text", 12, "pr")])
        self.assertNotIn("user input", {x.label for x in h.hints})            # line 11 is unchanged: not a lead of this PR

    def test_a_removed_protection_is_a_lead(self):
        sym = ReviewSymbol(symbol_id="pr-del", base_symbol_id="base-del", qualified_name="delete_user", symbol_type="function",
                           path="app/admin/views.py", change="CONTRACT_CHANGED", source=ADMIN_PR, source_start_line=1,
                           source_end_line=2, base_source=ADMIN_BASE, base_source_start_line=1, base_source_end_line=3)
        h = find_hints(context([cfile("app/admin/views.py")], [sym]))
        self.assertIn(("removed protection", 1, "base"), [(x.label, x.line, x.version) for x in h.hints])
        self.assertEqual(h.sensitive_files, ["app/admin/views.py"])
        self.assertIn("[removed protection] app/admin/views.py:1 (removed from base): @login_required", render_focus(h))

    def test_symbols_whose_source_is_not_shown_are_not_scanned(self):
        ctx = context([cfile("app/search.py")], [search_symbol()])
        ctx.source_shown = []
        self.assertEqual(find_hints(ctx).hints, [])

    def test_hints_are_capped_and_say_so(self):
        many = "".join(f"    os.system(cmd{i})\n" for i in range(MAX_HINTS + 4))
        sym = search_symbol(source="def f():\n" + many, source_end_line=MAX_HINTS + 5, base_source="def f():\n    pass\n",
                            base_source_end_line=2)
        h = find_hints(context([cfile("app/search.py")], [sym]))
        self.assertEqual((len(h.hints), h.more), (MAX_HINTS, 4))
        self.assertIn("4 more hit(s) not listed", render_focus(h))

    def test_no_hint_still_asks_for_access_control_and_flows(self):
        self.assertIn("cannot see a missing access check", render_focus(find_hints(context([cfile("a.py")]))))

    def test_patterns(self):
        cases = {"user input": ["x = req.query.id", "@RequestParam String n", "v = input('n')"],
                 "shell command": ["os.system('ls ' + d)", "subprocess.run(c, shell=True)"],
                 "HTML output": ["el.innerHTML = q", "<div dangerouslySetInnerHTML={x}/>"],
                 "deserialization": ["pickle.loads(body)", "yaml.load(s)"],
                 "possible secret": ['API_KEY = "sk_live_abcdefghijkl"', 'password = "hunter2hunter2"'],
                 "weak crypto or TLS": ["hashlib.md5(pw)", "requests.get(u, verify=False)"],
                 "security setting": ["DEBUG = True", "@csrf_exempt"]}
        for label, lines in cases.items():
            for text in lines:
                with self.subTest(text=text):
                    sym = search_symbol(source=f"def f():\n    {text}\n", source_end_line=2, base_source="def f():\n    pass\n",
                                        base_source_end_line=2)
                    self.assertIn(label, {x.label for x in find_hints(context([cfile("app/x.py")], [sym])).hints})
        safe = search_symbol(source='def f():\n    yaml.load(s, Loader=yaml.SafeLoader)\n', source_end_line=2,
                             base_source="def f():\n    pass\n", base_source_end_line=2)
        self.assertNotIn("deserialization", {x.label for x in find_hints(context([cfile("app/x.py")], [safe])).hints})

    def test_prior_findings_are_listed_validated_first(self):
        logic = AgentOutcome(RunStatus.COMPLETED, result={
            "findings": [{"title": "raw", "path": "a.py"}],
            "validated_findings": [{"title": "Off by one", "path": "a.py", "start_line": 4, "end_line": 4, "category": "boundary",
                                    "status": "SUSPECTED"},
                                   {"title": "bad quote", "path": "a.py", "status": "REJECTED_EVIDENCE"}]})
        text = render_prior({"LOGIC": logic})
        self.assertIn("- LOGIC: Off by one at a.py:4-4 (boundary)", text)
        self.assertNotIn("bad quote", text)
        self.assertNotIn("raw", text)
        self.assertEqual(render_prior({}), "")


# --------------------------------------------------------------------------------------------------------------- output

def sec_finding(**over):
    f = {"title": "SQL injection in search", "category": "injection", "severity": "critical", "confidence": "high",
         "pr_relation": "introduced", "symbol": "search", "path": "app/search.py", "start_line": 3, "end_line": 3,
         "explanation": "The name parameter is interpolated into the SQL text instead of being bound.",
         "trigger": "GET /search?name=' OR '1'='1 returns every user.",
         "evidence": [{"version": "pr", "path": "app/search.py", "start_line": 3, "end_line": 3,
                       "quote": "    return db.execute(f\"SELECT * FROM users WHERE name = '{name}'\")"}],
         "attack_path": {"source": {"version": "pr", "path": "app/search.py", "start_line": 2, "end_line": 2,
                                    "quote": '    name = request.args.get("name")'},
                         "sink": {"version": "pr", "path": "app/search.py", "start_line": 3, "end_line": 3,
                                  "quote": "    return db.execute(f\"SELECT * FROM users WHERE name = '{name}'\")"}}}
    f.update(over)
    return f


def seen():
    s = SeenSources()
    s.add("pr", "app/search.py", 1, PR_SEARCH)
    s.add("base", "app/search.py", 1, BASE_SEARCH)
    return s


class TestOutput(unittest.TestCase):
    def review(self, *findings):
        return review_submission({"summary": "Traced name to the query.", "findings": list(findings)}, seen(),
                                 check=check_security_finding, build=build_security_finding)

    def test_a_complete_finding_is_accepted_and_both_ends_become_evidence(self):
        _, accepted, rejected, problems = self.review(sec_finding())
        self.assertEqual((problems, rejected), ([], []))
        f = accepted[0].to_dict()
        self.assertEqual(f["id"], "S1")
        self.assertEqual([(e["path"], e["start_line"]) for e in f["evidence"]], [("app/search.py", 3), ("app/search.py", 2)])
        self.assertTrue(f["trigger"].startswith("Attack path: app/search.py:2 -> app/search.py:3. GET /search"))
        self.assertEqual(f["attack_path"]["source"]["verified_lines"], [2, 2])

    def test_rejections(self):
        bad_sink = sec_finding(attack_path={**sec_finding()["attack_path"], "sink": {
            "version": "base", "path": "app/search.py", "start_line": 3, "end_line": 3,
            "quote": '    return db.execute("SELECT * FROM users WHERE name = %s", (name,))'}})
        unseen = sec_finding(attack_path={**sec_finding()["attack_path"], "source": {
            "version": "pr", "path": "app/routes.py", "start_line": 9, "end_line": 9, "quote": "q = request.form['q']"}})
        for raw, why in ((sec_finding(attack_path=None), "attack_path is missing"),
                         (bad_sink, "attack_path.sink must be in the pull request version"),
                         (unseen, "attack_path.source: the quote was not found"),
                         (sec_finding(category="boundary"), "category must be one of injection")):
            with self.subTest(why=why):
                _, accepted, rejected, _ = self.review(raw)
                self.assertEqual(accepted, [])
                self.assertTrue(any(why in r for r in rejected[0].reasons), rejected[0].reasons)

    def test_schema(self):
        item = SUBMIT_SCHEMA["properties"]["findings"]["items"]
        self.assertIn("attack_path", item["required"])
        self.assertIn("injection", item["properties"]["category"]["enum"])
        self.assertNotIn("boundary", item["properties"]["category"]["enum"])


# --------------------------------------------------------------------------------------------------------------- agent

class TestAgent(unittest.TestCase):
    def run_agent(self, script, ctx, pinned, prior=None):
        self.provider = ScriptedProvider(script, model="m", max_tokens=1000)
        guard = UsageGuard(unlimited())
        llm = MeteredProvider(self.provider, guard, MemoryRecorder(), PriceBook({"m": _p(1, 2)}))
        run_ctx = AgentRunContext(review_id=uuid.uuid4(), run_id=uuid.uuid4(), pinned=pinned, initial_context=ctx, llm=llm,
                                  usage=guard, prior=prior or {})
        return SecurityAgent(gate=lambda c, p: decide(c, p, git=self.git)).run(run_ctx)

    def test_registered_after_logic(self):
        self.assertEqual([a.name for a in create_agents(["LOGIC", "SECURITY"])], ["LOGIC", "SECURITY"])

    def test_docs_only_pr_is_skipped_without_any_model_call(self):
        self.git = FakeGit([("M", "README.md"), ("M", "site.css")])
        out = self.run_agent([], context([cfile("README.md"), cfile("site.css")]), Pinned())
        self.assertEqual((out.status, out.reason), (RunStatus.COMPLETED, SKIPPED))
        self.assertEqual(self.provider.requests, [])
        self.assertTrue(out.result["skipped"])
        self.assertNotIn("findings", out.result)                 # nothing for the findings stage to validate
        self.assertEqual(out.summary, "Skipped: no security-relevant change (documentation; styling)")

    def test_a_vulnerable_change_is_reviewed_with_focus_prior_findings_and_its_own_schema(self):
        ctx = context([cfile("app/search.py")], [search_symbol()])
        pinned = Pinned()
        self.git = FakeGit([("M", "app/search.py")], versions("app/search.py", BASE_SEARCH, PR_SEARCH))
        prior = {"LOGIC": AgentOutcome(RunStatus.COMPLETED, result={"findings": [{"title": "Off by one", "path": "app/x.py",
                                                                                   "start_line": 1, "end_line": 1}]})}
        out = self.run_agent([scripted_turn(tool_calls=[("submit_review", {"summary": "Traced name.", "findings": [sec_finding()]})])],
                             ctx, pinned, prior)
        self.assertEqual(out.status, RunStatus.COMPLETED, out.error)
        self.assertEqual(out.summary, "1 suspected security issue")
        self.assertEqual(out.result["findings"][0]["category"], "injection")
        self.assertIn("attack_path", out.result["findings"][0])
        self.assertFalse(out.result["gate"]["skip"])
        self.assertEqual(out.result["focus"]["labels"], ["query built from text"])
        req = self.provider.requests[0]
        self.assertIn("Security Agent", req.system)
        submit = next(t for t in req.tools if t.name == "submit_review")
        self.assertIn("attack_path", submit.input_schema["properties"]["findings"]["items"]["required"])
        self.assertEqual(len(req.tools), 10)                     # the Logic Agent's 9 investigation tools + its own submit
        self.assertIn("## Security focus", req.message)
        self.assertIn("- LOGIC: Off by one at app/x.py:1-1", req.message)
        self.assertLess(req.message.index("## Security focus"), req.message.index("</untrusted_repository_content"))

    def test_a_finding_without_attack_path_is_sent_back(self):
        ctx = context([cfile("app/search.py")], [search_symbol()])
        pinned = Pinned()
        self.git = FakeGit([("M", "app/search.py")], versions("app/search.py", BASE_SEARCH, PR_SEARCH))
        no_path = sec_finding()
        del no_path["attack_path"]
        out = self.run_agent([scripted_turn(tool_calls=[("submit_review", {"summary": "s", "findings": [no_path]})]),
                              scripted_turn(tool_calls=[("submit_review", {"summary": "s", "findings": [sec_finding()]})])], ctx, pinned)
        self.assertEqual(out.status, RunStatus.COMPLETED, out.error)
        self.assertEqual(len(out.result["findings"]), 1)
        feedback = self.provider.requests[1].message[0].content
        self.assertIn("attack_path is missing", feedback)


if __name__ == "__main__":
    unittest.main()
