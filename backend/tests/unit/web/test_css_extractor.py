from app.services.parser.extractors.css_extractor import CssExtractor
from app.services.parser.extractors.css_values import animation_names, font_families, urls, var_uses


def parse(src, name="a.css"):
    return CssExtractor().extract_source(src, name)


def walk(symbols):
    for s in symbols:
        yield s
        yield from walk(s.children)


def of_type(info, t):
    return [s for s in walk(info.symbols) if s.symbol_type == t]


def refs(info, kind):
    return [r for r in info.references if r.kind == kind]


def test_rules_selectors_declarations_and_locations():
    info = parse(".a, #b > c:hover {\n  color: red;\n  margin: 0 !important;\n}\n")
    rule = of_type(info, "CSS_RULE")[0]
    assert (rule.start_line, rule.end_line) == (1, 4) and rule.attributes["selectors"] == [".a", "#b > c:hover"]
    assert rule.attributes["declaration_count"] == 2
    decls = {d["p"]: d for d in rule.attributes["declarations"]}
    assert decls["color"]["v"] == "red" and decls["margin"]["i"] is True and decls["margin"]["l"] == 3
    sels = of_type(info, "CSS_SELECTOR")
    assert [s.attributes["specificity"] for s in sels] == [[0, 1, 0], [1, 1, 1]]


def test_conditional_groups_layers_and_order():
    info = parse("@layer base, theme;\n@media (min-width:600px){ .a{b:c} }\n@supports (display:grid){ .g{d:e} }\n"
                 "@container side (min-width:400px){ .c{d:e} }\n@layer base { p{q:r} }\n.late{x:y}\n")
    rules = {r.name: r for r in of_type(info, "CSS_RULE")}
    assert rules[".a"].attributes["conditions"][0] == {"type": "media", "text": "(min-width:600px)"}
    assert rules[".g"].attributes["conditions"][0]["type"] == "supports"
    assert rules[".c"].attributes["conditions"][0]["type"] == "container"
    assert rules["p"].attributes["layer"] == "base" and "layer" not in rules[".late"].attributes
    assert rules[".late"].attributes["order"] > rules["p"].attributes["order"]
    layers = [(s.attributes["layer"], s.attributes["statement"]) for s in of_type(info, "CSS_LAYER")]
    assert layers == [("base", True), ("theme", True), ("base", False)]


def test_nesting_scope_and_inherited_specificity():
    info = parse(".card, #hero { .title{a:b} &:hover{c:d} > p{e:f} }")
    sels = {s.name: s for s in of_type(info, "CSS_SELECTOR") if s.attributes.get("scope")}
    assert sels[".title"].attributes["scope_mode"] == "descendant" and sels[".title"].attributes["specificity"] == [1, 1, 0]
    assert sels["&:hover"].attributes["scope_mode"] == "amp" and sels["&:hover"].attributes["specificity"] == [1, 1, 0]
    assert sels["> p"].attributes["scope_mode"] == "descendant"


def test_custom_properties_and_var_uses():
    info = parse(":root{--gap:4px;--c:var(--base, #fff)} .a{margin:calc(var(--gap)*2);color:var(--c,var(--d))}")
    props = {s.name: s for s in of_type(info, "CSS_CUSTOM_PROPERTY")}
    assert set(props) == {"--gap", "--c"} and props["--gap"].attributes["value"] == "4px"
    assert {r.name for r in refs(info, "CSS_VAR_USE")} == {"--base", "--gap", "--c", "--d"}
    base = refs(info, "CSS_VAR_USE")
    own = next(r for r in base if r.name == "--base")
    assert "prop---c@" in own.owner                                                    # owned by the custom property
    assert next(r for r in base if r.name == "--c").attributes["has_fallback"] is True


