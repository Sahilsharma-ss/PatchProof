"""Random but reproducible edit sequences over a small multi-module Python/JS project, for differential tests."""
from __future__ import annotations

import random
import textwrap

FUNCS = ["load", "save", "parse", "render", "total", "apply", "merge", "check"]


def _py_module(rng: random.Random, name: str, others: list[str]) -> str:
    lines = []
    for o in rng.sample(others, k=min(len(others), rng.randint(0, 2))):
        lines.append(f"from {o} import {rng.choice(FUNCS)}")
    for fn in rng.sample(FUNCS, k=rng.randint(1, 3)):
        args = ", ".join(rng.sample(["a", "b", "c"], k=rng.randint(0, 2)))
        body = [f"    return {rng.randint(0, 9)}"]
        if rng.random() < 0.6:
            body.insert(0, f"    {rng.choice(FUNCS)}({args})")
        lines += ["", f"def {fn}({args}):", *body]
    if rng.random() < 0.5:
        lines += ["", f"class {name.capitalize()}:", f"    def {rng.choice(FUNCS)}(self):", f"        return {rng.choice(FUNCS)}()"]
    return "\n".join(lines) + "\n"


def _js_module(rng: random.Random, name: str, others: list[str]) -> str:
    lines = []
    for o in rng.sample(others, k=min(len(others), rng.randint(0, 2))):
        lines.append(f"import {{ {rng.choice(FUNCS)} }} from './{o}.js';")
    for fn in rng.sample(FUNCS, k=rng.randint(1, 3)):
        lines += ["", f"export function {fn}(a) {{", f"  {rng.choice(FUNCS)}(a);", f"  return {rng.randint(0, 9)};", "}"]
    return "\n".join(lines) + "\n"


class Project:
    """A mutable file tree plus a seeded operation generator."""

    def __init__(self, seed: int, modules: int = 6, js: bool = True):
        self.rng = random.Random(seed)
        self.js = js
        self.files: dict[str, str] = {}
        names = [f"m{i}" for i in range(modules)]
        for i, n in enumerate(names):
            if js and i % 3 == 2:
                self.files[f"web/{n}.js"] = _js_module(self.rng, n, [x for x in names if x != n][:3])
            else:
                self.files[f"pkg/{n}.py"] = _py_module(self.rng, n, [x for x in names if x != n][:3])

    def step(self) -> str:
        """Apply one random edit to self.files and return its name."""
        rng = self.rng
        paths = sorted(self.files)
        op = rng.choice(["modify_body", "modify_body", "comment_only", "add_function", "change_signature", "delete_file",
                         "add_file", "rename_file", "break_syntax", "fix_or_touch", "duplicate_name", "no_op"])
        if op == "no_op" or not paths and op not in ("add_file",):
            return "no_op"
        path = rng.choice(paths)
        text = self.files.get(path, "")
        is_py = path.endswith(".py")
        if op == "modify_body":
            self.files[path] = text.replace("return ", f"return {rng.randint(10, 99)} + ", 1) if "return " in text else text + "\n"
        elif op == "comment_only":
            self.files[path] = ("# " if is_py else "// ") + f"note {rng.randint(0, 999)}\n" + text
        elif op == "add_function":
            fn = rng.choice(FUNCS) + str(rng.randint(0, 3))
            self.files[path] = text + (f"\n\ndef {fn}(a):\n    return a\n" if is_py
                                       else f"\nexport function {fn}(a) {{ return a; }}\n")
        elif op == "duplicate_name":
            other = rng.choice(paths)
            fn = rng.choice(FUNCS)
            self.files[other] = self.files[other] + (f"\n\ndef {fn}(a):\n    return a\n" if other.endswith(".py")
                                                     else f"\nexport function {fn}(a) {{ return a; }}\n")
        elif op == "change_signature":
            self.files[path] = text.replace("(a)", "(a, z)", 1).replace("():", "(z):", 1) if is_py else text.replace("(a)", "(a, z)", 1)
        elif op == "delete_file":
            del self.files[path]
        elif op == "add_file":
            n = f"x{rng.randint(0, 99)}"
            new = f"pkg/{n}.py"
            if new not in self.files:
                self.files[new] = _py_module(rng, n, [p.split("/")[-1].rsplit(".", 1)[0] for p in paths][:3])
        elif op == "rename_file":
            new = path.rsplit("/", 1)[0] + f"/r{rng.randint(0, 99)}." + path.rsplit(".", 1)[1]
            if new not in self.files:
                self.files[new] = self.files.pop(path)
        elif op == "break_syntax":
            self.files[path] = text + ("\ndef oops(:\n    pass\n" if is_py else "\nfunction oops( {\n")
        elif op == "fix_or_touch":
            self.files[path] = text.replace("def oops(:\n    pass\n", "").replace("function oops( {\n", "") + "\n"
        return op

    def write(self, root) -> None:
        import shutil
        for child in list(root.iterdir()):
            if child.name != ".git":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
        for rel, code in self.files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(textwrap.dedent(code))
