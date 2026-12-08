"""The migration scripts form one linear chain; the permission-hardening migration is the official 0008."""
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[2]


def _script() -> ScriptDirectory:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    return ScriptDirectory.from_config(cfg)


def test_single_head_and_linear_history():
    script = _script()
    assert len(script.get_heads()) == 1
    revisions = list(script.walk_revisions())               # head first
    assert [r.revision for r in reversed(revisions)][:10] == [f"{i:04d}" for i in range(1, 11)]
    for r in revisions:
        assert not isinstance(r.down_revision, tuple), f"{r.revision} merges branches"
        assert not r.branch_labels


def test_0008_is_permission_hardening_after_0007():
    r = _script().get_revision("0008")
    assert r.down_revision == "0007"
    assert "ermission hardening" in r.doc


def test_no_unadopted_migration_drafts_left_behind():
    assert not (BACKEND / "migrations" / "proposed").exists()
