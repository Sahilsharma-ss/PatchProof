"""S5: language-aware semantic hashes (correction 6): equal only when equivalence can be established."""
import pytest

from app.impact.semantic import semantic_hash as h


def eq(path, lang, a, b):
    x, y = h(path, lang, a), h(path, lang, b)
    return x is not None and x == y


def test_python_ignores_comments_blank_lines_and_spacing_but_not_values_or_docstrings():
    assert eq("a.py", "python", b"x = 1  # c\n", b"\n\nx   =   1\n")
    assert not eq("a.py", "python", b"x = 1\n", b"x = 2\n")
    assert not eq("a.py", "python", b'def f():\n    """a"""\n', b'def f():\n    """b"""\n')
    assert not eq("a.py", "python", b"def f(a, b):\n    return a\n", b"def f(a):\n    return a\n")


def test_python_strings_keep_their_whitespace():
    assert not eq("a.py", "python", b"s = 'a b'\n", b"s = 'a  b'\n")


def test_javascript_ignores_comments_and_formatting_but_not_code_or_strings():
    assert eq("a.js", "javascript", b"function f(a){ return a+1; }\n", b"// c\nfunction f(a) {\n  return a + 1; /* x */\n}\n")
    assert not eq("a.js", "javascript", b"function f(a){ return a+1; }\n", b"function f(a){ return a+2; }\n")
    assert not eq("a.js", "javascript", b"var s = 'a b';\n", b"var s = 'a  b';\n")
    assert not eq("a.js", "javascript", b"var t = `a ${x}\nb`;\n", b"var t = `a ${x} b`;\n")


def test_javascript_line_break_that_changes_the_tree_is_not_equal():
    assert not eq("a.js", "javascript", b"function f(x){\n  return\n  x;\n}\n", b"function f(x){\n  return x;\n}\n")


def test_typescript_and_java():
    assert eq("a.ts", "typescript", b"let x: number = 1;", b"let x:number=1; // k")
    assert not eq("a.ts", "typescript", b"let x: number = 1;", b"let x: string = '1';")
    assert eq("A.java", "java", b"class A { int f(){return 1;} }", b"class A {\n // c\n int f() { return 1; }\n}")
    assert not eq("A.java", "java", b"class A { int f(){return 1;} }", b"class A { long f(){return 1;} }")


@pytest.mark.parametrize("path,lang,src", [("a.py", "python", b"def (:\n"), ("a.js", "javascript", b"function ( {"),
                                          ("A.java", "java", b"class {"), ("a.html", "html", b"<p>"), ("a.css", "css", b"a{}"),
                                          ("a.sql", "sql", b"select 1;"), ("a.rs", None, b"fn main() {}")])
def test_unparseable_or_unsupported_has_no_hash_so_nothing_is_pruned(path, lang, src):
    assert h(path, lang, src) is None


def test_invalid_utf8_python_does_not_raise_and_has_no_hash():
    assert h("a.py", "python", b"x = '\xff'\n") is None
