"""CSS selector -> HTML element edges (STYLES): what is matched, what stays uncertain, what is never claimed."""
from app.resolution.web.resolver import WebResolver
from tests.support.world import World

PAGE = '''<html><body class="app">
<header id="top"><nav class="menu"><ul><li class="item first"><a href="/a" class="link">A</a></li>
<li class="item"><a href="/b" class="link ext">B</a></li><li class="item last"><a href="/c">C</a></li></ul></nav></header>
<main><section class="card big"><h2 class="title">T</h2><p>one</p><p class="note" data-kind="warn">two</p></section>
<form><input id="n" type="text" required><input type="checkbox" checked><button class="btn">Go</button></form></main>
</body></html>'''


def edges(tmp_path, css, page=PAGE, extra=None):
    files = {"index.html": page, "s.css": css}
    files.update(extra or {})
    files["index.html"] = '<link rel="stylesheet" href="s.css">' + files["index.html"]
    w = World(tmp_path, files)
    r = WebResolver(w.view)
    out = {}
    for e in r.resolve_edges().edges:
        sel = w.view.symbols[e.source_id]
        el = w.view.symbols[e.target_id]
        out.setdefault(sel.name, []).append((el.extra["attrs"]["tag"] + ("#" + el.extra["attrs"]["id"] if el.extra["attrs"].get("id") else ""),
                                             e.status, e))
    return w, out


def tags(out, sel):
    return sorted(t for t, _, _ in out.get(sel, []))


def test_type_class_id_and_compound(tmp_path):
    _, out = edges(tmp_path, ".item{a:b} a.link{a:b} #top{a:b} li.item.first{a:b} nav.menu ul li a{a:b}")
    assert tags(out, ".item") == ["li", "li", "li"]
    assert tags(out, "a.link") == ["a", "a"] and tags(out, "#top") == ["header#top"]
    assert tags(out, "li.item.first") == ["li"] and tags(out, "nav.menu ul li a") == ["a", "a", "a"]
    assert all(s == "EXACT" for _, s, _ in out[".item"])


def test_combinators(tmp_path):
    _, out = edges(tmp_path, "ul > li{a:b} .item + .item{a:b} .first ~ .item{a:b} section > p{a:b} main p{a:b} header p{a:b}")
    assert len(out["ul > li"]) == 3 and len(out[".item + .item"]) == 2 and len(out[".first ~ .item"]) == 2
    assert len(out["section > p"]) == 2 and len(out["main p"]) == 2 and "header p" not in out


def test_attribute_selectors(tmp_path):
    _, out = edges(tmp_path, "[data-kind]{a:b} [data-kind=warn]{a:b} [data-kind='x']{a:b} a[href^='/']{a:b} a[href$='c']{a:b} "
                             "a[href*='b' i]{a:b} input[type=text]{a:b} [class~=big]{a:b} [required]{a:b}")
    assert tags(out, "[data-kind]") == ["p"] and tags(out, "[data-kind=warn]") == ["p"] and "[data-kind='x']" not in out
    assert len(out["a[href^='/']"]) == 3 and tags(out, "a[href$='c']") == ["a"] and tags(out, "a[href*='b' i]") == ["a"]
    assert tags(out, "input[type=text]") == ["input#n"] and tags(out, "[class~=big]") == ["section"]
    assert tags(out, "[required]") == ["input#n"]


def test_structural_pseudo_classes(tmp_path):
    _, out = edges(tmp_path, "li:first-child{a:b} li:last-child{a:b} li:nth-child(2){a:b} li:nth-child(odd){a:b} "
                             "p:only-child{a:b} p:first-of-type{a:b} p:last-of-type{a:b} li:nth-last-child(1){a:b} "
                             ":root{a:b} h2:empty{a:b} li:not(.first){a:b} :is(h2, .note){a:b} :where(.card) p{a:b}")
    assert len(out["li:first-child"]) == 1 and len(out["li:last-child"]) == 1 and len(out["li:nth-child(2)"]) == 1
    assert len(out["li:nth-child(odd)"]) == 2 and "p:only-child" not in out
    assert len(out["p:first-of-type"]) == 1 and len(out["p:last-of-type"]) == 1 and len(out["li:nth-last-child(1)"]) == 1
    assert tags(out, ":root") == ["html"] and "h2:empty" not in out
    assert len(out["li:not(.first)"]) == 2 and tags(out, ":is(h2, .note)") == ["h2", "p"] and len(out[":where(.card) p"]) == 2


def test_has_selector(tmp_path):
    _, out = edges(tmp_path, "li:has(a.ext){a:b} section:has(> h2){a:b} section:has(h3){a:b} h2:has(+ p){a:b} nav:has(.nope){a:b}")
    assert len(out["li:has(a.ext)"]) == 1 and len(out["section:has(> h2)"]) == 1
    assert "section:has(h3)" not in out and "nav:has(.nope)" not in out


