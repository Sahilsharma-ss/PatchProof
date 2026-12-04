"""X2: HTML, CSS and JavaScript/TypeScript relationships."""
from app.resolution.cross.resolver import CrossResolver
from tests.support.world import World


def run(tmp_path, files):
    w = World(tmp_path, files)
    w.resolve(CrossResolver)
    return w


SITE = {
    "web/index.html": ('<!DOCTYPE html><html><head><link rel="stylesheet" href="css/site.css"><script src="js/app.js"></script></head><body>'
                       '<div id="app" class="card big"><button id="go" class="btn" onclick="start()">Go</button><button onclick="missing()">x</button>'
                       '<button onclick="alert(1)">y</button><button onclick="Mod.run()">m</button><button onclick="x = 1">z</button>'
                       '<input id="dup"><input id="dup"><ul><li class="item">a</li><li class="item">b</li></ul></div>'
                       '<script>function start() {}\nfunction other() {}</script><script type="module" src="js/mod.js"></script></body></html>'),
    "web/other.html": '<html><body><div id="app"></div><script src="js/app.js"></script></body></html>',
    "web/lonely.html": "<html><body><p id='only-here'></p></body></html>",
    "web/js/app.js": ("document.getElementById('app');\ndocument.getElementById('nope');\ndocument.getElementById('dup');\ndocument.querySelector('.card');\n"
                      "document.querySelectorAll('.item');\ndocument.querySelector('button.btn');\nel.classList.add('active', 'ghost');\n$('#go').toggleClass('active');\n"
                      "document.getElementById('row-' + n);\ndocument.querySelector(':not(');\nel.className = 'card shiny';\nel.classList.contains('btn');\n"
                      "document.querySelector('.zzz');\n"),
    "web/js/mod.js": "export function run() {}\nfunction hidden() {}\n",
    "web/js/orphan.js": "document.getElementById('only-here');\ndocument.getElementById('go');\n",
    "web/css/site.css": ".card{a:b}\n.btn{a:b}\n.btn.active{a:b}\n.active{a:b}\n.nav .active{a:b}\n.big{a:b}\n",
}


def ref(w, path, kind, name, nth=0):
    return w.ref(path, kind, name, nth)


def test_get_element_by_id_through_the_documents_that_load_the_script(tmp_path):
    w = run(tmp_path, SITE)
    p = "web/js/app.js"
    r = ref(w, p, "JS_DOM_ID", "app")
    assert r.status == "AMBIGUOUS" and r.reason == "multiple_providers" and len(r.candidates) == 2     # index.html and other.html both load app.js
    r = ref(w, p, "JS_DOM_ID", "nope")
    assert r.status == "UNRESOLVED" and r.reason == "id_not_found" and "elements_may_be_created_dynamically" in r.evidence["caveats"]
    r = ref(w, p, "JS_DOM_ID", "dup")
    assert r.status == "AMBIGUOUS" and len(r.candidates) == 2
    r = ref(w, p, "JS_DOM_ID", "row-")
    assert r.status == "UNRESOLVED" and r.reason == "dynamic_value"


def test_an_unloaded_script_is_looked_up_everywhere_and_never_exact(tmp_path):
    w = run(tmp_path, SITE)
    r = ref(w, "web/js/orphan.js", "JS_DOM_ID", "only-here")
    assert r.status == "INFERRED" and "no_known_document" in r.evidence["caveats"] and w.target(r)[1] == "web/lonely.html"
    r = ref(w, "web/js/orphan.js", "JS_DOM_ID", "go")
    assert r.status == "INFERRED" and w.target(r)[1] == "web/index.html"


def test_query_selectors_match_with_the_static_matcher(tmp_path):
    w = run(tmp_path, SITE)
    p = "web/js/app.js"
    r = ref(w, p, "JS_DOM_QUERY", ".card")                                                     # index.html only has .card; other.html has none
    assert r.status in ("EXACT", "INFERRED") and w.target(r)[0] == "symbol" and w.target(r)[1] == "web/index.html"
    r = ref(w, p, "JS_DOM_QUERY", ".item")                                                    # querySelectorAll: the document is the target
    assert w.target(r) == ("file", "web/index.html") and r.evidence["details"]["matches"] == 2
    assert ref(w, p, "JS_DOM_QUERY", "button.btn").status in ("EXACT", "INFERRED")
    r = ref(w, p, "JS_DOM_QUERY", ".zzz")
    assert r.status == "UNRESOLVED" and r.reason == "no_static_match"
    assert ref(w, p, "JS_DOM_QUERY", ":not(").reason == "unsupported_construct"
    r = ref(w, p, "JS_DOM_QUERY", "#go")                                                      # jQuery
    assert r.status == "INFERRED" and "library_assumed" in r.evidence["caveats"]


