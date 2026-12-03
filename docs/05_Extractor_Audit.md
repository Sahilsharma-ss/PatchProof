# Extractor audit (JavaScript, Python, TypeScript, Java)

Method: for each language, a realistic fixture (`backend/tests/fixtures/extractors/`) covering the
constructs real code uses, the extractor output read line by line against the source, then probes for
unusual constructs. Findings that were my misunderstanding of a documented design were dropped (for
example, callbacks of non-registrar calls belong to the enclosing function by design).
Not measured: precision/recall against an independent oracle (no universal-ctags installed), and
only two of the four real repositories contain parseable code.

## Problems found and fixed

| # | Language | Problem | Fix |
|---|---|---|---|
| JS-1 | JS | `Person.create = function () {}` and `lib.helper = () => {}` were not symbols; their calls were attributed to the module | symbol (METHOD, tag `static_assignment`) owning its calls |
| JS-2 | JS | `module.exports = function handler` lost its name (`default`), unlike `export default function handler` | keeps `handler`; `default -> handler` in `export_targets` |
| JS-3 | JS | `export default class X` was not tagged `default_export` | tagged via `export_targets` |
| TS-1 | TS | `await x.y<T>(...)` came out as an unnamed DYNAMIC call, not awaited (grammar parses the callee as `await x.y`) | callee unwrapped; name, receiver and `is_await` kept |
| TS-2 | TS, Java | `implements` was merged into `base_classes` (a class that only implements `I` looked like a subclass) | new `SymbolInfo.interfaces`; `base_classes` = extends only |
| TS-3 | TS, Java | `type_parameters` was empty (TS kept a raw string in `class_keywords`) | list such as `["T extends User", "K = string"]`, for classes, interfaces, aliases, functions, methods |
| TS-4 | TS | `this: T` pseudo-parameter was recorded as a real parameter | skipped |
| PY-1 | Python | one syntax error (Python 2 `print x`, newer syntax) lost the whole file, including valid functions | tolerant parse: offending lines replaced by a neutral statement, line numbers preserved (up to 25 repairs); result flagged |
| PY-2 | Python | `global X; X = 1` and `nonlocal c; c += 1` created new local variables | not recorded as locals |
| PY-3 | Python | `free_name_kinds` empty | CAPTURED / IMPORT / MODULE / BUILTIN / WILDCARD (+ candidates) / UNRESOLVED |
| PY-4 | Python | bare `raise` reported the placeholder `<re-raise>` | the caught exception types |
| PY-5 | Python | PEP 695 `def f[T]` / `class C[T]` type parameters dropped | `type_parameters` |
| PY-6 | Python | `f(*a, **k)` lost its arguments; `arguments` was always empty | `arguments` filled, `**` in `keyword_names` |
| PY-7 | Python | about 1,500 lines of commented-out old code in `python_extractor.py` | removed (2,553 -> about 1,100 lines) |
| JV-1 | Java | `import static` never set `is_static` | set |
| JV-2 | Java | method references (`String::trim`, `X::new`) not flagged `is_method_ref` | flagged (constructor refs also `is_constructor`) |
| JV-3 | Java | `package_name` never set | set |
| JV-4 | Java | fields of nested enums/records leaked into the outer class's `instance_attributes` | only the class's own methods contribute |
| JV-5 | Java | `throw e;` reported the variable name `e` as a raised exception | the caught types; non-type expressions dropped |
| X-1 | all | a file with a syntax error was stored as FAILED and lost recovered symbols (e.g. `InfoForm.jsx`) | new status `PARTIAL` (migration `0005`); scan reports "parsed partially"; unchanged partial files are not rewritten |
| X-2 | all | `free_names`, `free_name_kinds`, `accessed_attributes`, `interfaces` were extracted but never stored | stored in `symbols.extra` |
| X-3 | git | two simultaneous updates of one clone collided on git's `index.lock` (found by a flaky test) | per-repository file lock |

## Known and not fixed

- JS/TS: `Object.defineProperty(..., { get() {} })` getters; JSDoc types (`@param {string}`) are not turned into
  type hints; static initialization blocks; decorators on class fields and parameters (NestJS `@Param`);
  `import { type X }` per-specifier type-only flag; chained-call receivers are raw expression text.
- Python: `name = lambda ...` is a variable, not a function symbol; `__all__ += [...]` is not followed.
  Files are parsed with the server's own Python version, so syntax newer than it is only recovered by skipping lines.
- Columns are UTF-8 byte offsets (documented on `CallInfo.column`), not character offsets.
- A recovered (PARTIAL) file can contain wrong symbols if the grammar mis-recovers; the flag is the warning.

## Tests

`backend/tests/unit/extractors/` holds 106 tests (JS 28, Python 34, TS 21, Java 23) built on the fixtures;
`test_step1_pipeline.py` adds 5 integration tests for PARTIAL storage and the git race.
Each fix was checked by undoing it: 16 of 16 deliberate regressions were caught by a test.
Full suite: 187 passing, 15 consecutive runs.
