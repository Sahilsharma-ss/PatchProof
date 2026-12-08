# Reference-resolution benchmark (Python, Tier A)

> R2: `--predictor resolver` scores whatever resolver the registry has for the language. It is a regression gate: the
> same author wrote labels and resolver, so a perfect score is not evidence of accuracy elsewhere.

Design: `docs/08_Reference_Resolution_Design.md` section 14. **No resolver exists yet**; this directory contains
the labelled corpus, the scorer and a name-only baseline, committed first so labels cannot be fitted to resolver output.

```bash
cd backend
python3 -m tests.benchmarks.resolution.run                 # metrics of the name-only baseline
python3 -m tests.benchmarks.resolution.run --predictor resolver   # the registered resolver for the language
python3 -m pytest tests/benchmarks -q                      # harness tests + fixture consistency
```

## Labelling principle

A label states what a careful reader can establish from **the repository sources, Python's language rules, and
knowing which names are builtins / stdlib / third-party modules**, but *not* from the contents of external
modules. So `from tkinter import *; print()` is `unresolvable wildcard_unknown` (we cannot see tkinter's
namespace), while `from p1 import *; from p2 import *` resolves a clash to `p2` (later star import wins).
Annotations are trusted (`inferred`). Labels do **not** reflect what the planned resolver can do: cases beyond
the design (flow-sensitive typing, star-import order) are labelled with the truth and show up as recall misses.

Tier `exact` = proven by lookups alone; `inferred` = needs an assumption (declared type, single assignment,
class hierarchy / possible override, own-root import, `PARTIAL` target file).

## Format

Labels are trailing `#=>` comments inside the fixture sources (they cannot drift from the code). Grammar and
parser: `harness/labels.py`. Every raw call and import the extractor produces must be labelled, and every
label must match a raw reference; otherwise the validator fails the run. `gap=E1` marks a label whose raw
reference the extractor currently fails to produce (see design doc section 12).

## Status (R0)

* 12 fixture packages, 125 labels (93 calls + 32 imports); 1 label depends on an extractor gap (E1, lambda bodies).
* The corpus is **smaller than the design target (~300 call sites, ~80 imports)**; it covers each hazard at least
  once but not repeatedly. It was written and labelled by the same author as the design, so it needs a second
  person's review before it is relied on (design 14.3). The fixtures are small, so many names are unique and
  the name-only baseline looks better here than it would on a large repository.
* Not yet present: hierarchy-fact labels (INHERITS/OVERRIDES), Tier B real-repository sample, trace audit.

## Adding a language to the benchmark

1. Write fixtures under `fixtures/<name>/<fixture>/` with labels in the language's comment syntax followed by `=>`
   (`//=>`, `--=>` ...); the grammar is the same for every language (`harness/labels.py`).
2. Register a `BenchmarkLanguage` in `harness/languages.py` (file extensions, comment marker, the extractor to call).
3. `python3 -m tests.benchmarks.resolution.run --language <name> --predictor name-only` works at once (baseline); the
   `resolver` predictor works as soon as a resolver for that language is registered. Nothing else in the harness changes.
   `test_extensibility.py` shows the whole path with a throw-away toy language.