def test_state_dependent_selectors_are_inferred_never_exact(tmp_path):
    _, out = edges(tmp_path, "a:hover{a:b} .btn:focus{a:b} input:checked{a:b} a:visited{a:b} input:disabled{a:b} input:required{a:b}")
    for sel in ("a:hover", ".btn:focus", "input:checked", "a:visited", "input:disabled"):
        assert out[sel] and all(s == "INFERRED" and "state_dependent" in e.evidence["caveats"] for _, s, e in out[sel]), sel
    assert [s for _, s, _ in out["input:required"]] == ["EXACT"]            # decidable from the markup


def test_pseudo_elements_and_conditions_cap_the_status(tmp_path):
    _, out = edges(tmp_path, ".card::before{a:b} @media (min-width:1px){.card{a:b}} @supports (display:grid){.btn{a:b}} .card{a:b}")
    assert all(s == "INFERRED" and "pseudo_element" in e.evidence["caveats"] for _, s, e in out[".card::before"])
    inferred = [e for _, s, e in out[".card"] if s == "INFERRED"]
    assert any("conditional_rule" in e.evidence["caveats"] for e in inferred) and any(s == "EXACT" for _, s, _ in out[".card"])
    assert out[".btn"][0][1] == "INFERRED"


def test_nesting_amp_and_descendant(tmp_path):
    _, out = edges(tmp_path, ".card{ .title{a:b} & p{a:b} &.big{a:b} > h2{a:b} } nav{ &.menu{a:b} }")
    assert tags(out, ".title") == ["h2"] and tags(out, "& p") == ["p", "p"] and tags(out, "&.big") == ["section"]
    assert tags(out, "> h2") == ["h2"] and tags(out, "&.menu") == ["nav"]


def test_unsupported_and_universal_selectors_make_no_edges(tmp_path):
    _, out = edges(tmp_path, "*{a:b} a:made-up-thing(1){a:b} :host{a:b} :-vendor-thing{a:b} .nope{a:b} a::slotted(x){a:b}")
    assert "*" not in out and "a:made-up-thing(1)" not in out and ":host" not in out and ".nope" not in out


def test_only_documents_that_load_the_sheet_are_matched(tmp_path):
    _, out = edges(tmp_path, ".card{a:b}", extra={"other.html": '<div class="card"></div>'})
    assert len(out[".card"]) == 1                                            # other.html does not link s.css


def test_templated_and_partial_documents_are_inferred(tmp_path):
    _, out = edges(tmp_path, ".card{a:b}", page='{% if x %}<div class="card"></div>{% endif %}')
    assert out[".card"][0][1] == "INFERRED" and "templated_document" in out[".card"][0][2].evidence["caveats"]


def test_conditional_stylesheet_links_are_inferred(tmp_path):
    files = {"index.html": '<link rel="stylesheet" href="s.css" media="print"><div class="card"></div>', "s.css": ".card{a:b}"}
    w = World(tmp_path, files)
    e = WebResolver(w.view).resolve_edges().edges
    assert e and e[0].status == "INFERRED" and "stylesheet_link_conditional" in e[0].evidence["caveats"]


def test_inline_style_blocks_match_their_own_document(tmp_path):
    w = World(tmp_path, {"p.html": '<style>.a{x:y}</style><div class="a"></div><div class="b"></div>'})
    e = WebResolver(w.view).resolve_edges().edges
    assert len(e) == 1 and e[0].status == "EXACT"


def test_edge_cap_and_evidence_counts(tmp_path):
    page = "".join('<i class="x"></i>' for _ in range(120))
    w, out = edges(tmp_path, ".x{a:b}", page=page)
    assert len(out[".x"]) == 50 and out[".x"][0][2].evidence["details"]["matches"] == 120
    assert out[".x"][0][2].evidence["details"]["truncated"] is True


def test_imported_sheets_apply_through_the_importing_document(tmp_path):
    w = World(tmp_path, {"p.html": '<link rel="stylesheet" href="a.css"><div class="z"></div>', "a.css": '@import "b.css";',
                         "b.css": ".z{a:b}"})
    e = WebResolver(w.view).resolve_edges().edges
    assert len(e) == 1 and e[0].status == "EXACT"


def test_nth_child_with_a_negative_step_selects_the_leading_items_only(tmp_path):
    _, out = edges(tmp_path, "li:nth-child(-n+2){a:b} li:nth-child(3n){a:b} li:nth-child(n+2){a:b}")
    assert len(out["li:nth-child(-n+2)"]) == 2 and len(out["li:nth-child(3n)"]) == 1 and len(out["li:nth-child(n+2)"]) == 2
