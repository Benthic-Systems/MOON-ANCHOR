"""Local, read-only Character Studio preview of explicitly selected files.

The server serves immutable snapshots by opaque IDs. It never resolves a
request or an atlas page name against the filesystem.
"""
from __future__ import annotations

from dataclasses import dataclass
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import stat
import struct
import threading
from typing import Iterable
from urllib.parse import urlsplit

STUDIO = Path(__file__).resolve().parent / "studio_assets"
TWICE_MANIFEST_SHA256 = "720820ad91552ba36efb24cc295c883954e408203df1e1e1bcbc61c1fb5044b3"
TWICE_SOURCE = "vendor/twice-0.1.1"
STUDIO_FILE_SHA256 = {
    "backends/contract.js": "49a890ace097051b2243999cac50003ad0e7d907e4fa98da18c13348644998ec",
    "backends/property-keys.js": "0695e1cbd488c284d31b08c072eaa57ebf4115345844df2e3d06c6eddce5efba",
    "backends/track-compositor.js": "d2217298760b013aa7d1e3044283a2e62cf0c938483129ce4a2c2eff416729d7",
    "backends/twice-backend.js": "7baea71057a94efa9a757c0f41ad27565e58bba09764bc96853280afeea14b54",
    "library/native-manifest.js": "231aa62f8b0e821e0fce7754fae1b484ff7769db04865e7ac6351863625ea696",
    "vendor/twice-0.1.1/LICENSE": "2beddbc4dd313aedef7d54d32498a3517b68f2d8c6cba3f84b33be78a9aa1d6f",
    "vendor/twice-0.1.1/NOTICE.md": "8cfb53d8eb9acbce91491c421aa47fd49b28048d4d5b82ddcc96160e3119e23a",
    "workbench-preview/index.html": "7022fad44202ce1f189712b6524dd518f62ff114958025aa845dfe4c0b2fcabd",
    "workbench-preview/preview.css": "3c23859991cdd351704aebea92bca001f315d37d22522d1e5f1d441edaf5183e",
    "workbench-preview/health.js": "c1e5b82c00ed5c987d21c65b55eb9e4cf3b39a6308669724ae6fe7cdf49f3840",
    "workbench-preview/preview.js": "181158acf9cf6534f6c8b9ff3549baa2e202f47ae1b1e0c2363c76ad182cc974",
}
MAX_TOTAL = 64 * 1024 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_BUNDLED_FILE = 256 * 1024
MAX_BUNDLED_TOTAL = 2 * 1024 * 1024
MAX_PAGES = 16
MAX_SIDE = 4096
MAX_PIXELS = 16_777_216
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
STATIC = {
    "app/index.html": "workbench-preview/index.html",
    "app/preview.js": "workbench-preview/preview.js",
    "app/health.js": "workbench-preview/health.js",
    "app/preview.css": "workbench-preview/preview.css",
    **{f"backends/{name}": f"backends/{name}" for name in
       ("twice-backend.js", "contract.js", "property-keys.js", "track-compositor.js")},
    "library/native-manifest.js": "library/native-manifest.js",
}


class PreviewError(ValueError):
    """A user-facing preview error."""


@dataclass(frozen=True)
class SelectedFile:
    name: str
    content_type: str
    data: bytes
    dimensions: tuple[int, int] | None = None


def image_dimensions(data: bytes, suffix: str) -> tuple[int, int]:
    """Read supported image headers without invoking an image decoder."""
    try:
        if suffix == ".png" and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            return struct.unpack(">II", data[16:24])
        if suffix in (".jpg", ".jpeg") and data[:2] == b"\xff\xd8":
            pos = 2
            while pos < len(data):
                if data[pos] != 0xff:
                    break
                while data[pos] == 0xff:
                    pos += 1
                marker = data[pos]
                pos += 1
                if marker in (0xd9, 0xda):
                    break
                length = int.from_bytes(data[pos:pos + 2], "big")
                if length < 2 or pos + length > len(data):
                    break
                if marker in (0xc0, 0xc1, 0xc2):
                    height, width = struct.unpack(">HH", data[pos + 3:pos + 7])
                    return width, height
                pos += length
        if suffix == ".webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8X" and len(data) >= 30:
                return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
            if kind == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
                w, h = struct.unpack("<HH", data[26:30])
                return w & 0x3fff, h & 0x3fff
            if kind == b"VP8L" and len(data) >= 25 and data[20] == 0x2f:
                bits = int.from_bytes(data[21:25], "little")
                return 1 + (bits & 0x3fff), 1 + ((bits >> 14) & 0x3fff)
    except (IndexError, struct.error):
        pass
    raise PreviewError("An image has an unsupported or incomplete header.")


