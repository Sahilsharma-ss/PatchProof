"""TypeScript module resolution: the compiler's own order (`.ts`, `.tsx`, `.d.ts`, then `dir/index.*`) and the rule that a
written `.js`/`.jsx`/`.mjs`/`.cjs` extension names the TypeScript file that compiles to it."""
from __future__ import annotations

from typing import Optional

from ..javascript.modules import ModuleIndex, ModuleLookup
from ..javascript.names import ASSET_EXTENSIONS, ext_of, normalize_path
from ..layer import FileFacts

EXTENSIONLESS = (".ts", ".tsx", ".d.ts")
FROM_JS_EXTENSION = {".js": (".ts", ".tsx", ".d.ts"), ".jsx": (".tsx", ".d.ts"), ".mjs": (".mts", ".d.mts"), ".cjs": (".cts", ".d.cts")}
TS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts")


JS_EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs")


class TsModuleIndex(ModuleIndex):
    # JavaScript files are context here (`allowJs`): a written `./a.js` whose `a.ts` does not exist names `a.js` itself, and an extension-less
    # specifier falls back to the JavaScript extensions after the TypeScript ones.
    context_extensions = JS_EXTENSIONS
    context_from_written: dict = {}

    def _relative(self, spec: str, importer: FileFacts) -> ModuleLookup:
        directory = importer.path.rsplit("/", 1)[0] if "/" in importer.path else ""
        base = normalize_path((directory + "/" if directory else "") + spec)
        if base is None:
            return ModuleLookup("MISSING", reason="module_not_found", via="outside_repository")
        ext = ext_of(base)
        if ext in ASSET_EXTENSIONS:
            return ModuleLookup("MISSING", reason="asset_module", via="asset_extension")
        if base.endswith(".d.ts") or ext in TS_EXTENSIONS:
            exact = self._paths.get(base)
            if exact is not None:
                return ModuleLookup("FILE", exact, (exact,), via="exact_path")
        if ext in FROM_JS_EXTENSION:
            stem = base[: -len(ext)]
            for e in FROM_JS_EXTENSION[ext]:
                if stem + e in self._paths:
                    return ModuleLookup("FILE", self._paths[stem + e], (self._paths[stem + e],), via="js_extension_names_ts_file")
            js = self._paths.get(base)
            if js is not None and js.language != "typescript":
                return ModuleLookup("FILE", js, (js,), via="exact_path_of_other_language")
            return ModuleLookup("MISSING", reason="module_not_found", via="not_found")
        for e in EXTENSIONLESS:                                      # the compiler tries these in this fixed order
            if base + e in self._paths:
                return ModuleLookup("FILE", self._paths[base + e], (self._paths[base + e],), via="extension")
        for e in EXTENSIONLESS:
            p = f"{base}/index{e}" if base else f"index{e}"
            if p in self._paths:
                return ModuleLookup("FILE", self._paths[p], (self._paths[p],), via="directory_index")
        for e in self.context_extensions:
            if base + e in self._paths:
                return ModuleLookup("FILE", self._paths[base + e], (self._paths[base + e],), via="extension_of_other_language")
        for e in self.context_extensions:
            p = f"{base}/index{e}" if base else f"index{e}"
            if p in self._paths:
                return ModuleLookup("FILE", self._paths[p], (self._paths[p],), via="directory_index_of_other_language")
        return ModuleLookup("MISSING", reason="module_not_found", via="not_found")
