
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.services.parser.models.parser_models import FileInfo
from app.services.repository_persistence import _persist_one
from app.services.row_mapper import FileContents


class TestRepositoryPersistence(unittest.TestCase):

    def test_existing_file_with_changed_bytes_that_fails_discards_its_old_facts(self):
        db = MagicMock()
        repo_id = uuid.uuid4()
        file_id = uuid.uuid4()

        info = FileInfo(
            file_path="example.py",
            relative_path="example.py",
            language="python",
            content_hash="new_hash",
            parse_error="SyntaxError: invalid syntax",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            status = _persist_one(
                db=db,
                repo_id=repo_id,
                root=Path(temp_dir),
                info=info,
                cur=(file_id, "old_hash", False),
                persist_free_names=True,
                symbol_id_map={},
            )

        # Changed bytes that no longer parse: the old facts must not stay presented as current (docs/22, section A).
        self.assertEqual(status, "failed:SyntaxError: invalid syntax")
        db.execute.assert_called()

    @patch("app.services.repository_persistence.map_contents")
    @patch("app.services.repository_persistence.map_file_row")
    def test_new_file_is_inserted(self, mock_file_row, mock_contents):
        db = MagicMock()
        repo_id = uuid.uuid4()

        info = FileInfo(
            file_path="example.py",
            relative_path="example.py",
            language="python",
            content_hash="hash123",
        )

        mock_file_row.return_value = {
            "file_id": uuid.uuid4(),
            "repo_id": repo_id,
            "file_path": "example.py",
        }

        mock_contents.return_value = FileContents()

        with tempfile.TemporaryDirectory() as temp_dir:
            status = _persist_one(
                db=db,
                repo_id=repo_id,
                root=Path(temp_dir),
                info=info,
                cur=None,
                persist_free_names=True,
                symbol_id_map={},
            )

        self.assertEqual(status, "added")
        self.assertGreaterEqual(db.execute.call_count, 1)
        mock_contents.assert_called_once()


if __name__ == "__main__":
    unittest.main()
