"""S5: impact analysis over a real indexed repository: recall against a call graph known by construction."""
import random
import textwrap

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.impact import service as impact
from app.impact.propagate import BEHAVIOR, CONTRACT, State
from app.indexing import engine as eng
from app.indexing.canonical import dump_snapshot
from database.models import ImpactNode, ImpactRun

from tests.integration.indexing.harness import commit_all, engine_index, init_git, main_snapshot
from tests.integration.indexing.test_s2_engine import repo, workspace  # noqa: F401  (fixtures)


def write(root, files):
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code))


class Project:
    """Modules m0..mK, each with functions f<m>_<j>; every function calls some functions of earlier modules or earlier
    functions of its own, through an explicit import, so every call resolves and the call graph is known by construction."""

    def __init__(self, seed, modules=5, per_module=4):
        rng = random.Random(seed)
        self.funcs = [(m, j) for m in range(modules) for j in range(per_module)]
        self.calls = {}                                               # (m, j) -> list of callees
        for m, j in self.funcs:
            earlier = [f for f in self.funcs if f[0] < m or (f[0] == m and f[1] < j)]
            self.calls[(m, j)] = rng.sample(earlier, min(len(earlier), rng.randint(0, 2)))
        self.version = {f: 0 for f in self.funcs}

    @staticmethod
    def name(f):
        return f"f{f[0]}_{f[1]}"

    def source(self):
        out = {}
        for m in sorted({f[0] for f in self.funcs}):
            lines = []
            imports = sorted({c for f in self.funcs if f[0] == m for c in self.calls[f] if c[0] != m})
            for c in imports:
                lines.append(f"from m{c[0]} import {self.name(c)}")
            for f in (f for f in self.funcs if f[0] == m):
                lines.append(f"def {self.name(f)}(x):")
                lines.append(f"    v = x + {self.version[f]}")
                for c in self.calls[f]:
                    lines.append(f"    v = v + {self.name(c)}(v)")
                lines.append("    return v")
            out[f"m{m}.py"] = "\n".join(lines) + "\n"
        return out

    def callers_closure(self, f):
        """Every function that transitively calls f (the oracle)."""
        seen, todo = set(), [f]
        while todo:
            t = todo.pop()
            for g, cs in self.calls.items():
                if t in cs and g not in seen:
                    seen.add(g)
                    todo.append(g)
        return seen


def run_nodes(db, run_id, **kw):
    db.rollback()
    return impact.run_nodes(db, run_id, limit=1000, **kw)


def names_of(nodes, channel=BEHAVIOR, state="IMPACTED"):
    return {n.qualified_name for n in nodes if n.node_kind == "SYMBOL" and n.channel == channel and n.state == state}


def latest_run(db, repo):
    db.rollback()
    return db.scalar(select(ImpactRun).where(ImpactRun.repo_id == repo).order_by(ImpactRun.started_at.desc()))


@pytest.mark.parametrize("seed", range(8))
def test_a_body_change_reports_every_transitive_caller_and_nothing_unrelated(db, engine, make_repo, repo, workspace, seed):
    project = Project(seed)
    write(workspace, project.source())
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    rng = random.Random(seed)
    target = rng.choice([f for f in project.funcs if project.callers_closure(f)] or project.funcs)
    project.version[target] += 1
    write(workspace, project.source())
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert out.impact_run is not None
    nodes = run_nodes(db, out.impact_run)
    reported = names_of(nodes) | names_of(nodes, state="UNCERTAIN")
    oracle = {project.name(f) for f in project.callers_closure(target)} | {project.name(target)}
    assert oracle <= reported, f"missed dependents: {oracle - reported}"                    # recall 1.0
    seeds = {n.qualified_name for n in nodes if n.is_seed and n.node_kind == "SYMBOL"}
    assert seeds == {project.name(target)}                                                  # nothing else was seeded
    # the oracle is also tight on a resolved graph: no function outside the closure is reported as IMPACTED
    assert names_of(nodes) <= oracle


