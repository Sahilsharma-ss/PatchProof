# Labelling protocol (Tier B, blind)

You are labelling, independently, what each *reference site* in a real repository points to. You are NOT evaluating a tool.
Do not look for, read or run any analysis tool, test or benchmark output of the PatchProof project; use only the repository
directories listed in manifest.json (field `path`) and your own reading. Do not read any file named key.json.

Each sheet entry: id, repo, file, line, kind, name, source (the source line). `file` is relative to the repo's `path`.
Open the file at that line, understand the reference, search the repository for what it denotes, and decide:

links = true   the reference denotes something that EXISTS in this repository and you can name exactly one target, determined
               statically by a careful developer (no running the app, no guessing runtime state).
links = false  anything else: external URL / CDN / third-party package not in the repo; target file or element missing;
               value only known at runtime (templates with variables, dynamic ids, computed selectors); several equally
               plausible targets you cannot choose between (put note "ambiguous"); the construct is not actually a reference.
unsure = true  you cannot decide after a reasonable look (do not guess).

Target format when links = true (path relative to the repo path, forward slashes):
  a file                      "static/app.js"
  an HTML element by id       "templates/index.html:#main"
  a CSS rule (class selector) "static/style.css:.btn"   (the rule that most plausibly styles it; if several files define it, links=false, note "ambiguous")
  a CSS custom property       the file declaring it: "css/petclinic.css"
  a font-face / @keyframes    the file that defines it
  an SQL table                "db/schema.sql:table owners"
  an SQL column               "db/schema.sql:col last_name of owners"
  a function                  "db/schema.sql:function f"
If you can name the file but not the exact entity, give just the file path.
`name` is how the reference spells its target; `kind` says what sort of reference it is (HTML_SCRIPT_SRC = <script src>, HTML_ID_DECL =
an element declaring an id, which links to the CSS rules/scripts that use it, HTML_FRAGMENT = href="#x", JS_DOM_ID = getElementById,
JS_CLASSLIST = classList.add/remove/toggle, CSS_VAR_USE = var(--x), EMBEDDED_SQL_* = SQL inside a string in Python/Java/JS,
SQL_* = within .sql files, ORM_* = annotation mapping to table/column). For kinds whose direction is unclear, label what the
named thing resolves to; when it is an id/class declaration, label the CSS rule or script use if exactly one exists, else links=false.

Output: a JSON object {id: {"links": bool, "target": str|null, "note": str, "unsure": bool(optional)}} for EVERY id in your chunk,
written to the output path you were given. Valid JSON only. Be conservative and consistent; precision of your labels matters more than speed.
