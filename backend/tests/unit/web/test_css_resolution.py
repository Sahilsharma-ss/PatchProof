from app.resolution.web.resolver import WebResolver
from tests.support.world import World


def world(tmp_path, files):
    w = World(tmp_path, files)
    w.resolve(WebResolver)
    return w


def test_stylesheet_links_imports_urls_and_fonts(tmp_path):
    w = world(tmp_path, {
        "web/index.html": '<link rel="stylesheet" href="css/site.css"><link rel="stylesheet" href="css/Missing.css">',
        "web/css/site.css": ('@import "base.css";\n@import url(https://fonts.example.com/x.css);\n@import "gone.css";\n'
                             '@font-face{font-family:Brand;src:url(../fonts/b.woff2) format("woff2"),url(../fonts/none.woff)}\n'
                             '.a{background:url(../img/a.png);cursor:url(data:image/png;base64,AA),auto;}'),
        "web/css/tpl.css": ".t{mask:url({{x}})}",
        "web/css/base.css": "p{}", "web/css/missing.css": "p{}", "web/fonts/b.woff2": "f", "web/img/a.png": "p"})
    assert w.target(w.ref("web/index.html", "HTML_STYLESHEET_LINK", "css/site.css")) == ("file", "web/css/site.css")
    r = w.ref("web/index.html", "HTML_STYLESHEET_LINK", "css/Missing.css")
    assert r.reason == "case_mismatch" and r.evidence["details"]["case_mismatch"] == "web/css/missing.css"
    assert w.ref("web/css/site.css", "CSS_IMPORT", "base.css").status == "EXACT"
    assert w.ref("web/css/site.css", "CSS_IMPORT", "https://fonts.example.com/x.css").status == "EXTERNAL"
    assert w.ref("web/css/site.css", "CSS_IMPORT", "gone.css").reason == "resource_not_found"
    assert w.target(w.ref("web/css/site.css", "CSS_FONT_SRC", "../fonts/b.woff2")) == ("file", "web/fonts/b.woff2")
    assert w.ref("web/css/site.css", "CSS_FONT_SRC", "../fonts/none.woff").status == "UNRESOLVED"
    assert w.target(w.ref("web/css/site.css", "CSS_URL", "../img/a.png")) == ("file", "web/img/a.png")
    assert w.ref("web/css/site.css", "CSS_URL", "data:image/png;base64,AA"[:48]).status == "EXTERNAL"
    assert w.ref("web/css/tpl.css", "CSS_URL", "{{x}}").reason == "dynamic_value"


def test_import_cycles_are_flagged_not_hidden(tmp_path):
    w = world(tmp_path, {"a.css": '@import "b.css";', "b.css": '@import "a.css";'})
    r = w.ref("a.css", "CSS_IMPORT", "b.css")
    assert r.status == "EXACT" and "import_cycle" in r.evidence["caveats"]


def test_embedded_style_resolves_relative_to_the_document(tmp_path):
    w = world(tmp_path, {"site/p.html": '<style>.a{background:url(img/x.png)}</style><div style="background:url(img/y.png)"></div>',
                         "site/img/x.png": "1", "site/img/y.png": "1"})
    assert w.target(w.ref("site/p.html", "CSS_URL", "img/x.png")) == ("file", "site/img/x.png")
    assert w.target(w.ref("site/p.html", "CSS_URL", "img/y.png")) == ("file", "site/img/y.png")


def test_custom_property_single_definition_is_exact_in_scope_and_inferred_across_sheets(tmp_path):
    w = world(tmp_path, {
        "p.html": '<link rel="stylesheet" href="theme.css"><link rel="stylesheet" href="app.css">',
        "theme.css": ":root{--brand:#fff}", "app.css": ".a{color:var(--brand)}",
        "own.css": ":root{--own:1} .b{margin:var(--own)}"})
    r = w.ref("app.css", "CSS_VAR_USE", "--brand")
    assert r.status == "INFERRED" and "cascade_scope_assumed" in r.evidence["caveats"] and w.target(r)[1] == "theme.css"
    r = w.ref("own.css", "CSS_VAR_USE", "--own")
    assert r.status == "INFERRED" and "no_known_consumer_document" in r.evidence["caveats"]      # nobody loads own.css


def test_custom_property_in_a_loaded_sheet_is_exact(tmp_path):
    w = world(tmp_path, {"p.html": '<link rel="stylesheet" href="own.css">', "own.css": ":root{--own:1} .b{margin:var(--own)}"})
    assert w.ref("own.css", "CSS_VAR_USE", "--own").status == "EXACT"


