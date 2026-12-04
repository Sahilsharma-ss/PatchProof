# TypeScript resolution: Tier B evaluation

Status: **provisional.** Small sample; the corpus was proposed by the assistant and approved by the project owner on 2026-12-04 (the
TypeScript counterpart of D10); labels are from model agents, not people. Method as in `docs/09` and `docs/11`.

## 1. Method

* **Corpus.** TypeScript sources of four installed MIT packages (declaration files removed, not executed, not committed):
  zod 4.6.7 (`src/v4/core` and `classic`, tests excluded; 33 files), @tanstack/query-core 5.108.4 (23), @tanstack/react-query
  5.108.4 (23, `.tsx`), @asamuzakjp/css-color 5.1.11 (13). Provenance: `tier_b/manifests/corpus_typescript.json`. Whole-package
  counts: section 4.
* **Sampling.** Blind (extractor facts only), seed 7, 234 sites: 175 calls, 48 imports, 11 base classes (`extends` and `implements`);
  30% dev / 70% test by id hash.
* **Labelling.** Two independent model agents per package from `LABELLING_PROTOCOL_TS.md`, source only, no resolver output. Raw files
  `tier_b/labels/raw/`; final labels `tier_b/labels/<package>.final.jsonl`.
* **Agreement.** Verdict agreement 95.2% (zod, kappa 0.90), 96.8% (query-core, 0.93), 96.3% (react-query, 0.94), 100% (css-color).
  13 disagreements were adjudicated from the source before evaluation (details in the commit's label files): three labels of zod
  A were attached to the wrong site (`timeSource`, `fixedBase64`, `WeakMap`, shifted by one) and B was right; `X.init` calls go to the
  `init` member of the `$constructor` interface (B, inferred); `inst._zod.parse` receives an unannotated callback parameter
  (untyped); `reject` is a local arrow function (exact); `hasOwn.call` is a builtin (external); `notifyManager.batchCalls` is an
  imported external object (external). **Ten labels by both labellers named targets that are not symbols** (a function-typed interface
  property, an object-literal member, a module-level variable): the variable became the file path and the others `unresolvable`
  (`callable_value` / `untyped_receiver`), recorded with tag `adjudicated`. Agreement between two instances of one model following one
  written protocol is weak evidence.
* **Order.** The resolver was finished before labelling. The dev split showed no miss; nothing was changed afterwards; the test
  split was run once. (Before labelling, an unlabelled whole-package run exposed that a `const X` merged with `interface X` made the
  import `rebound`; fixed generally.)

## 2. Results (dev + test, 234 sites, 108 withheld, 121 linked)

| | correct links | wrong | over-links | missed | precision [95% CI] | recall [95% CI] |
|---|---|---|---|---|---|---|
| Resolver | 121 | 0 | 0 | 5 | 100% [96.9, 100] | 96.0% [91.0, 98.3] |
| Name-only baseline (calls only) | 59 | 0 | 14 | 19 | 80.8% [70.3, 88.2] | 75.6% [65.1, 83.8] (own denominator) |

Per split: dev 33 correct / 0 missed; test **88 correct / 0 wrong / 0 over-links / 5 missed**. EXACT 90/90, INFERRED 31/31 correct (no
claim that one is more reliable than the other; the intervals are wide).

## 3. Error analysis (all 5 misses, all in one package of the test split; none linked wrongly)

| Site | Label | Resolver | Root cause |
|---|---|---|---|
| zod `$ZodString.init`, `$ZodCreditCard.init`, `$ZodCheck.init` ×2 | internal, `$constructor.init` (inferred) | UNRESOLVED | the constants are created by `$constructor(...)`, a call whose result type is an interface with an `init` member: the type of a CALL RESULT is not inferred without a return annotation |
| zod `z.ipv4` | internal, inferred | UNRESOLVED | `z` is a local object assembled by spreading namespaces (not followed) |

Divergences that are not misses: `super()` in a class that extends an external value (`mro_incomplete`, labelled external) and
several reasons that differ (`withheld correctly`).

## 4. Whole-package, unlabelled (no accuracy claim)

| Package | Files | Symbols | Sites | Calls: EXACT / INFERRED / EXTERNAL / UNRESOLVED | Imports | Bases |
|---|---|---|---|---|---|---|
| zod | 33 (3 partial) | 1,913 | 4,654 | 855 / 942 / 328 / 1,754 | 209 exact, 69 inferred (through partial files), 3 unresolved | 36 exact, 395 inferred, 6 ambiguous, 57 unresolved |
| query-core | 23 | 493 | 1,359 | 181 / 233 / 115 / 372 | 399 exact | 54 exact, 5 unresolved |
| react-query | 23 | 103 | 433 | 37 / 0 / 57 / 69 | 127 exact, 137 external | 6 external |
| css-color | 13 | 140 | 1,927 | 633 / 15 / 465 / 596 | 199 exact, 18 external | 1 exact |

Resolving the largest (zod, 4,654 sites) takes 0.16 s.

## 5. Limitations

1. 234 sites, 126 with an internal answer: wide intervals. Model-agent labels; a human review of the internal and `unresolvable`
   labels is needed before any external accuracy claim. Tier A is same-author.
2. Four library-style packages (one schema library, two query libraries, one colour library): application code with decorators,
   dependency injection, `tsconfig` path aliases and mixed JS/TS repositories are not represented. A TypeScript layer excludes
   JavaScript files (imports between the two report `module_not_found`).
3. Type aliases, getter types, generic bounds, call-result types without annotations, spread objects and object-literal members
   are not followed (doc 12).
4. Corpus approved by the project owner on 2026-12-04. No live TypeScript data exists to scan.
