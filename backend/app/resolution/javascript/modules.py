"""Module index of one layer: which file a relative specifier names (Node's file-then-directory algorithm), and
whether a bare specifier can name a file of this repository at all. Pure functions of the layer's file PATHS."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..layer import FileFacts, LayerView
from .names import ASSET_EXTENSIONS, SOURCE_EXTENSIONS, ext_of, is_alias_like, is_node_core, is_relative, normalize_path, package_name


@dataclass(frozen=True)
class ModuleLookup:
    kind: str                                   # FILE | AMBIGUOUS | EXTERNAL | MISSING
    file: Optional[FileFacts] = None
    files: tuple[FileFacts, ...] = ()
    origin: Optional[str] = None                # EXTERNAL: stdlib | third_party
    module: Optional[str] = None                # EXTERNAL: the package / core module name
    reason: Optional[str] = None                # MISSING
    via: Optional[str] = None                   # how it was found (evidence)


class ModuleIndex:
    def __init__(self, view: LayerView):
        self.view = view
        self._paths = {f.path: f for f in view.files.values()}
        self._top_dirs = {p.split("/")[0] for p in self._paths if "/" in p}

    def find(self, spec: str, importer: FileFacts) -> ModuleLookup:
        if is_relative(spec):
            return self._relative(spec, importer)
        if is_node_core(spec):
            return ModuleLookup("EXTERNAL", origin="stdlib", module=spec[5:] if spec.startswith("node:") else spec,
                                via="node_core")
        if is_alias_like(spec):
            return ModuleLookup("MISSING", reason="alias_unsupported", via="alias_like_specifier")
        if ext_of(spec) in ASSET_EXTENSIONS and "/" in spec:
            return ModuleLookup("MISSING", reason="asset_module", via="asset_extension")
        top = spec.split("/")[0]
        if top in self._top_dirs and not spec.startswith("@"):
            # `src/util` or `components/Button` may be a baseUrl import of this repository: do not call it external.
            return ModuleLookup("MISSING", reason="module_not_found", via="bare_specifier_names_a_repository_directory")
        return ModuleLookup("EXTERNAL", origin="third_party", module=package_name(spec), via="package")

    # ------------------------------------------------------------------ relative specifiers

    def _relative(self, spec: str, importer: FileFacts) -> ModuleLookup:
        directory = importer.path.rsplit("/", 1)[0] if "/" in importer.path else ""
        base = normalize_path((directory + "/" if directory else "") + spec)
        if base is None:
            return ModuleLookup("MISSING", reason="module_not_found", via="outside_repository")
        ext = ext_of(base)
        if ext in ASSET_EXTENSIONS:
            exact = self._paths.get(base)
            return (ModuleLookup("FILE", exact, (exact,), via="exact_path") if exact
                    else ModuleLookup("MISSING", reason="asset_module", via="asset_extension"))
        exact = self._paths.get(base) if ext in SOURCE_EXTENSIONS else None
        if exact is not None:
            return ModuleLookup("FILE", exact, (exact,), via="exact_path")
        # file candidates: base + each extension (a path may itself end in a dot-part, e.g. "./app.config")
        files = [self._paths[base + e] for e in SOURCE_EXTENSIONS if base + e in self._paths]
        if len(files) == 1:
            return ModuleLookup("FILE", files[0], (files[0],), via="extension")
        if len(files) > 1:
            return ModuleLookup("AMBIGUOUS", files=tuple(files), via="several_extensions")
        index = [self._paths[f"{base}/index{e}"] for e in SOURCE_EXTENSIONS if f"{base}/index{e}" in self._paths] if base else \
            [self._paths[f"index{e}"] for e in SOURCE_EXTENSIONS if f"index{e}" in self._paths]
        if len(index) == 1:
            return ModuleLookup("FILE", index[0], (index[0],), via="directory_index")
        if len(index) > 1:
            return ModuleLookup("AMBIGUOUS", files=tuple(index), via="several_index_files")
        return ModuleLookup("MISSING", reason="module_not_found", via="not_found")
