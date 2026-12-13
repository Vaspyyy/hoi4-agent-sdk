"""
Diff generation for previewing changes.
"""

from __future__ import annotations

import difflib
import re

_PHYSICAL_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


def _split_physical_lines(text: str) -> list[str]:
    """Split only on CR/LF line endings, keeping terminators.

    ``str.splitlines()`` also splits on Unicode separators such as U+2028,
    which belong inside a single physical line in HOI4 scripts.
    """
    return _PHYSICAL_LINE_RE.findall(text)


def unified_diff(original: str, modified: str, filename: str = "") -> str:
    original_lines = _split_physical_lines(original)
    modified_lines = _split_physical_lines(modified)

    from_label = f"a/{filename}" if filename else "original"
    to_label = f"b/{filename}" if filename else "modified"

    diff_lines = difflib.unified_diff(
        original_lines,
        modified_lines,
        fromfile=from_label,
        tofile=to_label,
    )
    # difflib preserves unterminated content records, so joining them directly
    # would merge adjacent removals, additions, or context lines in the preview.
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        for line in diff_lines
    )
