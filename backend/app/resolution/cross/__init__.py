"""Cross-language resolution (design doc 17, sections 7-8): DOM lookups, class names, CSS modules and stylesheet imports of JavaScript/TypeScript against HTML,
CSS and JSX; inline event handlers against scripts; embedded SQL and ORM mappings of Python/JavaScript/TypeScript/Java against the SQL schema."""
from ..reference_kinds import register_kinds
from ..types import register_reasons

register_reasons("cross", (
    "not_a_global",             # an inline event handler names a function that is not global (module scripts and bundled code do not export to `window`)
    "no_known_document",        # nothing in the repository loads this script
))

register_kinds("cross", {
    "JS_DOM_ID": "document.getElementById('x')",
    "JS_DOM_QUERY": "querySelector / querySelectorAll / closest / matches with a static selector, jQuery $('sel')",
    "JS_CLASSLIST": "element.classList.add/remove/toggle/contains('x'), className = 'x', jQuery addClass / removeClass / toggleClass / hasClass",
    "JS_CSS_MODULE_CLASS": "styles.foo where styles is a CSS-module import",
    "JS_STYLE_IMPORT": "import './x.css' / import styles from './x.module.css' / require('./x.css')",
    "HTML_EVENT_HANDLER": "inline onclick=\"fn(...)\"",
    "EMBEDDED_SQL_TABLE": "a table named by SQL embedded in Python/JavaScript/TypeScript/Java",
    "EMBEDDED_SQL_COLUMN": "a column named by embedded SQL",
    "ORM_TABLE_MAPPING": "a model class mapped to a table by explicit static evidence (__tablename__, @Table, @Entity, ...)",
    "ORM_COLUMN_MAPPING": "a model field mapped to a column by explicit static evidence",
})
