"""Small, standard-library helpers shared by the process-based smoke tests."""

import errno
import os
from pathlib import Path
import shutil


def resolve_executable(value, *, description="executable"):
    """Find an executable and return an absolute Path without dereferencing links.

    Bare command names use PATH. Absolute paths, relative paths containing a
    separator, and ~/ paths are used directly. Keeping the selected filename is
    essential for multicall executables: Debian/Ubuntu's redis-server can be a
    symlink to redis-check-rdb, whose behavior depends on argv[0]. Never use
    Path.resolve() or realpath() on the selected invocation path.
    """
    raw = os.fspath(value)
    if not raw:
        raise ValueError(f"{description} path must not be empty")
    expanded = os.path.expanduser(raw)
    has_separator = os.sep in expanded or (os.altsep and os.altsep in expanded)
    if not has_separator and not os.path.isabs(expanded):
        selected = shutil.which(expanded)
        if selected is None:
            # Distinguish an existing non-executable file from a missing command,
            # without letting an earlier non-executable PATH entry shadow a
            # valid executable in a later directory.
            existing = shutil.which(expanded, mode=os.F_OK)
            if existing is not None:
                raise PermissionError(errno.EACCES, f"{description} is not executable", existing)
            raise FileNotFoundError(errno.ENOENT, f"{description} not found on PATH", raw)
        candidate = Path(selected)
    else:
        candidate = Path(expanded)
    if not candidate.is_absolute():
        # Joining cwd retains symlink names and '..' traversal semantics. Unlike
        # resolve/realpath, this does not replace the invocation with its target.
        candidate = Path.cwd() / candidate
    if not candidate.is_file():
        if candidate.is_dir():
            raise IsADirectoryError(errno.EISDIR, f"{description} is a directory", str(candidate))
        raise FileNotFoundError(errno.ENOENT, f"{description} not found", str(candidate))
    if not os.access(candidate, os.X_OK):
        raise PermissionError(errno.EACCES, f"{description} is not executable", str(candidate))
    return candidate
