"""Fetch and verify the pinned repak CLI release for Windows builds.

The standalone Windows archive bundles repak so players do not need to install
it separately. The upstream release zip is pinned by exact size and SHA-256 and
only the expected license/readme files and executable are extracted.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import io
from pathlib import Path
import sys
import urllib.parse
import urllib.request
import zipfile

REPAK_VERSION = "0.2.3"
REPAK_ASSET = "repak_cli-x86_64-pc-windows-msvc.zip"
REPAK_URL = (
    "https://github.com/trumank/repak/releases/download/"
    f"v{REPAK_VERSION}/{REPAK_ASSET}"
)
REPAK_SIZE = 2_022_374
REPAK_SHA256 = (
    "6720d602144d75df477a99d5bedb6ea780997546afc335901d4937cafeaa73fa"
)
REPAK_FILES = ("repak.exe", "LICENSE-APACHE", "LICENSE-MIT", "README.md")


class RepakFetchError(RuntimeError):
    """Raised when the pinned repak release cannot be fetched or verified."""


def verify_repak_archive(
    data: bytes,
    *,
    expected_size: int = REPAK_SIZE,
    expected_sha256: str = REPAK_SHA256,
) -> str:
    """Verify the downloaded archive bytes against the pinned size and hash."""
    if not isinstance(data, (bytes, bytearray)):
        raise RepakFetchError("repak archive must be bytes")
    if len(data) != expected_size:
        raise RepakFetchError(
            f"repak archive size mismatch: expected {expected_size}, "
            f"got {len(data)}"
        )
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise RepakFetchError(
            f"repak archive SHA-256 mismatch: expected {expected_sha256}, "
            f"got {digest}"
        )
    return digest


def _read_repak_members(data: bytes) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            by_name: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                name = info.filename
                if (
                    info.is_dir()
                    or name not in REPAK_FILES
                    or name in by_name
                    or ((info.external_attr >> 16) & 0o170000) == 0o120000
                ):
                    raise RepakFetchError(
                        f"unsafe repak archive member: {name!r}"
                    )
                by_name[name] = info
            missing = sorted(set(REPAK_FILES) - set(by_name))
            if missing:
                raise RepakFetchError(
                    "repak archive is missing required member(s): "
                    + ", ".join(missing)
                )
            payloads = {
                name: archive.read(by_name[name]) for name in REPAK_FILES
            }
    except RepakFetchError:
        raise
    except (
        OSError,
        ValueError,
        RuntimeError,
        NotImplementedError,
        zipfile.BadZipFile,
    ) as exc:
        raise RepakFetchError(f"invalid repak archive: {exc}") from exc
    if not payloads["repak.exe"]:
        raise RepakFetchError("repak archive contains an empty repak.exe")
    return payloads


def extract_repak_archive(
    data: bytes,
    output_dir: str | Path,
    *,
    expected_size: int = REPAK_SIZE,
    expected_sha256: str = REPAK_SHA256,
) -> tuple[Path, ...]:
    """Verify and extract the expected flat repak files into output_dir."""
    verify_repak_archive(
        data, expected_size=expected_size, expected_sha256=expected_sha256
    )
    payloads = _read_repak_members(data)
    output = Path(output_dir)
    if output.is_symlink():
        raise RepakFetchError(
            f"repak output directory must not be a symlink: {output}"
        )
    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RepakFetchError(
            f"cannot create repak output directory {output}: {exc}"
        ) from exc
    if not output.is_dir():
        raise RepakFetchError(f"repak output path is not a directory: {output}")
    targets = [output / name for name in REPAK_FILES]
    for target in targets:
        if target.exists() or target.is_symlink():
            raise RepakFetchError(
                f"refusing to overwrite existing repak bundle file: {target}"
            )
    written: list[Path] = []
    try:
        for target in targets:
            handle = target.open("xb")
            written.append(target)
            with handle:
                handle.write(payloads[target.name])
    except OSError as exc:
        for target in written:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
        raise RepakFetchError(
            f"cannot write repak bundle files in {output}: {exc}"
        ) from exc
    return tuple(targets)


def fetch_repak(
    output_dir: str | Path,
    *,
    url: str = REPAK_URL,
    opener=None,
    timeout: float = 60.0,
    expected_size: int = REPAK_SIZE,
    expected_sha256: str = REPAK_SHA256,
) -> tuple[Path, ...]:
    """Download, verify, and extract the pinned repak release."""
    if opener is None:
        opener = urllib.request.urlopen
    if urllib.parse.urlsplit(url).scheme.lower() != "https":
        raise RepakFetchError(f"repak download must use HTTPS: {url!r}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "MOON-ANCHOR-repak-fetch"}
    )
    try:
        with opener(request, timeout=timeout) as response:
            final_url = response.geturl()
            if urllib.parse.urlsplit(str(final_url)).scheme.lower() != "https":
                raise RepakFetchError(
                    f"repak download must use HTTPS: {final_url!r}"
                )
            data = response.read(expected_size + 1)
    except RepakFetchError:
        raise
    except (OSError, http.client.HTTPException) as exc:
        raise RepakFetchError(
            f"cannot download repak archive: {exc}"
        ) from exc
    return extract_repak_archive(
        data,
        output_dir,
        expected_size=expected_size,
        expected_sha256=expected_sha256,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch the pinned repak CLI release for Windows builds"
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="directory to receive repak.exe and license/readme files",
    )
    args = parser.parse_args(argv)
    try:
        fetch_repak(args.output)
    except (RepakFetchError, OSError, http.client.HTTPException) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"Fetched repak v{REPAK_VERSION} "
        f"(sha256 {REPAK_SHA256}): {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
