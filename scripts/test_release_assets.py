#!/usr/bin/env python3
"""Regression tests for release executable and checksum validation."""

import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from verify_release_assets import ASSET_TARGETS, verify, verify_binary


def elf(machine=183, bits=64, interpreter=False, dynamic=None, flags=0):
    is_64 = bits == 64
    header_size, program_size = (64, 56) if is_64 else (52, 32)
    segments = 1 + int(interpreter) + int(dynamic is not None)
    payload = header_size + program_size * segments
    interp = b"/lib/ld-linux-aarch64.so.1\x00" if interpreter else b""
    dynamic_data = b""
    if dynamic is not None:
        dynamic_data = b"".join(struct.pack("<qQ" if is_64 else "<iI", *entry) for entry in dynamic)
    size = payload + len(interp) + len(dynamic_data)
    identity = b"\x7fELF" + bytes([2 if is_64 else 1, 1, 1]) + bytes(9)
    values = (3 if dynamic is not None else 2, machine, 1, payload, header_size, 0, flags,
              header_size, program_size, segments, 0, 0, 0)
    header = identity + struct.pack("<HHIQQQIHHHHHH" if is_64 else "<HHIIIIIHHHHHH", *values)

    def ph(kind, offset, length):
        if is_64:
            return struct.pack("<IIQQQQQQ", kind, 5, offset, offset, offset, length, length, 0x1000)
        return struct.pack("<IIIIIIII", kind, offset, offset, offset, length, length, 5, 0x1000)

    programs = ph(1, 0, size)
    if interpreter:
        programs += ph(3, payload, len(interp))
    if dynamic is not None:
        programs += ph(2, payload + len(interp), len(dynamic_data))
    return header + programs + interp + dynamic_data


def pe(machine=0x8664):
    dos = bytearray(64)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 60, 64)
    coff = struct.pack("<HHIIIHH", machine, 1, 0, 0, 0, 112, 2)
    optional = struct.pack("<H", 0x20B) + bytes(110)
    return bytes(dos) + b"PE\x00\x00" + coff + optional + bytes(40)


def macho(cpu=0x0100000C):
    return struct.pack("<IIIIIIII", 0xFEEDFACF, cpu, 0, 2, 1, 8, 0, 0) + struct.pack("<II", 0x1B, 8)


class ReleaseAssetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def binary(self, data, name="Linkvirel-linux-arm64-musl"):
        path = self.root / name
        path.write_bytes(data)
        return path

    def complete_set(self):
        for name, target in ASSET_TARGETS.items():
            if target == "x86_64-unknown-linux-musl":
                data = elf(machine=62)
            elif target == "armv7-unknown-linux-musleabihf":
                data = elf(machine=40, bits=32, flags=0x05000400)
            elif target == "aarch64-unknown-linux-musl":
                data = elf()
            elif "windows" in target:
                data = pe()
            else:
                data = macho(0x01000007 if target.startswith("x86_64") else 0x0100000C)
            self.binary(data, name)
            self.checksum(name)

    def checksum(self, name):
        digest = hashlib.sha256((self.root / name).read_bytes()).hexdigest()
        (self.root / (name + ".sha256")).write_text(f"{digest}  {name}\n", encoding="ascii")

    def test_static_arm64_accepted(self):
        self.assertEqual(verify_binary(self.binary(elf()), "aarch64-unknown-linux-musl"), "ELF static")

    def test_static_pie_without_shared_dependencies_accepted(self):
        path = self.binary(elf(dynamic=[(7, 0x2000), (8, 24), (0, 0)]))
        self.assertEqual(verify_binary(path, "aarch64-unknown-linux-musl"), "ELF static PIE")

    def test_dynamic_loader_rejected_even_with_musl_filename(self):
        with self.assertRaisesRegex(ValueError, "PT_INTERP"):
            verify_binary(self.binary(elf(interpreter=True)), "aarch64-unknown-linux-musl")

    def test_needed_library_without_interpreter_rejected(self):
        with self.assertRaisesRegex(ValueError, "DT_NEEDED"):
            verify_binary(self.binary(elf(dynamic=[(1, 1), (0, 0)])), "aarch64-unknown-linux-musl")

    def test_version_dependency_rejected(self):
        with self.assertRaisesRegex(ValueError, "version dependencies"):
            verify_binary(self.binary(elf(dynamic=[(0x6FFFFFFE, 1), (0, 0)])), "aarch64-unknown-linux-musl")

    def test_unterminated_dynamic_table_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unterminated"):
            verify_binary(self.binary(elf(dynamic=[(7, 1)])), "aarch64-unknown-linux-musl")

    def test_wrong_elf_machine_rejected(self):
        with self.assertRaisesRegex(ValueError, "architecture"):
            verify_binary(self.binary(elf(machine=62)), "aarch64-unknown-linux-musl")

    def test_wrong_elf_class_rejected(self):
        with self.assertRaisesRegex(ValueError, "class"):
            verify_binary(self.binary(elf(machine=40, bits=32)), "aarch64-unknown-linux-musl")

    def test_arm_hard_float_accepted(self):
        path = self.binary(elf(machine=40, bits=32, flags=0x05000400))
        self.assertEqual(verify_binary(path, "armv7-unknown-linux-musleabihf"), "ELF static")

    def test_arm_soft_float_rejected(self):
        with self.assertRaisesRegex(ValueError, "hard-float"):
            verify_binary(self.binary(elf(machine=40, bits=32, flags=0x05000200)), "armv7-unknown-linux-musleabihf")

    def test_truncated_elf_rejected(self):
        with self.assertRaisesRegex(ValueError, "Truncated"):
            verify_binary(self.binary(elf()[:-1]), "aarch64-unknown-linux-musl")

    def test_pe_x86_64_accepted(self):
        self.assertEqual(verify_binary(self.binary(pe()), "x86_64-pc-windows-msvc"), "PE32+ x86_64")

    def test_pe_wrong_machine_rejected(self):
        with self.assertRaisesRegex(ValueError, "x86_64"):
            verify_binary(self.binary(pe(machine=0xAA64)), "x86_64-pc-windows-msvc")

    def test_both_macos_architectures_accepted(self):
        for cpu, target in [(0x01000007, "x86_64-apple-darwin"), (0x0100000C, "aarch64-apple-darwin")]:
            with self.subTest(target=target):
                self.assertTrue(verify_binary(self.binary(macho(cpu)), target).startswith("Mach-O"))

    def test_macos_wrong_architecture_rejected(self):
        with self.assertRaisesRegex(ValueError, "architecture"):
            verify_binary(self.binary(macho()), "x86_64-apple-darwin")

    def test_renamed_wrong_format_rejected(self):
        with self.assertRaisesRegex(ValueError, "Linux ELF"):
            verify_binary(self.binary(pe()), "aarch64-unknown-linux-musl")

    def test_complete_asset_set_and_checksums_accepted(self):
        self.complete_set()
        verify(self.root)

    def test_glibc_binary_with_correct_name_and_checksum_rejected(self):
        self.complete_set()
        name = "Linkvirel-linux-arm64-musl"
        self.binary(elf(interpreter=True, dynamic=[(1, 1), (0, 0)]), name)
        self.checksum(name)
        with self.assertRaisesRegex(ValueError, "PT_INTERP"):
            verify(self.root)

    def test_checksum_mismatch_rejected(self):
        self.complete_set()
        name = "Linkvirel-linux-arm64-musl"
        with (self.root / name).open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            verify(self.root)

    def test_missing_or_unexpected_assets_rejected(self):
        self.complete_set()
        (self.root / "unexpected").write_text("extra")
        with self.assertRaisesRegex(ValueError, "Asset set mismatch"):
            verify(self.root)
        (self.root / "unexpected").unlink()
        (self.root / "Linkvirel-linux-arm64-musl").unlink()
        with self.assertRaisesRegex(ValueError, "Asset set mismatch"):
            verify(self.root)


if __name__ == "__main__":
    unittest.main()
