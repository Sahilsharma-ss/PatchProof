"""
Pin the indexed commit of each repository's MAIN snapshot in its local clone (refs/patchproof/indexed/<sha>).

Snapshots indexed before pinning existed have no pin, so an upstream force-push followed by a fetch and gc could
delete their commit. Dry run by default; `--apply` writes ONE git ref per repository in the local clone.
It reads the database (READ ONLY transaction) and never writes to it.

    python -m scripts.backfill_pins            # report
    python -m scripts.backfill_pins --apply
"""
import argparse
import subprocess

from sqlalchemy import select

import database.connection as conn
from app.retrieval import begin_read_transaction
from app.services import git_workspace
from database.models.repository import Repository
from database.models.snapshot import Snapshot


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    with conn.SessionLocal() as db:
        begin_read_transaction(db)
        rows = db.execute(select(Repository.full_name, Snapshot.commit_sha).join(
            Snapshot, Snapshot.repo_id == Repository.repo_id).where(Snapshot.kind == "MAIN", Snapshot.status == "READY")).all()
        db.rollback()
    for full_name, sha in rows:
        path = git_workspace.repo_path(full_name)
        ref = f"{git_workspace.PIN_NAMESPACE}/{sha}"
        if not (path / ".git").exists():
            print(f"{full_name}: clone missing, cannot pin")
            continue
        have = subprocess.run(["git", "-C", str(path), "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True).returncode == 0
        pinned = subprocess.run(["git", "-C", str(path), "rev-parse", "--verify", "-q", ref], capture_output=True).returncode == 0
        state = "already pinned" if pinned else ("commit MISSING (cannot pin)" if not have else ("pinning" if a.apply else "would pin"))
        print(f"{full_name}: {sha[:8]} {state}")
        if a.apply and have and not pinned:
            git_workspace.pin_commit(path, sha)


if __name__ == "__main__":
    main()
