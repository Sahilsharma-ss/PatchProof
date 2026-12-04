"""X2: JSX / TSX elements, CSS modules and stylesheet imports."""
from app.resolution.cross.resolver import CrossResolver
from app.services.parser.parser_manager import ParserManager
from tests.support.world import World

APP = '''import styles from "./App.module.css";
import "./global.css";
import "bootstrap/dist/css/bootstrap.css";
import "@/styles/alias.css";
import "./missing.css";

export function App({ list }) {
  return (
    <div id="root" className={`${styles.box} extra`}>
      <header className="top"><h1 className={styles.title}>T</h1></header>
      <ul className="menu">{list.map(i => <li key={i} className={styles["item-x"]}>{i}</li>)}</ul>
      <Button className="not-a-dom-element" />
      <p className={styles.nope}>x</p>
    </div>
  );
}
'''
FILES = {
    "src/App.jsx": APP,
    "src/App.module.css": ".box{a:b}\n.box:hover{a:b}\n.title{a:b}\n.title{c:d}\n.item-x{a:b}\n",
    "src/global.css": ".top{a:b}\n.menu li{a:b}\n#root{a:b}\n.not-here{a:b}\n",
}


def run(tmp_path, files):
    w = World(tmp_path, files)
    w.resolve(CrossResolver)
    return w, CrossResolver(w.view)


def test_style_imports(tmp_path):
    w, _ = run(tmp_path, FILES)
    p = "src/App.jsx"
    assert w.target(w.ref(p, "JS_STYLE_IMPORT", "./App.module.css")) == ("file", "src/App.module.css")
    assert w.ref(p, "JS_STYLE_IMPORT", "./global.css").status == "EXACT"
    r = w.ref(p, "JS_STYLE_IMPORT", "bootstrap/dist/css/bootstrap.css")
    assert r.status == "EXTERNAL" and r.evidence["external"]["module"] == "bootstrap"
    assert w.ref(p, "JS_STYLE_IMPORT", "@/styles/alias.css").reason == "module_not_found"
    assert w.ref(p, "JS_STYLE_IMPORT", "./missing.css").reason == "resource_not_found"


def test_css_module_class_access(tmp_path):
    w, _ = run(tmp_path, FILES)
    p = "src/App.jsx"
    r = w.ref(p, "JS_CSS_MODULE_CLASS", "box")                       # .box and .box:hover: one plain definition
    assert r.status == "EXACT" and w.view.symbols[r.target_symbol_id].name == ".box"
    r = w.ref(p, "JS_CSS_MODULE_CLASS", "title")                     # two plain `.title` rules
    assert r.status == "AMBIGUOUS" and len(r.candidates) == 2
    assert w.ref(p, "JS_CSS_MODULE_CLASS", "item-x").status == "EXACT"
    r = w.ref(p, "JS_CSS_MODULE_CLASS", "nope")
    assert r.status == "UNRESOLVED" and r.reason == "definition_not_found"          # a typo in a CSS module is caught


def test_jsx_elements_are_entities_with_static_ids_and_classes():
    info = ParserManager().get_extractor("javascript").extract_source(APP, "src/App.jsx")
    els = {}

    def walk(ss):
        for s in ss:
            if s.symbol_type == "JSX_ELEMENT":
                els[s.name] = s
            walk(s.children)
    walk(info.symbols)
    assert "div#root" in els and els["div#root"].attributes["dynamic_class"] is True
    assert els["header.top"].attributes["classes"] == ["top"] and els["header.top"].parent_name == els["div#root"].qualified_name
    assert any(n.startswith("li") for n in els) and "Button" not in els            # a component is not a DOM element
    assert els["div#root"].attributes["module_classes"] == [{"module": "./App.module.css", "name": "box"}]


def test_selectors_style_the_jsx_elements_of_the_importing_component(tmp_path):
    w, cr = run(tmp_path, FILES)
    edges = cr.resolve_edges().edges
    by = {}
    for e in edges:
        by.setdefault(w.view.symbols[e.source_id].name, []).append((w.view.symbols[e.target_id].extra["attrs"]["tag"], e))
    assert [t for t, _ in by[".top"]] == ["header"] and [t for t, _ in by["#root"]] == ["div"] and [t for t, _ in by[".menu li"]] == ["li"]
    assert ".not-here" not in by
    assert all(e.relation == "STYLES_JSX" and e.status == "INFERRED" and "jsx_rendered_at_run_time" in e.evidence["caveats"] for _, es in by.items() for _, e in es)
    # CSS-module selectors match through `styles.x`, not through the (hashed) class name
    assert [t for t, _ in by[".box"]] == ["div"] and [t for t, _ in by[".title"]] == ["h1", "h1"]       # two `.title` rules, two selectors and [t for t, _ in by[".item-x"]] == ["li"]
    assert by[".box"][0][1].evidence["details"]["css_module"] is True


def test_getelementbyid_reaches_a_jsx_element_of_the_same_file(tmp_path):
    w, _ = run(tmp_path, {"src/C.jsx": 'export const C = () => <div id="target"/>;\nconst x = document.getElementById("target");\ndocument.getElementById("zzz");'})
    r = w.ref("src/C.jsx", "JS_DOM_ID", "target")
    assert r.status == "INFERRED" and "jsx_rendered_at_run_time" in r.evidence["caveats"] and w.view.symbols[r.target_symbol_id].type == "JSX_ELEMENT"
    assert w.ref("src/C.jsx", "JS_DOM_ID", "zzz").reason == "id_not_found"