def test_removing_a_function_reports_its_callers_on_both_channels(db, engine, make_repo, repo, workspace):
    write(workspace, {"lib.py": "def helper(x):\n    return x + 1\n\ndef other(x):\n    return x\n",
                      "app.py": "from lib import helper\n\ndef run(x):\n    return helper(x)\n\ndef top(x):\n    return run(x)\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"lib.py": "def other(x):\n    return x\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    nodes = run_nodes(db, out.impact_run)
    assert {"run", "top"} <= names_of(nodes)
    assert "run" in names_of(nodes, CONTRACT, "UNCERTAIN") | names_of(nodes, CONTRACT)  # an unresolved import now matches by name


def test_contract_change_marks_direct_users_and_their_callers(db, engine, make_repo, repo, workspace):
    write(workspace, {"lib.py": "def helper(x):\n    return x\n",
                      "app.py": "from lib import helper\n\ndef run(x):\n    return helper(x)\n\ndef top(x):\n    return run(x)\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"lib.py": "def helper(x, y):\n    return x\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    nodes = run_nodes(db, out.impact_run)
    assert "helper" in names_of(nodes, CONTRACT) and {"run", "top"} <= names_of(nodes)


def pruned_files(db, run_id):
    db.rollback()
    return db.scalar(select(ImpactRun.budgets).where(ImpactRun.run_id == run_id)).get("semantic_equal_files")


def test_a_line_shift_or_comment_change_is_provably_equivalent_and_prunes_everything(db, engine, make_repo, repo, workspace):
    write(workspace, {"lib.py": "def helper(x):\n    return x\n",
                      "app.py": "from lib import helper\n\ndef run(x):\n    return helper(x)\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"lib.py": "# a comment\n\ndef helper(x):\n    # explained\n    return x   # same value\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    nodes = run_nodes(db, out.impact_run)
    assert nodes == [] and pruned_files(db, out.impact_run) == ["lib.py"]          # stop rule 1, established by the semantic hash


def test_a_module_level_value_change_cannot_be_proven_equivalent_and_stays_uncertain(db, engine, make_repo, repo, workspace):
    write(workspace, {"lib.py": "LIMIT = 1\n\ndef helper(x):\n    return x + LIMIT\n",
                      "app.py": "from lib import helper\n\ndef run(x):\n    return helper(x)\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"lib.py": "LIMIT = 2\n\ndef helper(x):\n    return x + LIMIT\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    nodes = run_nodes(db, out.impact_run)
    assert any(n.is_seed and n.node_kind == "FILE" and n.state == "UNCERTAIN" for n in nodes)
    assert {"helper", "run"} <= names_of(nodes, BEHAVIOR, "UNCERTAIN")              # reaches the function and its caller
    assert pruned_files(db, out.impact_run) == []


def test_a_docstring_change_is_not_assumed_irrelevant(db, engine, make_repo, repo, workspace):
    write(workspace, {"lib.py": 'def helper(x):\n    """one"""\n    return x\n',
                      "app.py": "from lib import helper\n\ndef run(x):\n    return helper(x)\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"lib.py": 'def helper(x):\n    """two"""\n    return x\n'})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert pruned_files(db, out.impact_run) == [] and "run" in names_of(run_nodes(db, out.impact_run))


def test_a_language_without_a_semantic_hash_is_never_pruned(db, engine, make_repo, repo, workspace):
    write(workspace, {"page.html": "<html><body><p id='a'>hi</p></body></html>\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"page.html": "<html><body>\n<p id='a'>hi</p></body></html>\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    if out.impact_run is not None:                                                  # a run exists: the file was not pruned
        assert pruned_files(db, out.impact_run) == []


def test_a_new_symbol_that_a_dangling_call_could_mean_is_reported_uncertain_by_name(db, engine, make_repo, repo, workspace):
    write(workspace, {"app.py": "def run(x):\n    return later(x)\n"})                     # `later` does not exist yet
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"later.py": "def later(x):\n    return x\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    nodes = run_nodes(db, out.impact_run)
    assert "run" in names_of(nodes, CONTRACT, "UNCERTAIN")


def test_impact_never_changes_a_fact(db, engine, make_repo, repo, workspace, monkeypatch):
    def build(enabled):
        monkeypatch.setattr(eng, "IMPACT_ENABLED", enabled)
        rid = make_repo()
        db.commit()
        root = workspace.parent / f"ws_{enabled}"
        init_git(root)
        project = Project(3)
        write(root, project.source())
        commit_all(root)
        engine_index(db, engine, rid, root)
        project.version[(0, 0)] += 1
        write(root, project.source())
        commit_all(root)
        engine_index(db, engine, rid, root)
        return dump_snapshot(db, rid, main_snapshot(db, rid)), rid
    with_impact, rid_on = build(True)
    without, rid_off = build(False)
    assert with_impact == without
    db.rollback()
    assert db.scalar(select(ImpactRun.run_id).where(ImpactRun.repo_id == rid_off)) is None


def test_a_failure_inside_impact_never_blocks_indexing(db, engine, make_repo, repo, workspace, monkeypatch):
    write(workspace, {"a.py": "def f(x):\n    return x\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    monkeypatch.setattr(impact, "store", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    write(workspace, {"a.py": "def f(x):\n    return x + 1\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert out.generation == 2 and out.impact_run is None


def test_no_change_commit_makes_no_impact_run(db, engine, make_repo, repo, workspace):
    write(workspace, {"a.py": "def f(x):\n    return x\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    commit_all(workspace, "empty")
    out = engine_index(db, engine, repo, workspace)
    assert out.impact_run is None and out.parsed == 0       # nothing changed: no graph is even loaded
