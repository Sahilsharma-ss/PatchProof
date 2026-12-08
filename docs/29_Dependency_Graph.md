# 29. Dependency graph and folder structure views

Two views on the project's **Dependency Graph** page (`/projects/:id/dependencies`), switched at the top of the page:

1. **Dependency graph** (default): resolved dependencies at three levels, folders, files and functions.
2. **Folder structure**: the repository as a tree that opens folder by folder, with the connections of one selected file.

Neither view needs a schema change. Both read the stored resolver results of the repository's current MAIN snapshot.

## 1. Dependency graph

### 1.1 Endpoint

`GET /api/repositories/{github_repo_id}/graph`

| parameter | values | default |
|---|---|---|
| `level` | `folder`, `file`, `symbol` | `file` |
| `focus` | folder path (folder level), file path (file level), symbol id (symbol level, required) | none |
| `depth` | 1 to 3 (file and symbol levels, with a focus) | 1 |
| `direction` | `both`, `out` (what the focus depends on), `in` (what depends on it) | `both` |
| `kinds` | comma list of `import`, `call`, `inherit`, `reference` (symbol level: `call`, `inherit`) | all |
| `max_nodes` | 1 to 300 | 150 |

It is authorized like every other retrieval route (`get_retrieval`: login, repository access, one REPEATABLE READ transaction).
Code: `app/retrieval/queries/graph.py`, `app/retrieval/graph_schemas.py`, limits in `app/retrieval/limits.py`.

### 1.2 What an edge is

`A -> B` means **A depends on B**. An edge exists only where the resolver stored an EXACT or INFERRED link and **both ends
are files of the snapshot**:

| kind | source |
|---|---|
| `import` | `imports.target_file_id` |
| `call` | `function_calls.target_symbol_id`, via the target symbol's file |
| `inherit` | `relationships` of type INHERITS / OVERRIDES |
| `reference` | `entity_references` (HTML, CSS, SQL, cross-language) and STYLES / STYLES_JSX relationships, drawn from the styled file to the stylesheet |

Unresolved, ambiguous and external references are **never edges**: they are counts on the node where they start
(`unresolved_refs`, `external_refs`). Every edge carries per-kind and per-status counts, and its `confidence` is the
weakest status behind it (INFERRED if any reference is INFERRED).

* **Folder level**: the direct children of one folder. File links are rolled up to the children that contain their
  ends; links that leave the folder are counted on the child (`outside_in`, `outside_out`).
* **File level**: every source file (assets without links are left out), or a breadth-first neighbourhood of one file.
* **Symbol level**: functions, methods and classes around one symbol. Calls made outside any function start at a
  `module:<path>` node. Markup symbols (JSX, HTML, CSS, SQL elements) are never nodes.

When more nodes match than `max_nodes`, the nearest are kept and the response says `truncated: true` with
`total_nodes`. Nothing is cut silently.

### 1.3 Tests

* `tests/integration/retrieval/test_graph.py` (24 tests, real scan pipeline): edges per kind, counts and confidence,
  external and unresolved counts, agreement of import edges with `/file/dependencies`, focus, depth and direction,
  truncation, folder roll-up, symbol callers and callees, module nodes, inheritance, PR-layer isolation, invalid input,
  authorization over HTTP.
* `test_r6_hardening.py`: the route table now has 31 routes; the authorization matrix runs over all of them.
* Frontend: `graphModel.test.js` (layout, edge styles, neighbours) and `DependencyGraph.test.jsx` (page behaviour; the
  React Flow canvas is replaced by a list in jsdom).

### 1.4 Known limitations

* **No frontend-to-backend edge over HTTP.** A frontend that calls its backend with `fetch` or axios is not linked to
  the backend route that answers. On CityMatch the top level shows `backend` and `frontend` with no arrow between
  them. The page says so when a view has no links.
* **The graph is only as complete as resolution.** On the stored repositories about half of all calls are UNRESOLVED,
  mostly `untyped_receiver` calls into libraries (Express, Flask-SQLAlchemy, arrays, React state setters). They appear
  as counts, not edges.
* **Whole-snapshot aggregation per request.** Each request aggregates the snapshot's edges in SQL (one GROUP BY per
  kind) and traverses in Python. This is fine for the stored repositories (tens of files), but has not been measured on
  large repositories. Aggregated rows per kind are capped at 50,000, beyond which the result is marked truncated.
* **MAIN only.** The endpoint serves the MAIN snapshot. A PR-layer graph (the PR impact view) is not exposed yet,
  although the layer-membership rule it would use (`in_layer`) already supports PR layers.
* **Layout is automatic and not saved.** Nodes cannot be dragged, and positions are recomputed (dagre, left to right)
  on every change.
* **Canvas rendering is checked by hand only.** jsdom cannot render React Flow, so automated tests cover the layout
  logic and page behaviour, while the drawn canvas was checked in a browser against live CityMatch data.
* **Data caveat.** The development database holds a second, local test copy of CityMatch (`github_repo_id = -1`).
  The graph reads by repository id, so it is not mixed in, but statistics grouped by repository name double-count it.

## 2. Folder structure view

The view opens as **one node, the repository**. Clicking it shows its top-level folders and files, and clicking a
folder opens or closes it (closing also closes everything below). Each folder is loaded when it is opened
(`GET /tree?path=…&limit=200`). No new endpoint: the view reuses `/tree`, `/file`, `/file/dependencies` and `/graph`.

Two kinds of lines, styled so they cannot be confused:

| line | meaning |
|---|---|
| grey, no arrowhead | "this folder contains that" (the tree) |
| blue arrow | the selected file depends on it |
| amber arrow | it uses the selected file |
| dashed | at least one of the links behind the arrow is inferred |

Only the **selected file** has arrows (`/graph?level=file&focus=<file>&depth=1`). When the file at the other end is inside
a closed folder, the arrow goes to the nearest open folder that contains it, labelled "N files".

The details panel of a file holds a **summary built from the index**, not written by AI: language and size, what
it declares and exports, how many repository files and libraries it uses (library references reduced to their
package, e.g. `react.useState` -> `react`), and how many files use it. Below that are the lists behind those numbers.
From the panel you can reveal a connected file in the tree (its folders open), open the file in the dependency graph,
or open a function's call graph.

Code: `pages/knowledge/FolderStructure.jsx`, `components/graph/StructureCanvas.jsx`, `components/graph/structureModel.js`
(tree entries, roll-up of hidden files, layout, summary). Tests: `structureModel.test.js` and the folder-structure
cases in `DependencyGraph.test.jsx`.

### 2.1 Known limitations

* **Arrows to folders higher up loop backwards.** The tree is laid out left to right, so an arrow from a file to an
  ancestor-level folder (for example `pages/MapPage.jsx -> components`) runs back across the tree. It is readable but
  not routed around nodes, which would need a custom edge type.
* **Each folder costs one request.** Against Supabase this took about 1 to 3 seconds per folder. Nothing is loaded
  ahead of time.
* **200 entries per folder.** A larger folder shows a "More files not shown" node. There is no paging inside the tree.
* **The open folders are not in the URL.** Reloading the page starts again from the single repository node (the
  selected view, `?view=structure`, is kept).
* **Connections are one step deep.** Only the selected file's direct dependencies and dependents are drawn. Use the
  dependency graph for depth 2 and 3.
* **The summary is only as rich as the index.** Exported names come from the extractor, so Python files usually list
  none. Library names come from resolved EXTERNAL references, so an unresolved library call is not counted.
* **Asset files are listed.** Images and fonts appear in the tree (faded), because the view shows the repository as it is.
