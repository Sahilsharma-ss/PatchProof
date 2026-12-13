"""
Asset "extractor": records that a web asset (image, font, audio/video, icon, PDF, web manifest) EXISTS at a path, so that
HTML and CSS references to local resources can be checked against the repository instead of guessed. It reads no content and
extracts no entities: the file row is the fact. Its content hash is derived from the size only (existence is what resolution
needs; hashing every image on every scan would make scans proportional to the size of the repository's binaries).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from app.services.parser.extractors.base_extractor import BaseExtractor
from app.services.parser.models.parser_models import FileInfo

# work of extraction the assests extractions like other than indexed files
ASSET_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".ico", ".bmp", ".apng", ".cur",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp4", ".webm", ".ogv", ".mp3", ".ogg", ".oga", ".wav", ".m4a", ".flac",
    ".pdf", ".webmanifest",
)


class AssetExtractor(BaseExtractor):
    language = "asset"
    extensions = ASSET_EXTENSIONS

    def extract(self, file_path: str | Path) -> FileInfo:
        path = Path(file_path)
        try:
            size = path.stat().st_size
        except OSError as exc:
            return self._failure(path, f"{type(exc).__name__}: {exc}")
        return self._info(path, size)

    def extract_source(self, source: str, file_path: str | Path = "<string>", encoding: str = "utf-8") -> FileInfo:
        return self._info(Path(file_path), len(source.encode("utf-8", errors="replace")))

    def _info(self, path: Path, size: int) -> FileInfo:
        return FileInfo(file_path=str(path), language=self.language, relative_path=self._relative_path(path),
                        start_line=1, end_line=1, encoding="binary",
                        content_hash=hashlib.sha256(f"asset:{size}".encode()).hexdigest(),
                        attributes={"size_bytes": size})