def test_competing_definitions_are_ambiguous_but_a_same_selector_cascade_is_decided(tmp_path):
    w = world(tmp_path, {"p.html": '<link rel="stylesheet" href="a.css">',
                         "a.css": (":root{--c:red} .dark{--c:blue} .x{color:var(--c)}\n"
                                   ":root{--w:1} :root{--w:2} :root{--w:3!important} :root{--w:4} .y{width:var(--w)}\n"
                                   "@media (min-width:1px){:root{--m:1}} :root{--m:2} .z{top:var(--m)}")})
    r = w.ref("a.css", "CSS_VAR_USE", "--c")
    assert r.status == "AMBIGUOUS" and r.reason == "competing_definitions" and len(r.candidates) == 2
    r = w.ref("a.css", "CSS_VAR_USE", "--w")
    assert r.status == "INFERRED" and "cascade_winner" in r.evidence["caveats"]
    sym = w.view.symbols[r.target_symbol_id]
    assert "--w:3" in w.view.symbols[r.target_symbol_id].extra["attrs"]["value"] or sym.extra["attrs"]["important"]
    r = w.ref("a.css", "CSS_VAR_USE", "--m")
    assert r.status == "AMBIGUOUS"                                           # media-conditional vs unconditional


def test_missing_custom_property_keeps_the_fallback_note(tmp_path):
    w = world(tmp_path, {"a.css": ".x{color:var(--nope, red)}"})
    r = w.ref("a.css", "CSS_VAR_USE", "--nope")
    assert r.status == "UNRESOLVED" and r.reason == "definition_not_found" and "fallback_present" in r.evidence["caveats"]


def test_animation_names(tmp_path):
    w = world(tmp_path, {"a.css": ("@keyframes spin{to{opacity:1}} @media (prefers-reduced-motion:no-preference){@keyframes pulse{to{opacity:1}}}\n"
                                   "@keyframes dup{to{opacity:1}} @keyframes dup{to{opacity:0}}\n"
                                   ".a{animation:spin 1s} .b{animation-name:pulse} .c{animation:ghost 1s} .d{animation:dup 1s}\n"
                                   ".e{animation:var(--x) 1s}")})
    assert w.ref("a.css", "CSS_ANIMATION_NAME", "spin").status in ("INFERRED", "EXACT")
    r = w.ref("a.css", "CSS_ANIMATION_NAME", "spin")
    assert w.target(r)[0] == "symbol" and r.target_symbol_id is not None
    assert w.ref("a.css", "CSS_ANIMATION_NAME", "pulse").evidence["caveats"][0] in ("conditional_definition", "no_known_consumer_document")
    assert w.ref("a.css", "CSS_ANIMATION_NAME", "ghost").reason == "definition_not_found"
    assert w.ref("a.css", "CSS_ANIMATION_NAME", "dup").status == "INFERRED"          # same file: the later @keyframes wins
    assert w.ref("a.css", "CSS_ANIMATION_NAME", "").reason == "dynamic_value"


def test_font_family_uses(tmp_path):
    w = world(tmp_path, {"a.css": ('@font-face{font-family:"Brand";src:url(a.woff2);font-weight:400}\n'
                                   '@font-face{font-family:"Brand";src:url(b.woff2);font-weight:700}\n'
                                   '@font-face{font-family:Solo;src:url(c.woff2)}\n'
                                   'p{font-family:Brand,Solo,Arial,sans-serif}')})
    r = w.ref("a.css", "CSS_FONT_FAMILY_USE", "Brand")
    assert r.status == "AMBIGUOUS" and r.reason == "multiple_providers" and len(r.candidates) == 2
    assert w.ref("a.css", "CSS_FONT_FAMILY_USE", "Solo").target_symbol_id is not None
    assert w.ref("a.css", "CSS_FONT_FAMILY_USE", "Arial").status == "EXTERNAL"


def test_a_single_definition_inside_a_media_query_is_inferred_and_says_why(tmp_path):
    w = world(tmp_path, {"p.html": '<link rel="stylesheet" href="a.css">', "a.css": "@media (min-width:1px){:root{--only:1}}\n.x{top:var(--only)}"})
    r = w.ref("a.css", "CSS_VAR_USE", "--only")
    assert r.status == "INFERRED" and "conditional_definition" in r.evidence["caveats"]
