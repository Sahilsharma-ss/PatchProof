# Python reference resolution: Tier B evaluation (R8)

Status: **closed (R8), figures provisional.** The corpus (anyio, alembic, mako) was approved by the project owner on 2026-12-04 (D10). The sample is small and the labels were produced by model agents, not people. Read the limitations before quoting any number.

## 1. Method

* **Corpus (Tier B).** Three installed, MIT-licensed packages read from site-packages as source (not executed, nothing
  downloaded): `anyio` (46 files), `alembic` (79), `mako` (33). Manifests: `backend/tests/benchmarks/resolution/tier_b/manifests/`.
  Third-party code is not committed.
* **Sampling.** `tier_b/sampling.py`, seed 7, blind: sheets show source and site only, never resolver output. 128 sites in
  total (anyio 47, alembic 47, mako 34), drawn across calls, imports and base classes, then split into a dev part and a held-out test part.
* **Labelling.** Two labellers per package (six model agents), working only from the source and `LABELLING_PROTOCOL.md`;
  they had no access to resolver output. Raw files: `tier_b/labels/raw/`; final labels: `tier_b/labels/<pkg>.final.jsonl`.
* **Agreement.** Verdict agreement 100 % and Cohen's kappa 1.0 on all three packages (47, 47, 34 sites), full agreement
  including targets. One protocol deviation was normalised before comparing: for a module-level variable import (`NameFilterType`)
  labeller B wrote `file::name`, the protocol says file path only; B's line was corrected, original kept in `raw/`.
  No disagreements needed adjudication. **This agreement is weak evidence of correctness**: both labellers are the same model
  family following the same written rules, so shared misreadings are not detected.
* **Evaluation order.** Dev split first (to look for bugs), test split once. The dev split found two misses; I did **not** change the
  resolver (two samples are not a basis for tuning, and the root causes are known limitations, section 3), so the test split is
  uncontaminated by this evaluation. The resolver version is `RESOLVER_VERSION = 4`.
* Metrics: precision = linked and correct / linked; recall = linked and correct / sites with an internal label; a wrong link and an
  over-link (linking something labelled ambiguous or unresolvable) both count against precision. Wilson 95 % intervals. Baseline:
  name-only matching on the same sites.

## 2. Results (dev + test combined; 128 sites, of which 50 have an internal answer for calls/imports/bases)

| | linked & correct | wrong | over-link | missed | precision [95 % CI] | recall [95 % CI] |
|---|---|---|---|---|---|---|
| Resolver | 47 | 0 | 0 | 3 | 100 % [92.4, 100] | 94.0 % [83.8, 97.9] |
| Name-only baseline | 22 | 0 | 6 | 12 | 78.6 % [60.5, 89.8] | 64.7 % [47.9, 78.5] |

Per split: dev 13 correct / 0 wrong / 2 missed; test 34 correct / 0 wrong / 1 missed. EXACT links were correct in every package
(anyio 9/9 test, alembic 5/5, mako 11/11); INFERRED links 2/2, 5/5, 2/2 on the test split (and 1/1, 3/3 on dev). Calibration intervals are
wide (n of 2 to 11 per cell), so "EXACT is more reliable than INFERRED" is **not** established here, only "no errors seen".

## 3. Error analysis (all three misses, plus the divergences from the labels)

| Site | Label | Resolver | Root cause |
|---|---|---|---|
| anyio `_synchronization.py:93`, `to_thread.py:80` (`get_async_backend().create_event`) | internal (inferred) | UNRESOLVED `untyped_receiver` | The receiver is a call result. The resolver types names and `self` attributes, not the return value of a call used as a receiver (`f().m`). Recoverable: `get_async_backend` has a return annotation. |
| anyio `to_process.py:86` (`process.aclose`) | internal (inferred) | UNRESOLVED `untyped_receiver` | `process` is bound by `async with ... as process`; with-bindings are not typed. |
| anyio `_futures.py:189` | unresolvable | UNRESOLVED `external_base` | Withheld, correct outcome, different reason code; counted as a divergence, not an error in link terms. |
| alembic `ddl/sqlite.py:23` (`compiles`) | external third_party | UNRESOLVED `rebound` | Name is defined under `TYPE_CHECKING` and imported at runtime; the resolver refuses to pick. Withheld, correct to refuse. |

All remaining failures are of the "prefer unresolved" kind. No wrong or over-linked site was observed, so no precision bug is
known from this sample; the sample is too small to exclude a rate of up to about 8 % (upper confidence bound on the error rate).
Both miss classes (call-result receivers, `with ... as` bindings) go on the backlog; neither was fixed in R8.

## 4. Descriptive runs on whole packages (no labels, so no accuracy claim)

Local machine, one process, full resolution from parsed facts (parsing time excluded):

| Package | Files | Symbols | Sites | Resolution time | Python heap peak |
|---|---|---|---|---|---|
| mako | 33 | 646 | 2,177 | 0.44 s | 9 MB |
| anyio | 46 | 1,341 | 4,364 | 1.02 s | 19 MB |
| alembic | 79 | 1,466 | 6,986 | 1.45 s | 27 MB |
| SQLAlchemy 2.1.8 (MIT, scale only) | 258 | 13,662 | 45,037 | 11.8 s | 192 MB (process RSS peak 424 MB) |

Calls on SQLAlchemy: EXACT 7,963, INFERRED 4,736, AMBIGUOUS 1,149, EXTERNAL 7,866, UNRESOLVED 12,042 of 33,756. The dominant
unresolved reason is `untyped_receiver` (9,778 of 12,042, 81 %), which matches the misses above: **the main limit on coverage
is receiver typing, not name lookup.** Imports: 6,034 EXACT, 2,765 EXTERNAL, 140 AMBIGUOUS, 72 UNRESOLVED. No file was PARTIAL or FAILED.
The synthetic 300-file incremental timings are in doc 08 (R6).

## 5. Limitations

1. 128 sites, 50 with an internal answer: wide intervals; a result of "0 wrong" is consistent with a true error rate of a few percent.
2. Labellers are model agents with identical instructions. Kappa 1.0 reflects shared reading of the protocol, not independent truth.
   A human review of the 128 labels (especially the 50 internal ones and every "unresolvable") is still needed before any accuracy claim is made externally.
3. Three libraries by one style of Python (typed, mostly modern). Dynamic-heavy or untyped code (Django-style, metaprogramming) is not represented.
4. The corpus was proposed by the assistant and approved by the project owner on 2026-12-04 (D10).
5. The dev/test split is not a clean generalisation test for the resolver as a whole: Tier A fixtures were written by the resolver's author.
6. Labelling of the same errors would have been different had the labellers not known the "withhold rather than guess" rule; the
   `unresolvable` labels follow the written protocol.
7. Only Python was evaluated. Migration 0006 is not applied to Supabase.
