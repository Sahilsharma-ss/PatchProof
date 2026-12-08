"""
Dirty-set planning for incremental resolution (design doc 08, section 9). Language-independent: it reads only the
stored reference rows and their evidence, never a language's rules.

Because a resolver is a pure function of the layer (the same facts give the same results whatever subset is asked
for), incremental resolution is correct exactly when the files re-resolved include every file whose stored result
would differ. Those files are:

  1. files whose stored references are PENDING, were written by an older resolver version, or whose ambiguity
     candidates no longer match (a candidate was deleted under them);
  2. files that were added or rewritten by the scan;
  3. the reverse closure of 1 and 2 over the DEPENDENCY edges of the stored results: imports' target files, ambiguity
     candidates, call targets, and every file the evidence says was consulted. A result whose consulted list was
     truncated (more than MAX_CONSULTED files) cannot be traced, so its file is re-resolved whenever anything is;
  4. when the set of files changed (added/removed), a module that was missing or ambiguous may now resolve
     differently: the service re-resolves ALL imports of the language first (cheap) and adds the files whose import
     results changed.

Over-approximating is safe (a file is re-resolved and nothing changes); under-approximating is the bug, and the
differential test (incremental result equals a from-scratch full resolution after random edit sequences) is the guard.
"""
from __future__ import annotations

import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

from .types import MAX_CANDIDATES, MAX_CONSULTED


@dataclass
class Dependencies:
    deps: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=lambda: defaultdict(set))   # file -> files it depends on
    unbounded: set[uuid.UUID] = field(default_factory=set)

    def reverse(self) -> dict[uuid.UUID, set[uuid.UUID]]:
        rev: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        for f, targets in self.deps.items():
            for t in targets:
                rev[t].add(f)
        return rev


_SCOPE = "f.repo_id = :r AND f.snapshot_id = :s AND f.language = ANY(:langs)"


def _params(repo_id, snapshot_id, languages, **more):
    return {"r": repo_id, "s": snapshot_id, "langs": list(languages), **more}


def stale_files(db: Session, repo_id, snapshot_id, languages: Iterable[str], version: int, *,
                ref_kinds: Iterable[str] = (), edge_types: Iterable[str] = ()) -> set[uuid.UUID]:
    """Files holding a reference that is PENDING, from an older resolver version, or inconsistent with its candidates."""
    p = _params(repo_id, snapshot_id, languages, v=version, cap=MAX_CANDIDATES, kinds=list(ref_kinds),
                edges=list(edge_types))
    out: set[uuid.UUID] = set()
    queries = [
        f"""SELECT DISTINCT c.source_file_id FROM function_calls c JOIN files f ON f.repo_id = c.repo_id AND f.file_id = c.source_file_id
            WHERE {_SCOPE} AND (c.resolution = 'PENDING' OR c.resolver_version IS DISTINCT FROM :v
              OR (c.resolution = 'AMBIGUOUS' AND LEAST(c.candidate_count, :cap) <>
                  (SELECT count(*) FROM reference_candidates rc WHERE rc.call_id = c.call_id)))""",
        f"""SELECT DISTINCT i.file_id FROM imports i JOIN files f ON f.repo_id = i.repo_id AND f.file_id = i.file_id
            WHERE {_SCOPE} AND (i.resolution = 'PENDING' OR i.resolver_version IS DISTINCT FROM :v
              OR (i.resolution = 'AMBIGUOUS' AND LEAST(i.candidate_count, :cap) <>
                  (SELECT count(*) FROM reference_candidates rc WHERE rc.import_id = i.import_id)))""",
        f"""SELECT DISTINCT s.file_id FROM relationships r JOIN symbols s ON s.repo_id = r.repo_id AND s.symbol_id = r.source_symbol_id
            JOIN files f ON f.repo_id = s.repo_id AND f.file_id = s.file_id
            WHERE {_SCOPE} AND r.relationship_type IN ('INHERITS', 'IMPLEMENTS', 'OVERRIDES') AND r.resolver_version IS DISTINCT FROM :v""",
    ]
    if p["kinds"]:
        queries.append(f"""SELECT DISTINCT e.file_id FROM entity_references e JOIN files f ON f.repo_id = e.repo_id AND f.file_id = e.file_id
            WHERE {_SCOPE} AND e.ref_kind = ANY(:kinds) AND (e.resolution = 'PENDING' OR e.resolver_version IS DISTINCT FROM :v
              OR (e.resolution = 'AMBIGUOUS' AND LEAST(e.candidate_count, :cap) <>
                  (SELECT count(*) FROM reference_candidates rc WHERE rc.ref_id = e.ref_id)))""")
    if p["edges"]:
        queries.append(f"""SELECT DISTINCT s.file_id FROM relationships r JOIN symbols s ON s.repo_id = r.repo_id AND s.symbol_id = r.source_symbol_id
            JOIN files f ON f.repo_id = s.repo_id AND f.file_id = s.file_id
            WHERE {_SCOPE} AND r.relationship_type = ANY(:edges) AND r.resolver_version IS DISTINCT FROM :v""")
    for q in queries:
        out |= {row[0] for row in db.execute(text(q), p)}
    return out


