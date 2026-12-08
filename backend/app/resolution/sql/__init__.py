"""Resolution of SQL references (design doc 17, section 6). Registers the reason codes and reference kinds of this package."""
from ..reference_kinds import register_kinds
from ..types import register_reasons

register_reasons("sql", (
    "object_not_found",           # no table, view, function, type, ... of that name in the repository's schema history at that point
    "object_dropped",             # the object existed and an earlier statement dropped it
    "object_renamed",             # the object existed under this name and was renamed
    "column_not_found",           # the table is known and has no such column at that point
    "column_dropped",
    "column_renamed",
    "columns_unknown",            # the table's columns are not statically known (LIKE, AS SELECT, INHERITS, SELECT * view)
    "ambiguous_column",           # an unqualified column that more than one table in scope has
    "candidates_incomplete",      # an unqualified column and a candidate table that is unknown: it cannot be attributed
    "arity_mismatch",             # a routine of that name exists, none takes that many arguments
    "identifier_case_mismatch",   # an object differs only in letter case and the dialect distinguishes it
    "wrong_object_type",          # the name denotes an object of another kind (a view where a table is required)
    "multiple_schemas",           # unqualified name found in several schemas, none on the search path
    "dynamic_sql",
))

register_kinds("sql", {
    "SQL_TABLE_REF": "a table (or view) named by a statement (qualifier = role: from, join, insert, update, delete, index, trigger_table, ...)",
    "SQL_COLUMN_REF": "a column named by a statement, bound to its table within the query when the syntax decides it",
    "SQL_FOREIGN_KEY": "FOREIGN KEY ... REFERENCES table",
    "SQL_FK_COLUMN": "a referenced column of a foreign key",
    "SQL_CONSTRAINT_COLUMN": "a column named by a constraint, index or policy of a table",
    "SQL_FUNCTION_REF": "a function or procedure called by a statement, trigger, default or index",
    "SQL_TYPE_REF": "a user-defined type (enum, domain, composite) used by a column or function",
    "SQL_TRIGGER_FUNCTION": "EXECUTE FUNCTION f() of a trigger",
    "SQL_SEQUENCE_REF": "nextval('seq')",
})
