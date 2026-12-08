from pathlib import Path

from app.services.parser.extractors.html_extractor import HtmlExtractor


def parse(src, name="t.html"):
    return HtmlExtractor().extract_source(src, name)


def walk(symbols):
    for s in symbols:
        yield s
        yield from walk(s.children)


def refs(info, kind=None):
    return [r for r in info.references if kind is None or r.kind == kind]


def test_structure_ids_classes_attributes_and_locations():
    info = parse('<!DOCTYPE html>\n<html lang="en">\n<body>\n<div id="main" class="card  big card" data-role="x" '
                 'title="t">\n<span>hi</span></div>\n</body></html>')
    assert info.parse_error is None
    syms = {s.qualified_name: s for s in walk(info.symbols)}
    div = syms["/html[1]/body[1]/div[1]"]
    a = div.attributes
    assert a["id"] == "main" and a["classes"] == ["card", "big"]      # duplicates removed, order kept
    assert a["data"] == {"data-role": "x"} and a["attrs"]["title"] == "t"
    assert (div.start_line, div.end_line) == (4, 5) and a["column"] == 0 and a["depth"] == 2
    assert div.parent_name == "/html[1]/body[1]"
    assert syms["/html[1]/body[1]/div[1]/span[1]"].attributes["text"] == "hi"
    assert info.attributes["doctype"].lower() == "<!doctype html>" and info.attributes["lang"] == "en"


def test_custom_and_semantic_elements_forms_and_controls():
    info = parse('<main><my-widget></my-widget><form action="/save" method="POST"><label for="e">E</label>'
                 '<input id="e" type="email" required name="email"><select name="s"></select>'
                 '<button>Go</button><button type="button">X</button></form></main>')
    syms = {s.qualified_name.rsplit("/", 1)[-1]: s for s in walk(info.symbols)}
    assert "semantic" in syms["main[1]"].tags and "custom_element" in syms["my-widget[1]"].tags
    form = syms["form[1]"]
    assert form.symbol_type == "HTML_FORM" and form.attributes["action"] == "/save" and form.attributes["method"] == "post"
    inp = syms["input[1]"]
    assert inp.symbol_type == "HTML_INPUT" and inp.attributes["control"] == "email" and inp.attributes["required"] is True
    assert inp.attributes["form_qualified_name"] == form.qualified_name
    assert syms["button[1]"].attributes["type"] == "submit" and syms["button[2]"].attributes["type"] == "button"


def test_reference_kinds_from_attributes():
    info = parse('<head><link rel="stylesheet" href="a.css"><link rel="icon" href="f.ico">'
                 '<script src="app.js" defer></script></head><body><a href="p.html#s">p</a><a href="#top">t</a>'
                 '<a href="#sec">s</a><img src="i.png" srcset="a.png 1x, b.png 2x"><video src="v.mp4"></video>'
                 '<form action="x.php"></form><div aria-labelledby="h1 h2"></div></body>')
    kinds = [(r.kind, r.name, r.qualifier) for r in info.references]
    assert ("HTML_STYLESHEET_LINK", "a.css", None) in kinds
    assert ("HTML_LINK_RESOURCE", "f.ico", None) in kinds
    assert ("HTML_SCRIPT_SRC", "app.js", None) in kinds
    assert ("HTML_ANCHOR_HREF", "p.html#s", None) in kinds and ("HTML_FRAGMENT", "s", "p.html") in kinds
    assert ("HTML_FRAGMENT", "sec", None) in kinds
    assert not any(r.kind == "HTML_FRAGMENT" and r.name == "top" for r in info.references)   # '#top' is built in
    assert {r.name for r in refs(info, "HTML_IMG_SRC")} == {"i.png", "a.png", "b.png"}
    assert ("HTML_MEDIA_SRC", "v.mp4", None) in kinds and ("HTML_FORM_ACTION", "x.php", None) in kinds
    assert {(r.name, r.qualifier) for r in refs(info, "HTML_ID_REF")} == {("h1", "aria-labelledby"), ("h2", "aria-labelledby")}


