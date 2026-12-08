"""
Facts that connect languages (design doc 17, sections 7-8), extracted from the SOURCE of programming-language files by a second, language-specific pass that
runs after the language's own extractor (attached by the parser manager, so the extractors themselves are unchanged):

  js_facts.py    JavaScript / TypeScript (tree-sitter): DOM lookups with a static argument (getElementById, querySelector[All], closest, matches, jQuery `$`),
                 classList operations, CSS-module member access, stylesheet imports, JSX / TSX elements with their ids and class names, embedded SQL strings,
                 explicit ORM mappings (TypeORM, Sequelize)
  py_facts.py    Python (ast): embedded SQL strings, explicit ORM mappings (SQLAlchemy, Django)
  java_facts.py  Java (tree-sitter): embedded SQL strings (JDBC, JdbcTemplate, native queries), explicit JPA mappings
  sql_strings.py what a string may be (a SQL query) and how it is analysed

Nothing here resolves: a fact says what the source WRITES (a static string, a dynamic expression, an annotation). A value built at run time is kept as a
dynamic reference and is never guessed.
"""
