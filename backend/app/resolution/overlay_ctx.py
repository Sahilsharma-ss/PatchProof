"""
Where a PR job's resolution results go (docs/23, section 9). A PR job resolves the WHOLE layered view (MAIN files not replaced
by the PR, plus the overlay files) but must never write MAIN's rows. Results for rows that belong to the overlay's own files
are written in place, as for any snapshot. A result for a MAIN row that differs from what MAIN stores is not written: it is
collected here and stored as an override (`pr_resolution_overrides`, `pr_edge_overrides`), which the effective view applies.
A MAIN row whose result is unchanged needs nothing.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field


@dataclass
class OverlayCtx:
    pr_snapshot_id: uuid.UUID
    owned_rows: dict[str, set] = field(default_factory=lambda: {"CALL": set(), "IMPORT": set(), "REFERENCE": set()})
    owned_symbols: set = field(default_factory=set)
    resolution_overrides: dict[tuple[str, uuid.UUID], dict] = field(default_factory=dict)
    edge_overrides: dict[tuple[uuid.UUID, str], dict] = field(default_factory=dict)

    def owns_row(self, kind: str, row_id) -> bool:
        return row_id in self.owned_rows[kind]

    def owns_symbol(self, symbol_id) -> bool:
        return symbol_id in self.owned_symbols
