# Java resolution: Tier B evaluation

Status: **provisional.** Small sample; the corpus was proposed by the assistant and was approved by the project owner on 2026-12-04 (the Java
counterpart of D10, caveats retained); labels are from model agents, not people. Method as in `docs/09`, `docs/11` and `docs/13`.

## 1. Method

* **Corpus.** Main sources (`src/main/java`) of four Apache-2.0 projects, read as source, never executed, not committed: gson
  (`gson` module, 86 files), Apache commons-csv (12), Apache commons-io (278), Spring PetClinic (30). Provenance and commits:
  `tier_b/manifests/corpus_java.json`. Whole-project counts: section 4. Preparation: `module-info.java` removed; commons-io's
  `org/apache/commons/io/build` directory renamed `build_src` (the scanner ignores directories named `build`, as it does for any
  repository; package declarations unchanged).
* **Sampling.** Blind (extractor facts only), seed 7, 243 sites: 175 calls, 46 imports, 22 base types; 30% dev / 70% test by id hash.
* **Labelling.** Two independent model agents per package from `LABELLING_PROTOCOL_JAVA.md`, source only, no resolver output
  (raw files `tier_b/labels/raw/`, final labels `tier_b/labels/<package>.final.jsonl`).
* **Agreement.** Verdict agreement 100% on all four packages (kappa 1.0); full agreement 100% except one site (commons-csv, 98.3%).
  That site (`CSVFormat.java:1422`) is a builder chain whose id is the first 200 characters of the callee expression, identical for
  two calls of the chain; it is **excluded** (242 sites scored). Perfect agreement between two instances of one model following one
  protocol is weak evidence: it shows the protocol is unambiguous, not that the labels are right.
* **Protocol error found by the dev split (corrected for all sites).** The protocol told labellers to name the constructor
  declaration for `new X(...)`; the framework (and the JavaScript/TypeScript protocols) link a constructor call to the **class**, with the
  chosen constructor in the evidence. 11 final labels were rewritten mechanically from `C.C@line` to `C` (tag `ctor_normalised`); `this(...)`
  keeps its constructor target. The change was applied to dev and test alike.
* **Order.** The resolver was finished before labelling. Fixed after the dev split (no test-split result was looked at before): a crash when a type
  variable was a constructor type or supertype (its name was used as a reason code), and locals of `static {}` / instance initializer
  blocks not being recorded (found through `interfaces.add` in commons-io). Both are covered by unit tests. After that the test split
  was run once; its misses were **not** acted on (section 3).

## 2. Results (dev + test, 242 sites, 148 withheld, 84 linked)

| split | sites | linked correct | wrong | over-link | missed (withheld, answer existed) |
|---|---|---|---|---|---|
| dev | 76 | 33 | 0 | 0 | 3 |
| test | 166 | 51 | 0 | 0 | 7 |
| both | 242 | 84 | **0** | **0** | 10 (recall 84/94 = 89.4%) |

Test split per project (precision / recall, 95% Wilson intervals in the tool output): gson 100% [77, 100] / 76.5% (13 of 17); commons-csv
100% [80, 100] / 93.8% (15 of 16); commons-io 100% [82, 100] / 90.0% (18 of 20); spring-petclinic 100% [57, 100] / 100% (5 of 5; 37
of 42 sites are external or unresolvable by design). All 84 links are EXACT or INFERRED as labelled; every internal label the resolver
linked was linked to the labelled target. The name-only baseline (a name found in the project is a link) on the test split: gson
precision 60% / recall 20%, commons-csv 67% / 57%, commons-io 44% / 24%, spring-petclinic 100% / 100% (it over-links 11 times
across the three libraries; the resolver 0 times).

## 3. Error analysis (all 10 misses; none linked wrongly)

| Count | Site kind | Cause |
|---|---|---|
| 5 | calls inside anonymous class or enum-constant bodies (`toIntExact`, `in.getPreviousPath`, `in.nextName`, `nextNode`, `value.toString`, `zoneIdAdapter.write`) | the body's own members are not stored, so any name could be shadowed; the resolver withholds (`unsupported_construct`) |
| 3 | overloaded call whose argument type is a JDK return value (`Arrays.asList(...)`, a method reference) | no JDK return types: AMBIGUOUS `overloaded` with the finite candidates; the labellers chose by overload phase |
| 1 | `IOUtils.copy(reader, writer)` | AMBIGUOUS `overloaded`; the labeller chose the `(Reader, Writer)` overload as more specific than an `Appendable` one for argument types the resolver knows only partly |
| 1 | builder chain through a generic self-type `B extends AbstractStreamBuilder<T, B>` | generic substitution not done: `untyped_receiver` |

The first row is the largest gap: in whole-package gson, 522 of 3,424 calls (15%) are withheld as `unsupported_construct` (section 4). It
is a recall gap, not a risk of wrong links, and the next improvement (backlog) is to store the members declared in anonymous
bodies.

## 4. Whole-package, unlabelled (no accuracy claim)

| Project | Files | Calls | EXACT | INFERRED | AMBIGUOUS | EXTERNAL | UNRESOLVED | Imports | Time |
|---|---|---|---|---|---|---|---|---|---|
| gson | 86 | 3,424 | 1,533 | 1 | 15 | 1,230 | 645 (522 `unsupported_construct`, 71 `untyped_receiver`, 30 `external_base`) | 715 (2 `member_not_found`) | 0.16 s |
| commons-csv | 12 | 949 | 513 | 6 | 24 | 342 | 64 (48 `untyped_receiver`) | 108 | 0.06 s |
| commons-io | 278 | 7,280 | 3,182 | 97 | 185 | 3,265 | 551 (429 `untyped_receiver`, 103 `unsupported_construct`) | 1,867 | 0.53 s |
| spring-petclinic | 30 | 274 | 90 | 1 | 0 | 148 | 35 (30 `untyped_receiver`) | 192 | 0.01 s |

Base types: 446 (EXACT 264, EXTERNAL 181, UNRESOLVED 1); OVERRIDES edges: 524 (gson 121, commons-io 403).

## 5. Limitations

1. 242 sites, 94 with an internal answer: wide intervals. Model-agent labels from one model family and one protocol; human review of the
   internal and `unresolvable` labels is needed before any external accuracy claim. Tier A is same-author.
2. Three libraries and one Spring application: heavy frameworks (Lombok-generated members, annotation processing, dependency
   injection), Android, Kotlin/Java mixtures and multi-module builds are not represented. Calls on JDK or library types are reported EXTERNAL
   without checking that the member exists.
3. Imports in the sample are mostly external (JDK and library), so import accuracy is largely trivial; the Tier A corpus covers
   same-package, on-demand, static and shadowing cases.
4. The sheet id of a call is its callee text cut at 200 characters, which is not unique for long builder chains (one site excluded).
5. Corpus approved by the project owner on 2026-12-04 (D10, Java). No live Java data exists to scan.
