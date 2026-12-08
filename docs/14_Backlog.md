# Reference resolution: backlog

Ordered by priority. Each item says why it matters, what is known, and what would close it.

## P1. Mixed JavaScript / TypeScript resolution: DONE (docs/17 section 7)

Kept below for the record; the design was implemented as written, with every cross-language link INFERRED.

**Problem.** The JavaScript and TypeScript resolvers each see only the files of their own language (`LanguageResolver.languages`,
`load_layer(languages)`). In a repository that has both (a React app with `.jsx` and `.tsx`, a TypeScript project with `.js`
config or legacy modules, a JS project migrating to TS) every import that crosses the boundary reports `module_not_found`, and
every call through it is `import_unresolved`. These edges are the ones a reviewer most needs when a migration is in progress.
Measured effect: not yet measured on real mixed repositories (none is stored); the Tier B corpora were single-language.

**What is already true.** Module resolution, exports, scopes, calls and classes are one implementation (the TypeScript resolver
subclasses the JavaScript one), so the missing piece is visibility, not semantics.

**Proposed approach.**
1. *Context files.* Add `LanguageResolver.context_languages` (default `()`); the loader reads those files into the view as
   read-only context: they can be import targets and export sources but are not resolved (their rows belong to their own
   resolver). JavaScript context for TypeScript and TypeScript context for JavaScript, each resolved by the resolver that owns
   the file.
2. *Module index.* One path index over both sets with the TypeScript rule for `.js` specifiers (a written `./a.js` is `a.ts`
   when `a.ts` exists, else `a.js`), and JavaScript's extension order otherwise. Allow JS importing `.ts`/`.tsx` only where the
   bundler would (document it as an assumption, INFERRED).
3. *Cross-language exports.* The export table of a context file is built from its stored facts exactly as for an own file; a
   declared type from a `.ts` file typing a receiver in a `.js` file is allowed (JSDoc is still ignored).
4. *Planner.* Dependencies on context files must enter the dependency edges (evidence `consulted` already names them), and a
   change to a context file must dirty the importing language's files; the differential test must be extended with edits that
   cross the boundary.
5. *Evidence and retrieval.* Nothing changes in the stored schema; file dependencies already link by file id.

**Acceptance.** Tier A fixtures with mixed directories (labels on both sides), a differential test with cross-language edits and
at least one Tier B repository that is genuinely mixed; the same gates as for the single-language resolvers (0 wrong links on the
gate, mutations caught).

## P2. Human review of the benchmark labels

Every Tier B label (Python, JavaScript, TypeScript, Java) comes from model agents following a written protocol. Before any
accuracy figure leaves the project, people should review the internal and `unresolvable` labels (about 100 per language) and the
adjudicated ones, and re-score.

## P3. Known precision-neutral recall gaps (ordered by frequency in the Tier B error analyses)

* receivers whose type comes from a call result without a return annotation (`$constructor(...)`, factories);
* block-scoped names declared in an inner block and outside it (the extractor gives no block ranges);
* `let` bindings that are assigned once; `f.call(...)` / `.apply`; namespace objects extended by assignment;
* TypeScript type aliases, getter return types, generic bounds; object-literal methods;
* `tsconfig` / `package.json` path maps and bundler aliases.

## P3b. Java gaps (from doc 16)

* members declared in anonymous class and enum-constant bodies are not stored, so any simple name or `this.x` call in such a body is withheld
  (15% of gson's calls): store the body's member names, then resolve names they cannot shadow;
* JDK return types and generic substitution (`Arrays.asList(...)` as an argument, `List<Foo>.get(0)`, self-typed builders);
* package-level re-resolution is coarse (an edit re-resolves its whole package and its on-demand importers; adding or deleting a file re-resolves
  everything): track the type names a file declares before and after an edit;
* Lombok and other annotation-processor members; multi-module source roots.

## P4. Live data

JavaScript repositories are resolved in Supabase; no TypeScript or Java repository is stored. A scan of one writes to the
database and needs explicit approval per repository.

## P2. Web and SQL follow-ups (from docs/18)

- SQL scripts in sibling dialect directories (db/h2, db/mysql, db/postgres) resolve AMBIGUOUS; decide whether a same-directory preference is safe.
- Template inheritance (Jinja `{% extends %}`) and template-engine URLs (`url_for`) are not modelled.
- Invalidation granularity: one shared stylesheet or migration dirties most of the web/SQL/cross layers; scan time is dominated by persistence.
- Tier B has no human labels, no JSX/CSS-module or Flyway/Alembic project; add them before quoting accuracy externally.
- Reference kinds whose "target" is the declaration itself (HTML_ID_DECL, implicit label association) need a labelling protocol that matches the engine's definition.
