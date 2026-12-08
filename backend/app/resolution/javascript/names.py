"""JavaScript knowledge that is data, not logic: Node core modules, the global names of the JavaScript runtimes, and
what a module specifier looks like. Everything is an explicit list so a reviewer can read what is claimed; a name is
EXTERNAL `builtin` only when it is on one of these lists AND nothing in the repository declares it."""
from __future__ import annotations

import re

SOURCE_EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs")           # the order Node and common bundlers try them in
ASSET_EXTENSIONS = frozenset({
    ".json", ".css", ".scss", ".sass", ".less", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".md",
    ".mdx", ".html", ".txt", ".yaml", ".yml", ".wasm", ".node", ".woff", ".woff2", ".ttf", ".eot", ".mp3", ".mp4",
    ".graphql", ".gql", ".csv",
})

NODE_CORE = frozenset({
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants", "crypto", "dgram",
    "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2", "https", "inspector", "module", "net",
    "os", "path", "perf_hooks", "process", "punycode", "querystring", "readline", "repl", "stream", "string_decoder",
    "sys", "timers", "tls", "trace_events", "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib",
})

# Names a program can use without declaring them: ECMAScript, Node and browser globals.
GLOBALS = frozenset("""
Object Function Array String Number Boolean Symbol BigInt Date RegExp Error EvalError RangeError ReferenceError
SyntaxError TypeError URIError AggregateError Promise Map Set WeakMap WeakSet WeakRef FinalizationRegistry Proxy Reflect
Intl JSON Math Atomics ArrayBuffer SharedArrayBuffer DataView Int8Array Uint8Array Uint8ClampedArray Int16Array
Uint16Array Int32Array Uint32Array Float32Array Float64Array BigInt64Array BigUint64Array globalThis NaN Infinity
undefined parseInt parseFloat isNaN isFinite decodeURI decodeURIComponent encodeURI encodeURIComponent escape unescape
eval console process Buffer setTimeout clearTimeout setInterval clearInterval setImmediate clearImmediate queueMicrotask
structuredClone require module exports __dirname __filename window document navigator location history screen
localStorage sessionStorage fetch alert confirm prompt XMLHttpRequest URL URLSearchParams FormData Headers Request
Response AbortController AbortSignal Event CustomEvent EventTarget WebSocket Worker atob btoa requestAnimationFrame
cancelAnimationFrame requestIdleCallback performance TextEncoder TextDecoder Blob File FileReader crypto indexedDB
getComputedStyle matchMedia Image Audio MutationObserver IntersectionObserver ResizeObserver self postMessage
addEventListener removeEventListener dispatchEvent open close print scrollTo scrollBy Notification
""".split())

_ALIAS_PREFIXES = ("@/", "~/", "#", "$", "/")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*$")


def is_relative(spec: str) -> bool:
    return spec in (".", "..") or spec.startswith("./") or spec.startswith("../")


def is_alias_like(spec: str) -> bool:
    """`@/x`, `~/x`, `#x`, `/x`: a bundler/TS path alias or an absolute path, which the layer cannot see."""
    return spec == "~" or spec.startswith(_ALIAS_PREFIXES)


def package_name(spec: str) -> str:
    """`lodash/fp` -> `lodash`, `@scope/pkg/sub` -> `@scope/pkg`."""
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") and len(parts) > 1 else parts[0]


def is_node_core(spec: str) -> bool:
    if spec.startswith("node:"):
        return True
    return spec.split("/")[0] in NODE_CORE


def ext_of(path: str) -> str:
    base = path.rsplit("/", 1)[-1]
    return base[base.rfind("."):].lower() if "." in base else ""


def is_identifier(text: str) -> bool:
    return bool(_IDENT.match(text))


def normalize_path(path: str) -> str | None:
    """posix normpath of a repository path; None when it climbs above the repository root."""
    out: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not out:
                return None
            out.pop()
        else:
            out.append(part)
    return "/".join(out)
