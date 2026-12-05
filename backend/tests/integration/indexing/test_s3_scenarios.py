"""S3: scenarios where a newly introduced or changed candidate affects references that are NOT in the edited file's
dependency closure (design correction 1). Each runs the engine on real commits and compares with a fresh full index."""
import pytest

from .harness import commit_all, engine_index, init_git
from .test_s2_engine import check, write, repo, workspace   # noqa: F401  (fixtures)


def run(db, engine, make_repo, repo, workspace, steps):
    """steps: list of {path: code} applied one commit at a time; the engine is compared with a fresh index after each."""
    for i, files in enumerate(steps):
        write(workspace, files)
        commit_all(workspace, f"c{i}")
        engine_index(db, engine, repo, workspace)
        check(db, make_repo, repo, workspace, f"(step {i})")


PY_BASE = {
    "a.py": "class Alpha:\n    def process(self):\n        return 1\n",
    "caller.py": "def go(x):\n    return x.process()\n",
}
JS_BASE = {
    "a.js": "export class Alpha { process() { return 1; } }\n",
    "caller.js": "export function go(x) { return x.process(); }\n",
}
JAVA_BASE = {
    "A.java": "public class A { public int process() { return 1; } }\n",
    "Caller.java": "public class Caller { int go(A a) { return a.process(); } }\n",
}


@pytest.mark.parametrize("base,extra,change", [
    (PY_BASE, {"b.py": "class Beta:\n    def process(self):\n        return 2\n"}, {"b.py": "class Beta:\n    pass\n"}),
    (JS_BASE, {"b.js": "export class Beta { process() { return 2; } }\n"}, {"b.js": "export class Beta {}\n"}),
    (JAVA_BASE, {"B.java": "public class B { public int process() { return 2; } }\n"}, {"B.java": "public class B {}\n"}),
])
def test_added_then_removed_candidates_in_unrelated_files(db, engine, make_repo, repo, workspace, base, extra, change):
    run(db, engine, make_repo, repo, workspace, [base, extra, change, {k: v for k, v in extra.items()}])


def test_same_named_function_added_elsewhere_changes_an_import_free_reference(db, engine, make_repo, repo, workspace):
    run(db, engine, make_repo, repo, workspace, [
        {"lib.py": "def helper():\n    return 1\n", "main.py": "from lib import helper\n\ndef f():\n    return helper()\n"},
        {"other.py": "def helper():\n    return 2\n"},                          # unrelated file defines the same name
        {"lib.py": "def helper(a):\n    return a\n"},                           # signature change
        {"lib.py": "def helper(a):\n    return a\n\ndef helper(b):\n    return b\n"},   # becomes ambiguous
    ])


@pytest.mark.parametrize("base,sub,edit", [
    ({"A.java": "public class A { public int process() { return 1; } }\n",
      "Caller.java": "public class Caller { int go(A a) { return a.process(); } }\n"},
     {"B.java": "public class B extends A { public int process() { return 2; } }\n"},
     {"B.java": "public class B extends A { }\n"}),
    ({"a.py": "class A:\n    def process(self):\n        return 1\n",
      "caller.py": "from a import A\n\ndef go(x: A):\n    return x.process()\n"},
     {"b.py": "from a import A\n\nclass B(A):\n    def process(self):\n        return 2\n"},
     {"b.py": "from a import A\n\nclass B(A):\n    pass\n"}),
    ({"a.ts": "export class A { process(): number { return 1; } }\n",
      "caller.ts": "import { A } from './a';\nexport function go(x: A): number { return x.process(); }\n"},
     {"b.ts": "import { A } from './a';\nexport class B extends A { process(): number { return 2; } }\n"},
     {"b.ts": "import { A } from './a';\nexport class B extends A {}\n"}),
])
def test_override_added_in_an_unrelated_file_then_removed(db, engine, make_repo, repo, workspace, base, sub, edit):
    run(db, engine, make_repo, repo, workspace, [base, sub, edit])
