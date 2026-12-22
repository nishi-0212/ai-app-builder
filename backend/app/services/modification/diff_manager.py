"""File-level unified diffs, change statistics and approval flags."""

from __future__ import annotations

import difflib


def unified_diff(path: str, old: str | None, new: str | None) -> str:
    """Git-style unified diff (3 lines of context) between two LF texts."""
    a = (old or "").splitlines(keepends=True)
    b = (new or "").splitlines(keepends=True)
    for lines in (a, b):
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n\\ No newline at end of file\n"
    header = f"diff --git a/{path} b/{path}\n"
    if old is None:
        header += "new file\n"
    elif new is None:
        header += "deleted file\n"
    body = "".join(difflib.unified_diff(a, b, fromfile="/dev/null" if old is None else f"a/{path}",
                                        tofile="/dev/null" if new is None else f"b/{path}", n=3))
    return header + body


def diff_stats(diff: str) -> tuple[int, int]:
    additions = deletions = 0
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            additions += 1
        elif line.startswith("-") and not line.startswith("---"):
            deletions += 1
    return additions, deletions


def change_flags(action: str, old: str | None, deletions: int, *, replace_ratio: float) -> list[str]:
    """``delete``: removes a file. ``replace``: rewrites most of an existing file (>= 20 lines).
    Both need explicit approval when applying."""
    if action == "delete":
        return ["delete"]
    if action == "modify" and old is not None:
        old_lines = len(old.splitlines())
        if old_lines >= 20 and deletions / old_lines > replace_ratio:
            return ["replace"]
    return []