def read_selection(paths: Iterable[str | os.PathLike[str]]) -> tuple[SelectedFile, ...]:
    """Read only the files selected by the user, with bounded sizes."""
    paths = tuple(Path(p) for p in paths)
    if not 3 <= len(paths) <= MAX_PAGES + 2:
        raise PreviewError("Select one JSON, one atlas and between 1 and 16 images.")
    names: set[str] = set()
    result = []
    total = 0
    pixels = 0
    kinds: list[str] = []
    for path in paths:
        name = path.name
        suffix = path.suffix.lower()
        mime = {".json": "application/json", ".atlas": "text/plain; charset=utf-8", **IMAGE_TYPES}.get(suffix)
        if not mime or not name or name.casefold() in names:
            raise PreviewError("Select distinct JSON, atlas and image filenames.")
        names.add(name.casefold())
        kinds.append(suffix)
        try:
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400:
                raise PreviewError("Selected inputs must be regular files without reparse points.")
            if before.st_size > MAX_FILE:
                raise PreviewError("A selected file exceeds the 16 MiB limit.")
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if not os.path.samestat(before, opened):
                    raise PreviewError("A selected file changed before it could be read.")
                data = stream.read(MAX_FILE + 1)
            after = path.lstat()
            if (not os.path.samestat(before, after) or before.st_size != len(data)
                    or before.st_mtime_ns != after.st_mtime_ns):
                raise PreviewError("A selected file changed while it was read.")
        except OSError as exc:
            raise PreviewError("A selected file could not be read.") from exc
        total += len(data)
        if len(data) > MAX_FILE or total > MAX_TOTAL:
            raise PreviewError("Selected files exceed the preview size limit.")
        dimensions = None
        if suffix in IMAGE_TYPES:
            valid = ((suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"))
                     or (suffix in (".jpg", ".jpeg") and data.startswith(b"\xff\xd8\xff"))
                     or (suffix == ".webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP"))
            if not valid:
                raise PreviewError("An image does not match its filename type.")
            dimensions = image_dimensions(data, suffix)
            width, height = dimensions
            pixels += width * height
            if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE) or pixels > MAX_PIXELS:
                raise PreviewError("Selected images exceed the preview pixel limit.")
        else:
            try:
                text = data.decode("utf-8-sig")
                if suffix == ".json" and not isinstance(json.loads(text), dict):
                    raise ValueError("expected object")
            except (UnicodeError, ValueError) as exc:
                raise PreviewError("JSON and atlas inputs must be valid UTF-8, and JSON must be an object.") from exc
        result.append(SelectedFile(name, mime, data, dimensions))
    if kinds.count(".json") != 1 or kinds.count(".atlas") != 1:
        raise PreviewError("Select exactly one JSON and one atlas.")
    return tuple(result)


def studio_preview_available(root: Path | None = None) -> bool:
    """Hide the preview when its required packaged files are absent."""
    source = STUDIO if root is None else root
    try:
        _static_files(source)
    except PreviewError:
        return False
    return True


