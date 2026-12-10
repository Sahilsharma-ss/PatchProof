"""Error text shown to users carries no SQL or bound parameters; the log keeps them (app/public_errors.py)."""
import psycopg
from sqlalchemy.exc import DataError

from app.public_errors import PUBLIC_MAX, public_error, scrub

# The message a 0013 scan stored when indexing PatchProof itself (shortened ids), as the UI showed it.
STORED_0013 = (
    "reference resolution failed (references stay unresolved until the next scan): DataError: "
    "(psycopg.errors.StringDataRightTruncation) value too long for type character varying(40) "
    "[SQL: INSERT INTO reference_candidates (repo_id, import_id, candidate_symbol_id, candidate_file_id, rank, reason) "
    "VALUES (%(repo_id)s::UUID, %(import_id)s::UUID, %(candidate_symbol_id)s::UUID, %(candidate_file_id)s::UUID, "
    "%(rank)s::INTEGER, %(reason)s::VARCHAR)] [parameters: [{'repo_id': UUID('00910853-da1f-474c-a06a-dcf92fee21bd'), "
    "'import_id': UUID('4c8d7204-e284-4e0b-aa83-3de7335c5f91'), 'candi"
    " | 1 file(s) failed. backend/tests/benchmarks/resolution/fixtures/python/partial_failed/dead.py: SyntaxError: "
    "invalid syntax (dead.py, line 1)"
)


def test_public_error_keeps_the_database_message_and_drops_sql_and_parameters():
    exc = DataError("INSERT INTO reference_candidates (reason) VALUES (%(reason)s)", {"reason": "root:private/path"},
                    psycopg.errors.StringDataRightTruncation("value too long for type character varying(40)"))
    out = public_error(exc, "ab12cd34")
    assert out == "StringDataRightTruncation: value too long for type character varying(40) (log ref ab12cd34)"


def test_public_error_of_an_ordinary_exception_is_its_first_line_bounded():
    assert public_error(RuntimeError("first line\nsecond line")) == "RuntimeError: first line"
    assert public_error(ValueError()) == "ValueError"
    assert len(public_error(RuntimeError("x" * 5000))) == PUBLIC_MAX


def test_scrub_cleans_a_message_stored_before_sanitising_and_keeps_the_rest():
    out = scrub(STORED_0013)
    for gone in ("INSERT INTO", "[parameters", "00910853", "4c8d7204", "%(repo_id)s"):
        assert gone not in out
    assert "value too long for type character varying(40) [SQL details omitted]" in out
    assert out.endswith("1 file(s) failed. backend/tests/benchmarks/resolution/fixtures/python/partial_failed/dead.py: "
                        "SyntaxError: invalid syntax (dead.py, line 1)")
    assert scrub(None) is None and scrub("plain text") == "plain text"
    assert scrub("x (Background on this error at: https://sqlalche.me/e/21/9h9h)") == "x"
