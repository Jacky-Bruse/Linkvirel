#!/usr/bin/env python3
"""Verify release checksums, executable architectures, and static Linux linkage."""

import argparse
import hashlib
import struct
from pathlib import Path

ASSET_TARGETS = {
    "Linkvirel-linux-amd64-musl": "x86_64-unknown-linux-musl",
    "Linkvirel-linux-armv7-musl": "armv7-unknown-linux-musleabihf",
    "Linkvirel-linux-arm64-musl": "aarch64-unknown-linux-musl",
    "Linkvirel-windows-amd64-musl.exe": "x86_64-pc-windows-msvc",
    "Linkvirel-macos-amd64-musl": "x86_64-apple-darwin",
    "Linkvirel-macos-arm64-musl": "aarch64-apple-darwin",
}
ASSETS = tuple(ASSET_TARGETS)


def unpack(data, offset, layout):
    size = struct.calcsize(layout)
    if offset < 0 or offset + size > len(data):
        raise ValueError("Truncated executable header or table")
    return struct.unpack_from(layout, data, offset)


def verify_elf(data, target):
    expected_class, expected_machine = {
        "x86_64-unknown-linux-musl": (2, 62),
        "armv7-unknown-linux-musleabihf": (1, 40),
        "aarch64-unknown-linux-musl": (2, 183),
    }[target]
    if len(data) < 16 or data[:4] != b"\x7fELF":
        raise ValueError("Expected a Linux ELF executable")
    if data[4] != expected_class or data[5:7] != b"\x01\x01":
        raise ValueError("Wrong ELF class, byte order, or version for " + target)
    is_64 = expected_class == 2
    layout = "<HHIQQQIHHHHHH" if is_64 else "<HHIIIIIHHHHHH"
    header = unpack(data, 16, layout)
    kind, machine, version = header[:3]
    phoff, flags, ehsize, phentsize, phnum = header[4], header[6], header[7], header[8], header[9]
    header_size, program_size = (64, 56) if is_64 else (52, 32)
    if kind not in (2, 3) or machine != expected_machine or version != 1:
        raise ValueError("Wrong ELF architecture or executable type for " + target)
    if ehsize != header_size or phoff < ehsize or phentsize != program_size or not phnum:
        raise ValueError("Invalid ELF program-header table")
    if phoff + phentsize * phnum > len(data):
        raise ValueError("Truncated ELF program-header table")
    if target == "armv7-unknown-linux-musleabihf" and (
        flags & 0xFF000000 != 0x05000000 or not flags & 0x400 or flags & 0x200
    ):
        raise ValueError("Expected ARM EABI5 hard-float executable")
    loads = 0
    dynamic = False
    for index in range(phnum):
        values = unpack(data, phoff + index * phentsize, "<IIQQQQQQ" if is_64 else "<IIIIIIII")
        segment = values[0]
        offset, size = (values[2], values[5]) if is_64 else (values[1], values[4])
        if segment == 3:
            raise ValueError("Linux binary has PT_INTERP and requires a dynamic loader; rebuild with a musl target")
        if offset + size > len(data):
            raise ValueError("Truncated ELF segment")
        if segment == 1:
            loads += 1
        if segment != 2:
            continue
        dynamic = True
        # Static PIE contains PT_DYNAMIC for self-relocation. It is static only
        # when there is no interpreter, DT_NEEDED library, or version dependency.
        entry_size = 16 if is_64 else 8
        if not size or size % entry_size:
            raise ValueError("Invalid ELF dynamic table")
        terminated = False
        for entry in range(offset, offset + size, entry_size):
            tag, value = unpack(data, entry, "<qQ" if is_64 else "<iI")
            if tag == 0:
                terminated = True
                break
            if tag == 1:
                raise ValueError("Linux binary has DT_NEEDED shared-library dependencies")
            if tag in (0x6FFFFFFE, 0x6FFFFFFF) and value:
                raise ValueError("Linux binary has shared-library version dependencies")
        if not terminated:
            raise ValueError("Unterminated ELF dynamic table")
    if not loads:
        raise ValueError("ELF executable has no loadable segments")
    return "ELF static PIE" if dynamic else "ELF static"