def test_template_values_are_dynamic():
    info = parse('<script src="{{ static("a.js") }}"></script><a href="<%= url %>">x</a><img src="/img/${n}.png">')
    assert all(r.dynamic for r in info.references if r.kind != "HTML_ID_DECL")
    assert info.attributes["template_engine"]


def test_inline_event_handlers():
    info = parse('<button onclick="save(1)">a</button><a onmouseover="return Foo.bar(this)">b</a><i onclick="x=1">c</i>')
    hs = refs(info, "HTML_EVENT_HANDLER")
    assert [(h.qualifier, h.attributes["callee"]) for h in hs] == [("click", "save"), ("mouseover", "Foo.bar"), ("click", None)]


def test_implicit_label_and_id_declarations():
    info = parse('<label>Name <input name=n></label><label for=x>X</label><input id=x><input id=x>')
    imp = [r for r in refs(info, "HTML_LABEL_FOR") if r.attributes.get("implicit")]
    assert len(imp) == 1 and imp[0].attributes["target_qualified_name"] == "/label[1]/input[1]"
    assert [r.name for r in refs(info, "HTML_ID_DECL")] == ["x", "x"]


def test_inline_script_and_style_blocks_are_entities():
    info = parse('<script>function go(a){return a}\nclass K{}</script><script type="application/json">{"a":1}</script>'
                 '<style>.x{color:red}</style><script type="module" src="m.js"></script>')
    syms = list(walk(info.symbols))
    s1 = next(s for s in syms if s.qualified_name == "/script[1]")
    assert s1.attributes["inline"] and s1.attributes["language"] == "javascript"
    kids = {c.name: c for c in s1.children}
    assert {"go", "K"} <= set(kids) and kids["go"].symbol_type == "FUNCTION" and kids["go"].calls == []
    assert next(s for s in syms if s.qualified_name == "/script[2]").attributes["language"] == "json"
    assert next(s for s in syms if s.qualified_name == "/style[1]").symbol_type == "HTML_STYLE"
    assert refs(info, "HTML_SCRIPT_SRC")[0].attributes["script_type"] == "module"


def test_inline_script_lines_are_document_lines():
    info = parse('<html>\n<body>\n<script>\n\nfunction late(){\n  return 1\n}\n</script>\n</body></html>')
    fn = next(s for s in walk(info.symbols) if s.name == "late")
    assert (fn.start_line, fn.end_line) == (5, 7)


def test_inline_script_with_nested_symbols_terminates_and_keeps_the_tree():
    """Regression (found on pallets/flask templates): a class with methods / a nested function in an inline script used to loop
    forever, because descendants were re-attached to the list being walked."""
    info = parse('<html>\n<script>\nclass K {\n  m() { function inner() {} }\n}\n</script></html>')
    syms = {s.name: s for s in walk(info.symbols)}
    k = syms["K"]
    assert [c.name for c in k.children] == ["m"]
    assert syms["m"].qualified_name.startswith("/html[1]/script[1]>") and syms["m"].start_line == 4
    assert sum(1 for s in walk(info.symbols) if s.name == "m") == 1


def test_malformed_markup_is_partial_not_lost():
    info = parse('<div id="a"><p>one<p>two</div><span id="b">x</span></section><div><</div>')
    ids = {s.attributes.get("id") for s in walk(info.symbols)}
    assert {"a", "b"} <= ids


def test_empty_and_text_only_files():
    assert parse("").symbols == [] and parse("just text").symbols == []


def test_element_limit_is_reported_not_silent(monkeypatch):
    import app.services.parser.extractors.html_extractor as m
    monkeypatch.setattr(m, "ELEMENT_LIMIT", 5)
    info = parse("<ul>" + "<li>x</li>" * 20 + "</ul>")
    assert info.parse_error and "more than 5 elements" in info.parse_error and info.attributes["truncated"]
    assert len(list(walk(info.symbols))) == 5


def test_unicode_columns_are_bytes():
    info = parse('<p>é</p><a id="é" href="#x">y</a>')
    a = next(s for s in walk(info.symbols) if s.attributes.get("tag") == "a")
    assert a.attributes["column"] == len('<p>é</p>'.encode())
