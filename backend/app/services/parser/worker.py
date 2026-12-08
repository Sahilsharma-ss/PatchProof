"""
The extraction worker process (see isolation.py, which starts and supervises it).

    python -m app.services.parser.worker

Reads length-prefixed JSON requests on stdin and answers with length-prefixed pickles on a private copy of the original
stdout. Anything an extractor prints goes to stderr instead, so it cannot corrupt the protocol. The worker holds no
database connection and never sees credentials: the parent starts it with a minimal environment.

It has no timeout of its own. The parent enforces the time budget by killing the process, which is the only way to stop a
computation that does not return. When stdin reaches end-of-file (the parent finished or died) the worker exits.
"""
from __future__ import annotations

import json
import os
import pickle
import struct
import sys
from pathlib import Path

_HEADER = struct.Struct(">I")


def _read_exact(stream, n: int) -> bytes | None:
    data = stream.read(n)
    return data if data is not None and len(data) == n else None


def _send(out, payload: bytes) -> None:
    out.write(_HEADER.pack(len(payload)) + payload)
    out.flush()


def main() -> int:
    out = os.fdopen(os.dup(1), "wb", buffering=0)    # the protocol channel
    os.dup2(2, 1)                                    # stray prints from extractors now go to stderr
    stdin = sys.stdin.buffer

    from app.services.parser.parser_manager import ParserManager
    managers: dict[tuple[str, str], ParserManager] = {}

    while True:
        header = _read_exact(stdin, _HEADER.size)
        if header is None:
            return 0                                  # parent closed the pipe
        body = _read_exact(stdin, _HEADER.unpack(header)[0])
        if body is None:
            return 0
        request = json.loads(body)

        if request["op"] == "ping":
            reply = ("pong", None)
        else:
            base = Path(request["repo_root"])
            key = (request["repo_root"], json.dumps(request["options"], sort_keys=True))
            manager = managers.get(key)
            if manager is None:
                manager = managers[key] = ParserManager(repo_root=base, extractor_options=request["options"])
            info = manager._parse(Path(request["path"]), request["language"], base)
            reply = ("ok", info)
        _send(out, pickle.dumps(reply, protocol=5))


if __name__ == "__main__":
    sys.exit(main())
