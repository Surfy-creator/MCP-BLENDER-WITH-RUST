# SPDX-License-Identifier: GPL-3.0-or-later
"""Compact text encoder: every byte returned here is read by the model. No bpy."""

DECIMALS = 3
LIMIT = 50  # default row limit of every list


def num(x):
    """3 decimals at most, no trailing zeros, no negative zero."""
    s = f"{float(x):.{DECIMALS}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def vec(values):
    return ",".join(num(v) for v in values)


def table(header, rows, limit=LIMIT):
    """Tab-separated rows under a header line; past `limit`, one line says how to narrow."""
    limit = max(0, int(limit))
    lines = ["\t".join(header)]
    lines += ["\t".join(str(c) for c in row) for row in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"… {len(rows) - limit} more; narrow with filter or raise limit")
    return "\n".join(lines)