MAX_NAME_SEEDS = 400


def _like_escape(name: str) -> str:
    return name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def files_mentioning_names(db: Session, repo_id, snapshot_id, languages: Iterable[str], names: Iterable[str], *,
                           ref_kinds: Iterable[str] = ()) -> set[uuid.UUID]:
    """
    Files holding a reference (of ANY resolution, including EXACT) whose text mentions one of `names`: calls by name,
    imports by name or module, entity references, and class declarations naming a base. A new or changed candidate with
    one of these names can change such a reference's result even though the file never consulted the changed file.
    Over-approximate by design (suffix match); with more than MAX_NAME_SEEDS names every file of the language qualifies.
    """
    names = sorted({n for n in names if n})
    if not names:
        return set()
    p = _params(repo_id, snapshot_id, languages)
    if len(names) > MAX_NAME_SEEDS:
        return {r[0] for r in db.execute(text(f"SELECT f.file_id FROM files f WHERE {_SCOPE}"), p)}
    p["suffix"] = ["%" + _like_escape(n) for n in names]
    p["inside"] = ["%" + _like_escape(n) + "%" for n in names]
    p["kinds"] = list(ref_kinds)
    out: set[uuid.UUID] = set()
    queries = [
        f"SELECT DISTINCT c.source_file_id FROM function_calls c JOIN files f ON f.repo_id = c.repo_id AND f.file_id = c.source_file_id "
        f"WHERE {_SCOPE} AND c.called_name LIKE ANY(:suffix)",
        f"SELECT DISTINCT i.file_id FROM imports i JOIN files f ON f.repo_id = i.repo_id AND f.file_id = i.file_id "
        f"WHERE {_SCOPE} AND (i.imported_name LIKE ANY(:suffix) OR i.module_name LIKE ANY(:suffix))",
        f"SELECT DISTINCT s.file_id FROM symbols s JOIN files f ON f.repo_id = s.repo_id AND f.file_id = s.file_id "
        f"WHERE {_SCOPE} AND s.extra::text LIKE ANY(:inside) AND s.symbol_type IN ('CLASS', 'INTERFACE', 'ENUM', 'STRUCT', 'TRAIT')",
    ]
    if p["kinds"]:
        queries.append(f"SELECT DISTINCT e.file_id FROM entity_references e JOIN files f ON f.repo_id = e.repo_id AND f.file_id = e.file_id "
                       f"WHERE {_SCOPE} AND e.ref_kind = ANY(:kinds) AND (e.ref_name LIKE ANY(:suffix) OR e.qualifier LIKE ANY(:suffix))")
    for q in queries:
        out |= {row[0] for row in db.execute(text(q), p)}
    return out


