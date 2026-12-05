"""
Dry run of parse + row mapping for a directory. Touches no database and writes nothing.

    python -m scripts.dry_run_parse <path-to-source-tree>

Prints files by language, failed and unsupported files, and how many rows each table would receive.
"""
import sys, uuid
from collections import Counter
from pathlib import Path

from app.services.parser.parser_manager import ParserManager
from app.services.row_mapper import map_contents, map_file_row

root = Path(sys.argv[1]).resolve()
result = ParserManager(repo_root=root).parse_repository()
repo_id = uuid.uuid4()

totals = Counter()
for info in result.files:
    fid = uuid.uuid4()
    map_file_row(info, repo_id, fid, None)
    c = map_contents(info, repo_id, fid)
    for name in ("imports", "symbols", "parameters", "variables",
                 "function_calls", "unresolved_references"):
        totals[name] += len(getattr(c, name))

print("files by language :", result.count_by_language())
print("failed files      :", [(f.relative_path, f.parse_error) for f in result.failed])
print("unsupported files :", len(result.unsupported), result.unavailable_languages)
print("rows to insert    :", dict(totals))