"""Regression tests for executable invocation names, without starting a backend."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_support import resolve_executable


@contextmanager
def working_directory(directory):
    previous = Path.cwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


@unittest.skipUnless(os.name == "posix", "multicall symlink regression targets POSIX CI runners")
class ExecutableResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="linkvirel-executable-")
        self.addCleanup(self.temporary.cleanup)
        # macOS can spell the same temporary parent as /var or /private/var.
        # Fix the parent spelling before creating the alias; never resolve an
        # executable or its redis-server symlink to make an assertion pass.
        with working_directory(self.temporary.name):
            self.root = Path.cwd()
        self.bin = self.root / "programs with spaces"
        self.bin.mkdir()
        self.other = self.root / "unrelated cwd"
        self.other.mkdir()
        # This really executes a multicall program through a symlink. Resolving
        # the link before exec selects the wrong mode, just like Ubuntu Redis.
        self.target = self.bin / "redis-check-rdb"
        self.target.write_text(
            '#!/bin/sh\n'
            'case "${0##*/}" in\n'
            '  redis-server) printf "server-mode\\n%s\\n" "$0" ;;\n'
            '  *) printf "wrong-mode:%s\\n" "${0##*/}" >&2; exit 64 ;;\n'
            'esac\n', encoding="utf-8")
        self.target.chmod(0o755)
        self.server = self.bin / "redis-server"
        self.server.symlink_to(self.target.name)

    def assert_server_starts(self, executable):
        self.assertTrue(executable.is_absolute())
        self.assertTrue(executable.is_symlink())
        process = subprocess.run(
            [str(executable), "--version"], cwd=self.other,
            capture_output=True, text=True, timeout=5, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout.splitlines(), ["server-mode", str(executable)])

    def test_fixture_catches_dereferencing_to_the_multicall_target(self):
        process = subprocess.run(
            [str(self.target), "--version"], capture_output=True,
            text=True, timeout=5, check=False)
        self.assertEqual(process.returncode, 64)
        self.assertIn("wrong-mode:redis-check-rdb", process.stderr)
        self.assert_server_starts(resolve_executable(self.server, description="redis-server"))

    def test_absolute_symlink_preserves_the_server_invocation(self):
        executable = resolve_executable(str(self.server), description="redis-server")
        self.assertEqual(executable, self.server)
        self.assert_server_starts(executable)

    def test_path_lookup_executes_the_server_alias(self):
        with patch.dict(os.environ, {"PATH": str(self.bin)}):
            executable = resolve_executable("redis-server", description="redis-server")
        self.assertEqual(executable, self.server)
        self.assert_server_starts(executable)

    def test_relative_explicit_path_becomes_absolute_without_dereferencing(self):
        with working_directory(self.root):
            executable = resolve_executable("./programs with spaces/redis-server")
        self.assertEqual(executable, self.server)
        self.assert_server_starts(executable)

    def test_relative_path_entry_is_fixed_before_the_child_changes_cwd(self):
        with working_directory(self.root), patch.dict(os.environ, {"PATH": self.bin.name}):
            executable = resolve_executable("redis-server")
        self.assertEqual(executable, self.server)
        self.assert_server_starts(executable)

    def test_home_expansion_preserves_the_server_alias(self):
        home = Path.home()
        with tempfile.TemporaryDirectory(prefix="linkvirel-executable-", dir=home) as directory:
            alias = Path(directory) / "redis-server"
            alias.symlink_to(self.target)
            executable = resolve_executable("~/" + alias.relative_to(home).as_posix())
            self.assertEqual(executable, alias)
            self.assert_server_starts(executable)

    def test_missing_absolute_path_and_path_command_fail_clearly(self):
        with self.assertRaisesRegex(FileNotFoundError, "redis-server not found"):
            resolve_executable(self.bin / "not-installed", description="redis-server")
        with patch.dict(os.environ, {"PATH": str(self.bin)}):
            with self.assertRaisesRegex(FileNotFoundError, "redis-server not found on PATH"):
                resolve_executable("missing-redis-server", description="redis-server")

    def test_non_executable_files_and_directories_are_rejected(self):
        unavailable = self.bin / "not-executable"
        unavailable.write_text("not a program", encoding="utf-8")
        unavailable.chmod(0o644)
        with self.assertRaises(PermissionError):
            resolve_executable(unavailable)
        with patch.dict(os.environ, {"PATH": str(self.bin)}):
            with self.assertRaises(PermissionError):
                resolve_executable(unavailable.name)
        with self.assertRaises(IsADirectoryError):
            resolve_executable(self.bin)
        with self.assertRaises(ValueError):
            resolve_executable("")

    def test_path_skips_an_earlier_non_executable_entry(self):
        first = self.root / "not executable on PATH"
        first.mkdir()
        shadow = first / "redis-server"
        shadow.write_text("not executable", encoding="utf-8")
        shadow.chmod(0o644)
        with patch.dict(os.environ, {"PATH": os.pathsep.join((str(first), str(self.bin)))}):
            executable = resolve_executable("redis-server")
        self.assertEqual(executable, self.server)
        self.assert_server_starts(executable)


if __name__ == "__main__":
    unittest.main()