def load_dependencies(db: Session, repo_id, snapshot_id, languages: Iterable[str], *,
                      ref_kinds: Iterable[str] = ()) -> Dependencies:
    p = _params(repo_id, snapshot_id, languages, cap=MAX_CONSULTED, kinds=list(ref_kinds))
    # Evidence names files by path, and may name files of ANOTHER language (a script reading an HTML page): look up every
    # file of the snapshot.
    path_to_id = {path: fid for path, fid in db.execute(
        text("SELECT f.file_path, f.file_id FROM files f WHERE f.repo_id = :r AND f.snapshot_id = :s"), p)}
    dep = Dependencies()

    def add(rows):
        for src, tgt in rows:
            if tgt is not None and tgt != src:
                dep.deps[src].add(tgt)

    add(db.execute(text(f"""SELECT i.file_id, i.target_file_id FROM imports i JOIN files f ON f.repo_id = i.repo_id AND f.file_id = i.file_id
                            WHERE {_SCOPE} AND i.target_file_id IS NOT NULL"""), p))
    add(db.execute(text(f"""SELECT i.file_id, rc.candidate_file_id FROM reference_candidates rc
                            JOIN imports i ON i.repo_id = rc.repo_id AND i.import_id = rc.import_id
                            JOIN files f ON f.repo_id = i.repo_id AND f.file_id = i.file_id
                            WHERE {_SCOPE} AND rc.candidate_file_id IS NOT NULL"""), p))
    add(db.execute(text(f"""SELECT c.source_file_id, s.file_id FROM function_calls c
                            JOIN symbols s ON s.repo_id = c.repo_id AND s.symbol_id = c.target_symbol_id
                            JOIN files f ON f.repo_id = c.repo_id AND f.file_id = c.source_file_id WHERE {_SCOPE}"""), p))
    add(db.execute(text(f"""SELECT c.source_file_id, s.file_id FROM reference_candidates rc
                            JOIN function_calls c ON c.repo_id = rc.repo_id AND c.call_id = rc.call_id
                            JOIN symbols s ON s.repo_id = rc.repo_id AND s.symbol_id = rc.candidate_symbol_id
                            JOIN files f ON f.repo_id = c.repo_id AND f.file_id = c.source_file_id WHERE {_SCOPE}"""), p))
    add(db.execute(text(f"""SELECT src.file_id, tgt.file_id FROM relationships r
                            JOIN symbols src ON src.repo_id = r.repo_id AND src.symbol_id = r.source_symbol_id
                            JOIN symbols tgt ON tgt.repo_id = r.repo_id AND tgt.symbol_id = r.target_symbol_id
                            JOIN files f ON f.repo_id = src.repo_id AND f.file_id = src.file_id WHERE {_SCOPE}"""), p))
    if p["kinds"]:
        add(db.execute(text(f"""SELECT e.file_id, e.target_file_id FROM entity_references e JOIN files f ON f.repo_id = e.repo_id AND f.file_id = e.file_id
                                WHERE {_SCOPE} AND e.ref_kind = ANY(:kinds) AND e.target_file_id IS NOT NULL"""), p))
        add(db.execute(text(f"""SELECT e.file_id, s.file_id FROM entity_references e JOIN symbols s ON s.repo_id = e.repo_id AND s.symbol_id = e.target_symbol_id
                                JOIN files f ON f.repo_id = e.repo_id AND f.file_id = e.file_id
                                WHERE {_SCOPE} AND e.ref_kind = ANY(:kinds)"""), p))
        add(db.execute(text(f"""SELECT e.file_id, rc.candidate_file_id FROM reference_candidates rc
                                JOIN entity_references e ON e.repo_id = rc.repo_id AND e.ref_id = rc.ref_id
                                JOIN files f ON f.repo_id = e.repo_id AND f.file_id = e.file_id
                                WHERE {_SCOPE} AND e.ref_kind = ANY(:kinds) AND rc.candidate_file_id IS NOT NULL"""), p))
        add(db.execute(text(f"""SELECT e.file_id, s.file_id FROM reference_candidates rc
                                JOIN entity_references e ON e.repo_id = rc.repo_id AND e.ref_id = rc.ref_id
                                JOIN symbols s ON s.repo_id = rc.repo_id AND s.symbol_id = rc.candidate_symbol_id
                                JOIN files f ON f.repo_id = e.repo_id AND f.file_id = e.file_id
                                WHERE {_SCOPE} AND e.ref_kind = ANY(:kinds)"""), p))
    # every file a result says it read
    tables = [("function_calls", "c.source_file_id"), ("imports", "c.file_id")]
    if p["kinds"]:
        tables.append(("entity_references", "c.file_id"))
    for table, owner in tables:
        alias = "c"
        kind_filter = f" AND {alias}.ref_kind = ANY(:kinds)" if table == "entity_references" else ""
        for src, path in db.execute(text(f"""
                SELECT DISTINCT {owner}, p.path FROM {table} {alias}
                JOIN files f ON f.repo_id = {alias}.repo_id AND f.file_id = {owner}
                CROSS JOIN LATERAL jsonb_array_elements_text({alias}.evidence #> '{{completeness,consulted}}') AS p(path)
                WHERE {_SCOPE}{kind_filter}"""), p):
            if path in path_to_id:
                add([(src, path_to_id[path])])
        dep.unbounded |= {r[0] for r in db.execute(text(f"""
                SELECT DISTINCT {owner} FROM {table} {alias} JOIN files f ON f.repo_id = {alias}.repo_id AND f.file_id = {owner}
                WHERE {_SCOPE}{kind_filter} AND ({alias}.evidence #>> '{{completeness,consulted_count}}')::int > :cap"""), p)}
    for src, path in db.execute(text(f"""
            SELECT DISTINCT s.file_id, p.path FROM relationships r
            JOIN symbols s ON s.repo_id = r.repo_id AND s.symbol_id = r.source_symbol_id
            JOIN files f ON f.repo_id = s.repo_id AND f.file_id = s.file_id
            CROSS JOIN LATERAL jsonb_array_elements_text(r.evidence #> '{{completeness,consulted}}') AS p(path)
            WHERE {_SCOPE}"""), p):
        if path in path_to_id:
            add([(src, path_to_id[path])])
    return dep


def reverse_closure(seed: Iterable[uuid.UUID], dependencies: Dependencies) -> set[uuid.UUID]:
    """`seed` plus every file that (transitively) depends on a file in it; truncated-evidence files join when seed is non-empty."""
    seed = set(seed)
    if not seed:
        return set()
    rev = dependencies.reverse()
    out = set(seed) | dependencies.unbounded
    queue = deque(out)
    while queue:
        f = queue.popleft()
        for dependent in rev.get(f, ()):
            if dependent not in out:
                out.add(dependent)
                queue.append(dependent)
    return out
