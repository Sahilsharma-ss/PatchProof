/** Files in these languages carry entity references (HTML, CSS, SQL, and the programming languages that point into them). */
export const ENTITY_LANGUAGES = ["html", "css", "sql", "javascript", "typescript", "python", "java"];
/** Entity types of the non-programming languages (and the cross-language entities of programming-language files). */
export const isEntityType = (type) => /^(HTML_|CSS_|SQL_)/.test(type || "") || type === "JSX_ELEMENT";

export const KIND_LABELS = {
  HTML_SCRIPT_SRC: "Script", HTML_STYLESHEET_LINK: "Stylesheet link", HTML_LINK_RESOURCE: "Linked resource", HTML_IMG_SRC: "Image", HTML_MEDIA_SRC: "Media",
  HTML_ANCHOR_HREF: "Hyperlink", HTML_FORM_ACTION: "Form action", HTML_FRAGMENT: "Fragment link", HTML_LABEL_FOR: "Label for", HTML_ID_REF: "Id reference",
  HTML_ID_DECL: "Id declaration", HTML_EVENT_HANDLER: "Inline event handler",
  CSS_IMPORT: "@import", CSS_URL: "url()", CSS_FONT_SRC: "Font source", CSS_VAR_USE: "var()", CSS_ANIMATION_NAME: "Animation", CSS_FONT_FAMILY_USE: "Font family", CSS_COMPOSES: "composes",
  SQL_TABLE_REF: "Table", SQL_COLUMN_REF: "Column", SQL_FOREIGN_KEY: "Foreign key", SQL_FK_COLUMN: "Referenced column", SQL_CONSTRAINT_COLUMN: "Constraint column",
  SQL_FUNCTION_REF: "Function", SQL_TYPE_REF: "Type", SQL_TRIGGER_FUNCTION: "Trigger function", SQL_SEQUENCE_REF: "Sequence",
  JS_DOM_ID: "getElementById", JS_DOM_QUERY: "DOM query", JS_CLASSLIST: "Class name", JS_CSS_MODULE_CLASS: "CSS-module class", JS_STYLE_IMPORT: "Stylesheet import",
  EMBEDDED_SQL_TABLE: "Embedded SQL table", EMBEDDED_SQL_COLUMN: "Embedded SQL column", ORM_TABLE_MAPPING: "ORM table mapping", ORM_COLUMN_MAPPING: "ORM column mapping",
};
export const kindLabel = (k) => KIND_LABELS[k] || k.replace(/_/g, " ").toLowerCase();