def test_urls_imports_fonts_and_animation():
    info = parse('@import url("a.css") layer(base) supports(display:grid) screen;\n@import "b.css";\n'
                 '@font-face{font-family:"Brand";src:url(f/b.woff2) format("woff2"),local("Brand Regular");font-weight:700}\n'
                 '@keyframes spin{from{background:url(i/x.png)}to{opacity:1}}\n'
                 '.a{background:url("img/a.png"),url(data:image/png;base64,AAAA);animation:spin 1s ease-in-out infinite;'
                 'font-family:Brand,"Helvetica Neue",sans-serif}\n.b{animation-name:spin,fade}\n.c{fill:url(#grad)}')
    imp = refs(info, "CSS_IMPORT")
    assert [(r.name, r.attributes.get("layer"), r.attributes.get("supports"), r.attributes.get("media")) for r in imp] == [
        ("a.css", "base", "display:grid", "screen"), ("b.css", None, None, None)]
    assert [(r.name, r.attributes["format"]) for r in refs(info, "CSS_FONT_SRC")] == [("f/b.woff2", "woff2")]
    face = of_type(info, "CSS_FONT_FACE")[0]
    assert face.attributes["family"] == "Brand" and face.attributes["font_weight"] == "700"
    assert face.attributes["src"] == [{"url": "f/b.woff2", "format": "woff2"}, {"local": "Brand Regular"}]
    names = [r.name for r in refs(info, "CSS_URL")]
    assert "img/a.png" in names and "i/x.png" in names and not any(n.startswith("#") for n in names)
    assert any(n.startswith("data:image/png") and len(n) <= 48 for n in names)
    assert [r.name for r in refs(info, "CSS_ANIMATION_NAME")] == ["spin", "spin", "fade"]
    assert [r.name for r in refs(info, "CSS_FONT_FAMILY_USE")] == ["Brand", "Helvetica Neue"]
    kf = of_type(info, "CSS_KEYFRAMES")[0]
    assert kf.attributes["animation"] == "spin" and kf.attributes["frames"] == ["from", "to"]


def test_property_registration_and_composes():
    info = parse("@property --x { syntax: '<color>'; inherits: false; initial-value: red }\n.a{composes: b c from './m.css'}")
    p = of_type(info, "CSS_CUSTOM_PROPERTY")[0]
    assert p.attributes["registered"] and p.attributes["initial_value"] == "red"
    c = refs(info, "CSS_COMPOSES")[0]
    assert c.name == "./m.css" and c.attributes["classes"] == ["b", "c"]


def test_value_scanner_edge_cases():
    assert [u.name for u in var_uses("calc(var(--a) + var( --b , var(--c)))")] == ["--a", "--b", "--c"]
    assert [u.url for u in urls('url( "a b.png" ) , image-set("x.png" 1x, url(y.png) 2x)')] == ["a b.png", "x.png", "y.png"]
    assert [n for n, _ in animation_names("animation", "1s ease-in 2s fade-in both, shake 0.3s infinite")[0]] == ["fade-in", "shake"]
    names, dyn = animation_names("animation", "var(--anim) 1s")
    assert names == [] and dyn
    assert [f[0] for f in font_families('"A B", Georgia, serif, system-ui')] == ["A B", "Georgia"]
    assert var_uses("url(var(--x))") == []                                   # not valid CSS: never reported


def test_embedded_style_has_document_locations():
    from app.services.parser.extractors.html_extractor import HtmlExtractor
    info = HtmlExtractor().extract_source("<html>\n<head>\n<style>\n.x { color: var(--c); }\n</style>\n</head></html>", "p.html")
    style = next(s for s in walk(info.symbols) if s.symbol_type == "HTML_STYLE")
    rule = next(c for c in style.children if c.symbol_type == "CSS_RULE")
    assert rule.start_line == 4 and rule.name == ".x"
    use = next(r for r in info.references if r.kind == "CSS_VAR_USE")
    assert use.start_line == 4 and use.owner == rule.symbol_id and use.name == "--c"


def test_style_attribute_references_belong_to_the_element():
    from app.services.parser.extractors.html_extractor import HtmlExtractor
    info = HtmlExtractor().extract_source('<div style="background:url(a.png); color: var(--c)"></div>', "p.html")
    div = info.symbols[0]
    got = {(r.kind, r.name): r for r in info.references if r.kind.startswith("CSS_")}
    assert set(got) == {("CSS_URL", "a.png"), ("CSS_VAR_USE", "--c")}
    assert all(r.owner == div.symbol_id and r.start_line == 1 for r in got.values())
    assert got[("CSS_URL", "a.png")].column == len('<div style="background:url('.encode())


def test_syntax_errors_leave_a_partial_file_with_lines_and_modern_syntax_is_not_one():
    ok = parse("@import url(a.css) layer(base);\n@container side (min-width:1px){ .a{b:c} }\n")
    assert ok.parse_error is None
    bad = parse(".a{color:red}\n.b{{{ x\n.c{d:e}\n")
    assert bad.parse_error and "line" in bad.parse_error and of_type(bad, "CSS_RULE")


def test_empty_and_comment_only():
    assert parse("").symbols == [] and parse("/* nothing */").symbols == []
