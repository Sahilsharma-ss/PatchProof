# JavaScript resolution: Tier B evaluation

Status: **provisional.** Small sample; the corpus was proposed by the assistant and approved by the project owner on 2026-12-04 (the
JavaScript counterpart of decision D10); the labels were written by model agents, not people. Method is the one of `docs/09`.

## 1. Method

* **Corpus.** `lib/` of four installed MIT npm packages, read as source, not executed, not committed: enhanced-resolve 5.27.1
  (CommonJS, 57 files), postcss 8.5.32 (CommonJS classes, 29), css-tree 3.2.1 (ES modules, 134), undici 7.30.3 (CommonJS classes,
  112). Provenance: `tier_b/manifests/corpus_javascript.json`. Whole-package counts: 11,249 calls, 1,825 imports, 78 base classes.
* **Sampling.** Blind (extractor facts only), seed 7, 239 sites: 180 calls, 50 imports, 9 base classes; split 30% dev / 70% test by id hash.
* **Labelling.** Two independent model agents per package (eight in all) from `LABELLING_PROTOCOL_JS.md`, with the source only, no
  resolver output. Raw files: `tier_b/labels/raw/`; final labels: `tier_b/labels/<package>.final.jsonl`.
* **Agreement.** Verdict agreement 98.2% (enhanced-resolve, kappa 0.97), 100% (postcss), 98.3% (css-tree, kappa 0.97), 100% (undici,
  full agreement 96.8%). Four disagreements were adjudicated from the source before any evaluation: `getResolverFactory` is a `const`
  holding a `memoize(...)` result (not a declaration): callable_value; `this.next` in an object literal passed to `Object.assign`:
  untyped_receiver; `webidl.util.markAsUncloneable` is assigned once from a conditional: callable_value; `webidl.is.Blob` is assigned
  the result of a factory call: callable_value. One qualified name that omitted an enclosing function was corrected to the source's
  (`loadDescriptionFile.iterFilename.onJson`); originals are kept. **Agreement between two instances of one model family following one
  written protocol is weak evidence of correctness.**
* **Order.** Resolver version 1 was built first. Before labelling I ran aggregate, unlabelled whole-package statistics and fixed one
  defect they exposed (value exports: `module.exports = { k: Symbol() }`, `exports.k = ...`, `export default <expression>` were read as
  "not found" for about 211 undici and all 7 postcss `./symbols` imports); version 2. After the dev split I added private members
  (`this.#m()`), a one-line generalisation. Nothing was changed after the test split was looked at; it was run once.

## 2. Results (dev + test, 239 sites, 131 withheld, 101 linked)

| | correct links | wrong | over-links | missed | precision [95% CI] | recall [95% CI] |
|---|---|---|---|---|---|---|
| Resolver | 101 | 0 | 0 | 7 | 100% [96.3, 100] | 93.5% [87.2, 96.8] |
| Name-only baseline (calls only) | 51 | 0 | 26 | 7 | 66.2% [55.1, 75.8] | not comparable (different denominator) |

Per split: dev 29 correct / 0 wrong / 4 missed; test **72 correct / 0 wrong / 0 over-links / 3 missed**. EXACT links 87/87 correct,
INFERRED 14/14 (intervals are wide: no claim that EXACT is more reliable than INFERRED, only no error seen).

## 3. Error analysis (all 7 misses; none was linked wrongly)

| Site | Label | Resolver | Root cause |
|---|---|---|---|
| undici `webidl.nullableConverter`, `webidl.converters.ByteString`, `webidl.errors.exception` (3, dev) | internal | UNRESOLVED | members added to a namespace object by assignment (`webidl.x = function ...`): not followed (known limit, doc 10) |
| postcss `map.generate` (dev) | internal, inferred | UNRESOLVED | `let map = new MapGenerator(...)`: a `let` binding is not typed |
| css-tree `getOffsetExcludeWS.call(this, ...)`, `eatQuestionMarkSequence.call(this, ...)` (2, test) | internal | UNRESOLVED | `fn.call(...)` is not followed (known limit) |
| undici `setResponseHeaders` (test) | internal, inferred | UNRESOLVED | destructured from a class's static members |

Every miss is a documented limit; no new defect class appeared on the test split. The most common cause of unresolved calls overall
is an untyped receiver (parameters, values returned by calls): the same limit as for Python.

## 4. Whole-package, unlabelled (no accuracy claim)

| Package | Files | Symbols | Sites | Calls: EXACT / INFERRED / EXTERNAL / AMBIGUOUS / UNRESOLVED | Imports |
|---|---|---|---|---|---|
| enhanced-resolve | 57 | 284 | 1,869 | 326 / 46 / 230 / 0 / 1,145 | 111 exact, 11 external |
| postcss | 29 | 296 | 1,084 | 122 / 219 / 116 / 12 / 499 | 81 exact, 26 external |
| css-tree | 134 | 513 | 2,760 | 577 / 104 / 166 / 0 / 1,315 | 588 exact, 4 external, 6 asset (unresolved) |
| undici | 112 | 1,564 | 7,439 | 1,700 / 235 / 1,494 / 0 / 2,943 | 858 exact, 139 external, 1 inferred |

Resolution of undici (7,439 sites) takes 0.2 s. Synthetic performance numbers: doc 10.

## 5. Limitations

1. 239 sites, 108 with an internal answer: intervals are wide; "0 wrong" is consistent with a true error rate of a few percent.
2. Model-agent labels, not human; same family and protocol; shared misreadings are undetected. A human review of the internal and the
   `unresolvable` labels is needed before any external accuracy claim.
3. Four server/CLI-style packages written in a modern, mostly untyped style; React/JSX applications, browser code, bundled or
   compiled output and large dynamic frameworks are not represented. Tier A fixtures remain same-author.
4. Corpus proposed by the assistant, approved by the project owner on 2026-12-04. Only JavaScript; TypeScript has no resolver. No live data scanned.
