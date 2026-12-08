from app.resolution.web.resolver import WebResolver
from tests.support.world import World


def world(tmp_path, files):
    w = World(tmp_path, files)
    w.resolve(WebResolver)
    return w


PAGE = '''<!DOCTYPE html><html><head>
<link rel="stylesheet" href="css/site.css"><link rel="stylesheet" href="css/Missing.css">
<script src="js/app.js"></script><script src="js/App.js"></script><script src="https://cdn.example.com/x.js"></script>
</head><body>
<a href="#sec">s</a><a href="#nope">n</a><a href="other.html#part">o</a><a href="other.html#gone">g</a>
<a href="about">a</a><a href="docs/">d</a><a href="mailto:a@b.c">m</a><a href="/img/logo.png">l</a>
<h2 id="sec">Sec</h2><label for="e">E</label><input id="e"><label for="sec">bad</label><label for="zzz">z</label>
<div id="dup"></div><div id="dup"></div><a href="#dup">dup</a>
<label>W <input name="w"></label></body></html>'''


def files():
    return {"web/index.html": PAGE, "web/other.html": '<h1 id="part">P</h1>', "web/css/site.css": "a{}",
            "web/css/missing.css": "a{}", "web/js/app.js": "var a", "web/about.html": "<p>about</p>",
            "web/docs/index.html": "<p>docs</p>", "web/img/logo.png": "x",
            "web/tpl.html": '<script src="{{ static(\'a.js\') }}"></script>'}


def test_resources_exact_and_inferred(tmp_path):
    w = world(tmp_path, files())
    r = w.ref("web/index.html", "HTML_SCRIPT_SRC", "js/app.js")
    assert r.status == "EXACT" and w.target(r) == ("file", "web/js/app.js")
    assert w.ref("web/index.html", "HTML_ANCHOR_HREF", "about").status == "INFERRED"          # extension assumed
    assert w.target(w.ref("web/index.html", "HTML_ANCHOR_HREF", "about")) == ("file", "web/about.html")
    r = w.ref("web/index.html", "HTML_ANCHOR_HREF", "docs/")
    assert r.status == "INFERRED" and w.target(r) == ("file", "web/docs/index.html")
    r = w.ref("web/index.html", "HTML_ANCHOR_HREF", "/img/logo.png")
    assert r.status == "INFERRED" and "site_root_assumed" in r.evidence["caveats"]


def test_external_dynamic_and_case_mismatch_are_never_linked(tmp_path):
    w = world(tmp_path, files())
    r = w.ref("web/index.html", "HTML_SCRIPT_SRC", "https://cdn.example.com/x.js")
    assert r.status == "EXTERNAL" and r.evidence["external"]["host"] == "cdn.example.com"
    assert w.ref("web/index.html", "HTML_ANCHOR_HREF", "mailto:a@b.c").status == "EXTERNAL"
    r = w.ref("web/tpl.html", "HTML_SCRIPT_SRC", "{{ static('a.js') }}")
    assert r.status == "UNRESOLVED" and r.reason == "dynamic_value"
    r = w.ref("web/index.html", "HTML_SCRIPT_SRC", "js/App.js")
    assert r.status == "UNRESOLVED" and r.reason == "case_mismatch" and r.evidence["details"]["case_mismatch"] == "web/js/app.js"


def test_fragments_and_duplicate_ids(tmp_path):
    w = world(tmp_path, files())
    r = w.ref("web/index.html", "HTML_FRAGMENT", "sec")
    assert r.status == "EXACT" and w.target(r)[0] == "symbol" and w.target(r)[2].endswith("h2[1]")
    r = w.ref("web/index.html", "HTML_FRAGMENT", "nope")
    assert r.status == "UNRESOLVED" and r.reason == "fragment_not_found"
    r = w.ref("web/index.html", "HTML_FRAGMENT", "part")                       # other.html#part
    assert r.status == "EXACT" and w.target(r)[1] == "web/other.html"
    assert w.ref("web/index.html", "HTML_FRAGMENT", "gone").reason == "fragment_not_found"
    r = w.ref("web/index.html", "HTML_FRAGMENT", "dup")
    assert r.status == "AMBIGUOUS" and r.reason == "duplicate_id" and len(r.candidates) == 2
    decls = [w.ref("web/index.html", "HTML_ID_DECL", "dup", n) for n in (0, 1)]
    assert all(d.status == "AMBIGUOUS" and d.reason == "duplicate_id" for d in decls)
    assert w.ref("web/index.html", "HTML_ID_DECL", "sec").status == "EXACT"