def test_a_first_of_several_matches_is_inferred_and_says_so(tmp_path):
    w = run(tmp_path, {"p.html": '<script src="a.js"></script><i class="x"></i><i class="x"></i>', "a.js": "document.querySelector('.x');"})
    r = ref(w, "a.js", "JS_DOM_QUERY", ".x")
    assert r.status == "INFERRED" and "first_of_2_matches" in r.evidence["caveats"]


def test_classlist_operations_point_at_the_rules_that_style_the_class(tmp_path):
    w = run(tmp_path, SITE)
    p = "web/js/app.js"
    r = ref(w, p, "JS_CLASSLIST", "active", 0)
    assert r.status == "INFERRED" and w.target(r)[0] == "symbol" and "applied_at_run_time" in r.evidence["caveats"]
    assert w.view.symbols[r.target_symbol_id].name == ".active"                              # the plain `.active` rule, not `.btn.active`
    r = ref(w, p, "JS_CLASSLIST", "ghost")
    assert r.status == "UNRESOLVED" and r.reason == "definition_not_found"
    assert ref(w, p, "JS_CLASSLIST", "card").status == "INFERRED"                              # className = 'card shiny'
    assert ref(w, p, "JS_CLASSLIST", "shiny").reason == "definition_not_found"
    assert ref(w, p, "JS_CLASSLIST", "btn").status == "INFERRED"


def test_event_handlers_find_global_functions_of_the_documents_scripts(tmp_path):
    w = run(tmp_path, SITE)
    p = "web/index.html"
    r = ref(w, p, "HTML_EVENT_HANDLER", "start()")
    assert r.status == "EXACT" and w.target(r)[0] == "symbol" and w.view.symbols[r.target_symbol_id].name == "start"
    assert ref(w, p, "HTML_EVENT_HANDLER", "missing()").reason == "definition_not_found"
    r = ref(w, p, "HTML_EVENT_HANDLER", "alert(1)")
    assert r.status == "EXTERNAL" and r.evidence["external"]["origin"] == "browser_global"
    assert ref(w, p, "HTML_EVENT_HANDLER", "x = 1").reason == "unsupported_construct"
    r = ref(w, p, "HTML_EVENT_HANDLER", "Mod.run()")
    assert r.status == "UNRESOLVED"                                                           # Mod is not defined by any classic script of the page


def test_module_scripts_do_not_export_to_window(tmp_path):
    w = run(tmp_path, {"p.html": '<button onclick="run()">x</button><script type="module" src="m.js"></script>', "m.js": "export function run() {}"})
    r = ref(w, "p.html", "HTML_EVENT_HANDLER", "run()")
    assert r.status == "UNRESOLVED" and r.reason == "not_a_global"


def test_script_documents_follow_relative_imports(tmp_path):
    w = run(tmp_path, {"p.html": '<div id="deep"></div><script type="module" src="main.js"></script>', "main.js": "import './lib/util.js';",
                       "lib/util.js": "document.getElementById('deep');"})
    r = ref(w, "lib/util.js", "JS_DOM_ID", "deep")
    assert r.status == "EXACT" and "no_known_document" not in r.evidence.get("caveats", [])


def test_templated_documents_cap_element_links_at_inferred(tmp_path):
    w = run(tmp_path, {"p.html": '{% block b %}<div id="x"></div>{% endblock %}<script src="a.js"></script>', "a.js": "document.getElementById('x');\ndocument.getElementById('y');"})
    r = ref(w, "a.js", "JS_DOM_ID", "x")
    assert r.status == "INFERRED" and "templated_document" in r.evidence["caveats"]
    assert "a_document_is_generated_by_a_template" in ref(w, "a.js", "JS_DOM_ID", "y").evidence["caveats"]


def test_inline_scripts_use_their_own_document(tmp_path):
    w = run(tmp_path, {"p.html": '<div id="here"></div><script>document.getElementById("here"); document.getElementById("gone");</script>'})
    assert ref(w, "p.html", "JS_DOM_ID", "here").status == "EXACT"
    assert ref(w, "p.html", "JS_DOM_ID", "gone").reason == "id_not_found"


def test_a_query_from_an_unloaded_script_is_capped_too(tmp_path):
    w = run(tmp_path, {"p.html": '<i class="x"></i>', "orphan.js": "document.querySelector('.x');"})
    r = ref(w, "orphan.js", "JS_DOM_QUERY", ".x")
    assert r.status == "INFERRED" and "no_known_document" in r.evidence["caveats"]
