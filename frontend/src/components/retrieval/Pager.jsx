import { ChevronLeft, ChevronRight } from "lucide-react";

import { Button } from "../common/Button";

/** Offset pagination controls for a backend `page` object { limit, offset, returned, has_more }. */
export function Pager({ page, onOffset, busy = false }) {
  if (!page) return null;
  const first = page.returned ? page.offset + 1 : 0;
  const last = page.offset + page.returned;
  return (
    <nav className="flex items-center justify-between gap-3 pt-3 text-sm" aria-label="Pagination">
      <span className="text-muted tabular-nums">{page.returned ? `${first}–${last}` : "No results"}{page.has_more ? "+" : ""}</span>
      <span className="flex gap-2">
        <Button size="sm" disabled={busy || page.offset === 0} onClick={() => onOffset(Math.max(0, page.offset - page.limit))}>
          <ChevronLeft size={14} aria-hidden="true" /> Previous
        </Button>
        <Button size="sm" disabled={busy || !page.has_more} onClick={() => onOffset(page.offset + page.limit)}>
          Next <ChevronRight size={14} aria-hidden="true" />
        </Button>
      </span>
    </nav>
  );
}
