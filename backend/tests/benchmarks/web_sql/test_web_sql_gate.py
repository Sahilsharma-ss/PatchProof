"""Tier A regression gate for the HTML / CSS / SQL / cross-language resolvers. The same author wrote labels and resolvers, so this is NOT an accuracy figure:
it fails when a resolver changes an answer that was labelled by hand."""
import json
from collections import Counter

import pytest

from app.resolution.cross.resolver import CrossResolver
from app.resolution.sql.resolver import SqlResolver
from app.resolution.web.resolver import WebResolver
from tests.benchmarks.web_sql import run as bench
from tests.support.world import World

DIRS = bench.fixture_dirs()


@pytest.mark.parametrize("fixture", DIRS, ids=lambda d: d.name)
def test_every_label_agrees_with_the_resolvers(fixture):
    labels = json.loads((fixture / "labels.json").read_text())
    counts, problems = bench.score(fixture, labels)
    assert problems == [], "\n".join(problems)
    assert counts["wrong"] == counts["over_link"] == counts["missed"] == counts["misclassified"] == counts["no_reference"] == 0


def test_corpus_size_is_what_the_documentation_claims():
    n = sum(len(json.loads((d / "labels.json").read_text())) for d in DIRS)
    assert (len(DIRS), n) == (5, 68)


def test_the_labelled_kinds_cover_the_three_families():
    kinds = {l["kind"] for d in DIRS for l in json.loads((d / "labels.json").read_text())}
    assert {"HTML_SCRIPT_SRC", "HTML_FRAGMENT", "HTML_LABEL_FOR", "CSS_IMPORT", "CSS_FONT_FAMILY_USE", "SQL_COLUMN_REF", "SQL_FOREIGN_KEY", "SQL_TRIGGER_FUNCTION",
            "JS_DOM_ID", "JS_DOM_QUERY", "JS_CLASSLIST", "JS_CSS_MODULE_CLASS", "EMBEDDED_SQL_COLUMN", "ORM_TABLE_MAPPING", "HTML_EVENT_HANDLER"} <= kinds


@pytest.mark.parametrize("fixture", DIRS, ids=lambda d: d.name)
def test_resolvers_that_share_a_view_do_not_overwrite_each_other(fixture):
    """Each resolver answers only for the kinds it owns: running all three over one multi-language view equals running each over its own kinds."""
    w = World.from_dir(fixture)
    together: dict = {}
    seen: Counter = Counter()
    for cls in (WebResolver, SqlResolver, CrossResolver):
        got = cls(w.view).resolve_references()
        assert set(got) <= {r.ref_id for r in w.view.references.values() if r.kind in cls.reference_kinds}
        for k in got:
            seen[k] += 1
        together.update(got)
    assert all(n == 1 for n in seen.values())                    # no reference is answered by two resolvers


def test_the_name_only_baseline_is_worse_than_the_resolvers():
    totals = Counter()
    for d in DIRS:
        totals.update(bench.baseline(d, json.loads((d / "labels.json").read_text())))
    assert totals["baseline_wrong"] + totals["baseline_over_link"] > 0      # name matching links things it should not
    assert totals["baseline_missed"] > 0
