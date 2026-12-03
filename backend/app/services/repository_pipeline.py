# app/services/repository_pipeline.py
from pathlib import Path
from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import persist_parse_result

def run_parse_stage(db, repository_version, workspace_path: str | Path):
    manager = ParserManager(repo_root=workspace_path)   # repo_root gives correct relative paths
    result = manager.parse_repository()
    persist_parse_result(db, repository_version, result)
    return result