def verify_pe(data):
    if data[:2] != b"MZ":
        raise ValueError("Expected a Windows PE executable")
    (pe_offset,) = unpack(data, 60, "<I")
    if data[pe_offset:pe_offset + 4] != b"PE\x00\x00":
        raise ValueError("Invalid Windows PE signature")
    machine, section_count, _, _, _, optional_size, characteristics = unpack(data, pe_offset + 4, "<HHIIIHH")
    optional = pe_offset + 24
    (magic,) = unpack(data, optional, "<H")
    if machine != 0x8664 or magic != 0x20B:
        raise ValueError("Expected a Windows x86_64 PE32+ executable")
    if not characteristics & 2 or characteristics & 0x2000 or optional_size < 112 or not section_count:
        raise ValueError("Invalid Windows executable headers")
    section_offset = optional + optional_size
    if section_offset + section_count * 40 > len(data):
        raise ValueError("Truncated Windows section table")
    return "PE32+ x86_64"


def verify_macho(data, target):
    if data[:4] != b"\xcf\xfa\xed\xfe":
        raise ValueError("Expected a thin 64-bit macOS Mach-O executable")
    _, cpu, _, kind, commands, command_bytes, _, _ = unpack(data, 0, "<IIIIIIII")
    expected_cpu = 0x01000007 if target == "x86_64-apple-darwin" else 0x0100000C
    if cpu != expected_cpu or kind != 2:
        raise ValueError("Wrong macOS architecture or executable type for " + target)
    end = 32 + command_bytes
    if end > len(data):
        raise ValueError("Truncated Mach-O load commands")
    offset = 32
    for _ in range(commands):
        _, size = unpack(data, offset, "<II")
        if size < 8 or size % 8 or offset + size > end:
            raise ValueError("Invalid Mach-O load command")
        offset += size
    if offset != end or not commands:
        raise ValueError("Invalid Mach-O load-command count")
    return "Mach-O 64-bit " + ("x86_64" if cpu == 0x01000007 else "arm64")


def verify_binary(path, target):
    """Reject a mislabeled executable or Linux binary requiring shared libraries."""
    path = Path(path)
    if target not in ASSET_TARGETS.values():
        raise ValueError("Unsupported release target: " + target)
    data = path.read_bytes()
    if not data:
        raise ValueError("Empty binary: " + path.name)
    if "linux" in target:
        return verify_elf(data, target)
    if target == "x86_64-pc-windows-msvc":
        return verify_pe(data)
    return verify_macho(data, target)


def verify(directory):
    expected = set(ASSETS) | {name + ".sha256" for name in ASSETS}
    actual = {path.name for path in directory.iterdir() if path.is_file()}
    if actual != expected:
        raise ValueError(f"Asset set mismatch: missing={sorted(expected - actual)}, unexpected={sorted(actual - expected)}")
    for name in ASSETS:
        target = directory / name
        verify_binary(target, ASSET_TARGETS[name])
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
    parser.add_argument("--binary", type=Path, help="Validate one binary before packaging")
    parser.add_argument("--target", choices=sorted(ASSET_TARGETS.values()), help="Expected Rust target for --binary")
    args = parser.parse_args()
    if bool(args.binary) != bool(args.target):
        parser.error("--binary and --target must be used together")
    try:
        if args.binary:
            result = verify_binary(args.binary, args.target)
        else:
            verify(args.directory)
    except (ValueError, OSError, UnicodeError) as error:
        parser.exit(1, str(error) + "\n")
    if args.binary:
        print(f"Verified {args.binary.name}: {args.target}, {result}.")
    else:
        print("Verified all six Linkvirel executable formats, architectures, static Linux linkage, and SHA256 files.")


if __name__ == "__main__":
    main()
