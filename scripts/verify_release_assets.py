#!/usr/bin/env python3
"""Reject an incomplete or incorrectly checksummed Linkvirel release asset set."""

import argparse
import hashlib
from pathlib import Path

ASSETS = (
    "Linkvirel-linux-amd64-musl",
    "Linkvirel-linux-armv7-musl",
    "Linkvirel-linux-arm64-musl",
    "Linkvirel-windows-amd64-musl.exe",
    "Linkvirel-macos-amd64-musl",
    "Linkvirel-macos-arm64-musl",
)


def verify(directory):
    expected = set(ASSETS) | {name + ".sha256" for name in ASSETS}
    actual = {path.name for path in directory.iterdir() if path.is_file()}
    if actual != expected:
        raise ValueError(f"Asset set mismatch: missing={sorted(expected - actual)}, unexpected={sorted(actual - expected)}")
    for name in ASSETS:
        target = directory / name
        if target.stat().st_size == 0:
            raise ValueError("Empty binary: " + name)
        fields = (directory / (name + ".sha256")).read_text(encoding="ascii").strip().split()
        if len(fields) != 2 or fields[1].lstrip("*") != name:
            raise ValueError("Invalid checksum manifest: " + name)
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if fields[0].lower() != digest.hexdigest():
            raise ValueError("SHA256 mismatch: " + name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=Path("dist"))
    args = parser.parse_args()
    try:
        verify(args.directory)
    except (ValueError, OSError, UnicodeError) as error:
        parser.exit(1, str(error) + "\n")
    print("Verified all six Linkvirel binaries and their individual SHA256 files.")


if __name__ == "__main__":
    main()
