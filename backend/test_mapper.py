
import uuid
from pathlib import Path
from collections import Counter

from app.services.parser.parser_manager import ParserManager
from app.services.row_mapper import map_file_row, map_contents

repo_path = Path("workspaces/AshirwadKumar950/CityMatch")

repo_id = uuid.uuid4()
result = ParserManager(repo_root=repo_path).parse_repository()

totals = Counter()

for info in result.files:
    file_id = uuid.uuid4()

    file_row = map_file_row(info, repo_id, file_id, None)
    contents = map_contents(info, repo_id, file_id)

    totals["files"] += 1

    for name in (
        "imports",
        "symbols",
        "parameters",
        "variables",
        "function_calls",
        "unresolved_references",
    ):
        totals[name] += len(getattr(contents, name))

print("\n========== MAPPER TEST ==========")
print("Repository:", repo_path)
print("Mapped records:", dict(totals))

print("\n========== SAMPLE FILE ROW ==========")
print(file_row)

print("\n========== SAMPLE SYMBOL ROW ==========")
if contents.symbols:
    print(contents.symbols[0])

print("\n========== SAMPLE IMPORT ROW ==========")
if contents.imports:
    print(contents.imports[0])