def test_labels(tmp_path):
    w = world(tmp_path, files())
    r = w.ref("web/index.html", "HTML_LABEL_FOR", "e")
    assert r.status == "EXACT" and w.target(r)[2].endswith("input[1]")
    assert w.ref("web/index.html", "HTML_LABEL_FOR", "sec").reason == "not_labelable"
    assert w.ref("web/index.html", "HTML_LABEL_FOR", "zzz").reason == "id_not_found"
    implicit = w.ref("web/index.html", "HTML_LABEL_FOR", "")
    assert implicit.status == "EXACT" and implicit.method == "implicit_label"


def test_templated_documents_keep_uncertainty(tmp_path):
    w = world(tmp_path, {"t.html": '{% for x in xs %}<div id="{{ x }}"></div>{% endfor %}<a href="#a">a</a>'
                                    '<div id="b"></div><a href="#b">b</a>'})
    r = w.ref("t.html", "HTML_FRAGMENT", "a")
    assert r.status == "UNRESOLVED" and r.reason == "dynamic_markup"          # absence is not proven
    r = w.ref("t.html", "HTML_FRAGMENT", "b")
    assert r.status == "INFERRED" and "templated_document" in r.evidence["caveats"]


def test_missing_id_in_a_document_with_scripts_says_so(tmp_path):
    w = world(tmp_path, {"p.html": '<a href="#late">x</a><script>document.body.innerHTML="<i id=late>"</script>'})
    r = w.ref("p.html", "HTML_FRAGMENT", "late")
    assert r.status == "UNRESOLVED" and "scripts_may_create_elements" in r.evidence["caveats"]


def test_base_href_changes_relative_resolution(tmp_path):
    w = world(tmp_path, {"site/p.html": '<base href="/site/assets/"><script src="a.js"></script>',
                         "site/assets/a.js": "1", "site/a.js": "2"})
    r = w.ref("site/p.html", "HTML_SCRIPT_SRC", "a.js")
    assert w.target(r) == ("file", "site/assets/a.js") and "base_href_applied" in r.evidence["caveats"]
    w = world(tmp_path / "x", {"site/p.html": '<base href="https://cdn.x.com/"><script src="a.js"></script>', "site/a.js": "2"})
    assert w.ref("site/p.html", "HTML_SCRIPT_SRC", "a.js").reason == "base_href_unresolvable"


def test_root_relative_ambiguity(tmp_path):
    w = world(tmp_path, {"a/page.html": '<img src="/logo.png">', "logo.png": "1", "public/logo.png": "2"})
    r = w.ref("a/page.html", "HTML_IMG_SRC", "/logo.png")
    assert r.status == "AMBIGUOUS" and len(r.candidates) == 2


def test_partial_document_caps_links_at_inferred(tmp_path):
    w = world(tmp_path, {"p.html": '<div><script src="a.js"></script></section></div><</p>', "a.js": "1"})
    r = w.ref("p.html", "HTML_SCRIPT_SRC", "a.js")
    assert r.status in ("EXACT", "INFERRED")
    if w.statuses["p.html"] == "PARTIAL":
        assert r.status == "INFERRED" and "partial_file" in r.evidence["caveats"]


def test_aria_references_and_wrong_targets(tmp_path):
    w = world(tmp_path, {"p.html": '<h1 id="h">H</h1><div aria-labelledby="h missing"></div><input form="h">'})
    assert w.ref("p.html", "HTML_ID_REF", "h").status == "EXACT"
    assert w.ref("p.html", "HTML_ID_REF", "missing").reason == "id_not_found"
    assert w.ref("p.html", "HTML_ID_REF", "h", 1).reason == "wrong_target_type"       # form="h" must name a <form>


def test_a_templated_fragment_or_id_is_dynamic_not_missing(tmp_path):
    w = world(tmp_path, {"p.html": '<a href="#{{ section }}">x</a><label for="{{ field }}">y</label><div id="a"></div>'})
    assert w.ref("p.html", "HTML_ANCHOR_HREF", "#{{ section }}").reason == "dynamic_value"
    assert w.ref("p.html", "HTML_LABEL_FOR", "{{ field }}").reason == "dynamic_value"
