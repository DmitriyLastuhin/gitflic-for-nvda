#!/usr/bin/env python3
"""Build a deterministic .nvda-addon archive and optionally install a dev copy."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import zipfile


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addon"
DIST = ROOT / "dist"
PACKAGE_NAME = "gitflicForNVDA"


def manifest_value(name: str) -> str:
    text = (ADDON / "manifest.ini").read_text(encoding="utf-8")
    match = re.search(rf"(?m)^{re.escape(name)}\s*=\s*(.+?)\s*$", text)
    return match.group(1).strip() if match else ""


def addon_files():
    for path in sorted(ADDON.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ADDON)
        if "__pycache__" in rel.parts or path.suffix.lower() in (".pyc", ".pyo"):
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        yield path, PurePosixPath(rel.as_posix())


def build():
    version = manifest_value("version")
    if not version:
        raise SystemExit("manifest.ini: version is missing")
    DIST.mkdir(exist_ok=True)
    output = DIST / f"{PACKAGE_NAME}-{version}.nvda-addon"
    files = list(addon_files())
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path, rel in files:
            info = zipfile.ZipInfo(str(rel), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes(), compresslevel=9)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    print(f"Built: {output}")
    print(f"Files: {len(files)}")
    print(f"Size: {output.stat().st_size} bytes")
    print(f"SHA-256: {digest}")
    return output


def install(destination: Path):
    destination = destination.resolve()
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(
        ADDON,
        destination,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    print(f"Development copy installed: {destination}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-to", type=Path, help="copy the add-on tree to this directory for development")
    args = parser.parse_args()
    build()
    if args.install_to:
        install(args.install_to)


if __name__ == "__main__":
    main()
