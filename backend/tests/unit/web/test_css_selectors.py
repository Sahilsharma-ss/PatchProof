import pytest

from app.services.parser.extractors.css_selectors import parse_selector, parse_selector_list, selector_parts_summary


def spec(text):
    return parse_selector(text)["specificity"]


@pytest.mark.parametrize("text,expected", [
    ("*", [0, 0, 0]), ("a", [0, 0, 1]), (".a", [0, 1, 0]), ("#a", [1, 0, 0]), ("a.b#c", [1, 1, 1]),
    ("ul li a:hover", [0, 1, 3]), ("[data-x]", [0, 1, 0]), ("[type=text]", [0, 1, 0]),
    ("a::before", [0, 0, 2]), ("a:before", [0, 0, 2]), (":not(.a, #b)", [1, 0, 0]), (":is(a, .b)", [0, 1, 0]),
    (":where(#a)", [0, 0, 0]), (":root", [0, 1, 0]), ("li:nth-child(2n+1)", [0, 1, 1]),
    ("li:nth-child(2 of .x)", [0, 2, 1]), ("a:has(> img.big)", [0, 1, 2]), ("svg|a", [0, 0, 1]),
])
def test_specificity(text, expected):
    s = parse_selector(text)
    assert "invalid" not in s and s["specificity"] == expected


def test_compounds_and_combinators():
    s = parse_selector("nav > ul.menu li + a[href^='http']:hover ~ b")
    cs = s["compounds"]
    assert [c["c"] for c in cs] == [None, ">", " ", "+", "~"]
    assert cs[1]["tag"] == "ul" and cs[1]["classes"] == ["menu"]
    assert cs[3]["attrs"] == [{"n": "href", "op": "^=", "v": "http", "i": False}]
    assert cs[3]["pc"][0]["n"] == "hover"


def test_selector_lists_split_only_at_top_level():
    got = parse_selector_list(':is(a, b), c[x="1,2"], d')
    assert [s["text"] for s in got] == [':is(a, b)', 'c[x="1,2"]', "d"]


def test_pseudo_elements_nesting_and_invalid():
    s = parse_selector("a::before")
    assert s["pseudo_elements"] == ["before"]
    n = parse_selector("&:hover > .x")
    assert n["nesting"] and n["compounds"][0]["amp"]
    assert parse_selector("> .child")["nesting"]
    for bad in ("a >", "a..b", "[x", ":", "a b >", "{}"):
        assert "invalid" in parse_selector(bad), bad


def test_escapes_and_attribute_flags():
    s = parse_selector(r".a\:b[lang|=en i]")
    c = s["compounds"][0]
    assert c["classes"] == ["a:b"] and c["attrs"][0]["i"] is True and c["attrs"][0]["op"] == "|="


def test_summary():
    p = selector_parts_summary(parse_selector("main#m .c > a[href]:hover::after"))
    assert p["ids"] == ["m"] and p["classes"] == ["c"] and p["pseudo_elements"] == ["after"] and p["combinators"] == [" ", ">"]
