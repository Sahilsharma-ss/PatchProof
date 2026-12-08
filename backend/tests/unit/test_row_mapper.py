
import unittest
import uuid

from app.services.parser.models.parser_models import FileInfo, SymbolInfo
from app.services.row_mapper import map_contents


class TestRowMapper(unittest.TestCase):

    def setUp(self):
        self.repo_id = uuid.uuid4()
        self.file_id = uuid.uuid4()

    def make_symbol(self, name, symbol_type, parser_id, children=None):
        return SymbolInfo(
            name=name,
            symbol_type=symbol_type,
            start_line=1,
            end_line=10,
            qualified_name=name,
            symbol_id=parser_id,
            children=children or [],
        )

    def make_file_info(self, symbols):
        return FileInfo(
            file_path="example.py",
            relative_path="example.py",
            language="python",
            symbols=symbols,
        )

    def test_existing_symbol_uuid_is_reused(self):
        """Existing parser ID should reuse its database UUID."""

        parser_id = "example.py::User"
        existing_uuid = uuid.uuid4()

        symbol = self.make_symbol(
            "User",
            "CLASS",
            parser_id,
        )

        info = self.make_file_info([symbol])

        symbol_id_map = {
            parser_id: existing_uuid
        }

        result = map_contents(
            info,
            self.repo_id,
            self.file_id,
            symbol_id_map=symbol_id_map,
        )

        self.assertEqual(len(result.symbols), 1)

        self.assertEqual(
            result.symbols[0]["symbol_id"],
            existing_uuid,
        )

        self.assertEqual(
            result.symbols[0]["parser_symbol_id"],
            parser_id,
        )

    def test_new_symbol_gets_new_uuid(self):
        """New parser ID should receive a UUID and register it."""

        parser_id = "example.py::User"

        symbol = self.make_symbol(
            "User",
            "CLASS",
            parser_id,
        )

        info = self.make_file_info([symbol])

        symbol_id_map = {}

        result = map_contents(
            info,
            self.repo_id,
            self.file_id,
            symbol_id_map=symbol_id_map,
        )

        generated_uuid = result.symbols[0]["symbol_id"]

        self.assertIsInstance(generated_uuid, uuid.UUID)

        self.assertEqual(
            symbol_id_map[parser_id],
            generated_uuid,
        )

    def test_parent_child_uuid_mapping(self):
        """Child symbol should reference its parent's database UUID."""

        parent_id = "example.py::User"
        child_id = "example.py::User.get_profile"

        child = self.make_symbol(
            "get_profile",
            "FUNCTION",
            child_id,
        )

        parent = self.make_symbol(
            "User",
            "CLASS",
            parent_id,
            children=[child],
        )

        info = self.make_file_info([parent])

        result = map_contents(
            info,
            self.repo_id,
            self.file_id,
            symbol_id_map={},
        )

        self.assertEqual(len(result.symbols), 2)

        parent_row = result.symbols[0]
        child_row = result.symbols[1]

        self.assertEqual(
            child_row["parent_symbol_id"],
            parent_row["symbol_id"],
        )

    def test_existing_parent_and_new_child(self):
        """Existing parent UUID and new child UUID should coexist."""

        parent_id = "example.py::User"
        child_id = "example.py::User.get_profile"

        existing_parent_uuid = uuid.uuid4()

        child = self.make_symbol(
            "get_profile",
            "FUNCTION",
            child_id,
        )

        parent = self.make_symbol(
            "User",
            "CLASS",
            parent_id,
            children=[child],
        )

        info = self.make_file_info([parent])

        symbol_id_map = {
            parent_id: existing_parent_uuid
        }

        result = map_contents(
            info,
            self.repo_id,
            self.file_id,
            symbol_id_map=symbol_id_map,
        )

        parent_row = result.symbols[0]
        child_row = result.symbols[1]

        self.assertEqual(
            parent_row["symbol_id"],
            existing_parent_uuid,
        )

        self.assertEqual(
            child_row["parent_symbol_id"],
            existing_parent_uuid,
        )

        self.assertIn(child_id, symbol_id_map)


if __name__ == "__main__":
    unittest.main()
