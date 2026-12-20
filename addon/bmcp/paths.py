# SPDX-License-Identifier: GPL-3.0-or-later
"""Path confinement (spec S5): every file bmcp reads or writes sits under an allowed root.

Roots come from Blender's side only (environment, preferences, the open .blend), never from a
request. Checks run on the fully resolved path (symlinks and junctions followed), and that same
resolved path is what callers hand to Blender. No bpy here."""

import ntpath
import os
import re

MAX_PATH = 1024
_DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?![\\/])")


class PathError(ValueError):
    pass


def bmcp_home():
    """Mirror of src/session.rs: BMCP_HOME, else %LOCALAPPDATA%/bmcp, else ~/.local/state/bmcp."""
    home = os.environ.get("BMCP_HOME")
    if not home and os.environ.get("LOCALAPPDATA"):
        home = os.path.join(os.environ["LOCALAPPDATA"], "bmcp")
    return home or os.path.join(os.path.expanduser("~"), ".local", "state", "bmcp")


def work_dir():
    """Where relative paths land: BMCP_WORK, else <bmcp home>/work."""
    return os.environ.get("BMCP_WORK") or os.path.join(bmcp_home(), "work")


def temp_dir():
    """bmcp's own scratch (renders, captures), private to the user, unlike a shared /tmp."""
    return os.path.join(bmcp_home(), "tmp")


def ensure_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def confine(raw, roots, base, *, must_exist=False, exts=None):
    """The resolved absolute path of `raw` if it sits under one of `roots`, else PathError.

    `base` anchors relative paths. `must_exist` for reads. `exts`: allowed lower-case suffixes."""
    if not isinstance(raw, str) or not raw.strip():
        raise PathError("path must be a non-empty string")
    if len(raw) > MAX_PATH or "\0" in raw:
        raise PathError("path too long or contains NUL")
    _reject_special(raw)
    joined = raw if os.path.isabs(raw) else os.path.join(base, raw)
    real = os.path.realpath(joined)
    _reject_special(real)  # a junction or link may resolve to a share or a device
    if not any(_inside(real, r) for r in roots if r):
        raise PathError(f"{_short(raw)} is outside the allowed folders (see bmcp doctor)")
    if exts is not None and os.path.splitext(real)[1].lower() not in exts:
        raise PathError(f"extension must be one of {','.join(sorted(exts))}")
    if must_exist and not os.path.isfile(real):
        raise PathError(f"{_short(raw)} not found")
    if not must_exist and not os.path.isdir(os.path.dirname(real)):
        raise PathError(f"folder of {_short(raw)} does not exist")
    return real


def _reject_special(p):
    # Windows reads / and \ alike: "/\host\share" is a share too. Checked before realpath(),
    # which would contact the host.
    lead = p[:2].replace("/", "\\") if os.name == "nt" else p[:2]
    if lead in ("\\\\", "//"):
        raise PathError("network and device paths are not allowed")
    if os.name == "nt":
        if "?" in p or "*" in p:  # never in a file name; "\\??\\UNC\\host" names a share
            raise PathError("'?' and '*' are not allowed in paths")
        if _DRIVE_RELATIVE.match(p):
            raise PathError("drive-relative paths (C:foo) are not allowed")
        if ":" in ntpath.splitdrive(p)[1]:
            raise PathError("':' is only allowed after the drive letter")


def _inside(real, root):
    root = os.path.realpath(root)
    try:
        common = os.path.commonpath([os.path.normcase(real), os.path.normcase(root)])
    except ValueError:  # different drives
        return False
    return common == os.path.normcase(root)


def _short(p):
    return repr(p if len(p) <= 60 else "…" + p[-59:])