def _read_bundled_file(path: Path, limit: int) -> bytes:
    """Read a bounded regular file for subsequent integrity verification."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400:
        raise PreviewError("A bundled Studio file is not a regular file.")
    if before.st_size > limit:
        raise PreviewError("Bundled Studio files exceed the preview size limit.")
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise PreviewError("A bundled Studio file changed while it was read.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise PreviewError("Bundled Studio files exceed the preview size limit.")
    return data


def _static_files(root: Path) -> dict[str, tuple[str, bytes]]:
    files = {}
    remaining = MAX_BUNDLED_TOTAL

    def read(relative: str) -> bytes:
        nonlocal remaining
        data = _read_bundled_file(root / relative, min(MAX_BUNDLED_FILE, remaining))
        remaining -= len(data)
        return data

    try:
        verified = {}
        for relative, expected in STUDIO_FILE_SHA256.items():
            data = read(relative)
            if not secrets.compare_digest(hashlib.sha256(data).hexdigest(), expected):
                raise PreviewError("A bundled Studio file does not match the pinned integrity.")
            verified[relative] = data
        for route, relative in STATIC.items():
            mime = ("text/html; charset=utf-8" if route.endswith(".html")
                    else "text/css; charset=utf-8" if route.endswith(".css") else "text/javascript; charset=utf-8")
            files[route] = (mime, verified[relative])
        manifest = read(TWICE_SOURCE + "/SHA256SUMS.json")
        actual = hashlib.sha256(manifest).hexdigest()
        if not secrets.compare_digest(actual, TWICE_MANIFEST_SHA256):
            raise PreviewError("The bundled TWICE source manifest does not match the pinned integrity.")
        members = json.loads(manifest)
        for relative, expected in members.items():
            # The immutable, pinned manifest names only JS source files.
            path = Path(relative)
            if (not relative.startswith("src/") or path.suffix != ".js"
                    or path.is_absolute() or ".." in path.parts or "\\" in relative):
                raise PreviewError("Invalid TWICE source manifest entry.")
            data = read(TWICE_SOURCE + "/" + relative)
            if not secrets.compare_digest(hashlib.sha256(data).hexdigest(), expected):
                raise PreviewError("A bundled TWICE source file does not match the pinned integrity.")
            files["twice/" + relative] = ("text/javascript; charset=utf-8", data)
    except OSError as exc:
        raise PreviewError("Studio preview files are unavailable.") from exc
    return files


class PreviewSession:
    """A short-lived loopback server. Close explicitly or let it expire."""

    def __init__(self, selection: tuple[SelectedFile, ...], *, root: Path = STUDIO, lifetime: float = 900):
        static = _static_files(root)
        token = secrets.token_urlsafe(32)
        routes = dict(static)
        pages = []
        for item in selection:
            ext = Path(item.name).suffix.lower()
            if ext == ".json":
                routes["input/skeleton"] = (item.content_type, item.data)
            elif ext == ".atlas":
                routes["input/atlas"] = (item.content_type, item.data)
            else:
                route = f"input/page/{len(pages)}"
                pages.append({"name": item.name, "url": "../" + route, "dimensions": item.dimensions})
                routes[route] = (item.content_type, item.data)
        manifest = {"skeleton": "../input/skeleton", "atlas": "../input/atlas", "pages": pages}
        routes["input/manifest"] = ("application/json", json.dumps(manifest).encode())
        self._routes = routes
        self._lock = threading.Lock()
        self._closed = False
        owner = self
        prefix = "/s/" + token + "/"
        importmap = '{"imports":{"@benthic-systems/twice":"../twice/src/index.js"}}'
        script_hash = base64.b64encode(hashlib.sha256(importmap.encode()).digest()).decode()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def valid(self):
                return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

            def reply(self, code, mime="text/plain", body=b""):
                self.send_response(code)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; script-src 'self' 'sha256-" + script_hash +
                                 "'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
                                 "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlsplit(self.path).path
                if not self.valid() or not path.startswith(prefix):
                    self.reply(404)
                    return
                with owner._lock:
                    item = owner._routes.get(path.removeprefix(prefix))
                if item is None:
                    self.reply(404)
                else:
                    self.reply(200, *item)

            def do_POST(self):
                if (not self.valid() or urlsplit(self.path).path != prefix + "close"
                        or self.headers.get("Origin") != owner.origin):
                    self.reply(404)
                    return
                self.reply(204)
                threading.Thread(target=owner.close, daemon=True).start()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.origin = f"http://127.0.0.1:{self._server.server_port}"
        self.url = self.origin + prefix + "app/index.html"
        self._timer = threading.Timer(lifetime, self.close)
        self._timer.daemon = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self._timer.start()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._routes.clear()
        self._timer.cancel()
        self._server.shutdown()
        self._server.server_close()

    @property
    def closed(self):
        with self._lock:
            return self._closed
