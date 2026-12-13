"""
Country Tag Management
"""

from __future__ import annotations

import re
from pathlib import Path
from collections.abc import Iterable

from .layers import ContentView, as_view
from .patching import replace_assignment, top_level_assignments
from .paths import COUNTRY_TAG_RE, require_country_tag
from .syntax import Assignment, Scalar, parse
from .textio import encode_text, read_text, write_text


def _tag_registrations(text: str) -> list[Assignment]:
    return [
        item
        for item in parse(text).root.assignments()
        if item.op == "="
        and type(item.value) is Scalar
        and COUNTRY_TAG_RE.fullmatch(item.name)
    ]


def country_tag_entries(text: str) -> list[tuple[str, str]]:
    """Return the ``TAG = "countries/File.txt"`` registrations of a file, in order.

    Comments, quoted ``#`` characters and other statements such as
    ``dynamic_tags = yes`` are never registrations.
    """

    return [(item.name, item.scalar or "") for item in _tag_registrations(text)]


def remove_country_tag_entries(text: str, tags: set[str] | frozenset[str]) -> str:
    """Remove every registration of ``tags`` and leave all other bytes alone."""

    spans = [
        span
        for span in top_level_assignments(text)
        if span.key in tags and not span.is_block
    ]
    for span in reversed(spans):
        text = replace_assignment(text, span, None)
    return text


def _parse_country_tag_line(line: str) -> tuple[str, str] | None:
    """Read one registration line (kept for callers of the old line reader)."""

    entries = country_tag_entries(line)
    return entries[0] if entries else None


def _tag_files_mapping(files: Iterable[Path]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for f in files:
        for tag, target in country_tag_entries(read_text(f)):
            mapping[tag] = target
    return mapping


def _parse_tag_file_mapping(country_tags_dir: Path) -> dict[str, str]:
    if not country_tags_dir.is_dir():
        return {}
    return _tag_files_mapping(sorted(country_tags_dir.glob("*.txt")))


def tag_file_mapping(root: Path | ContentView) -> dict[str, str]:
    """``TAG -> "countries/File.txt"`` from the ``common/country_tags`` of ``root``."""

    view = as_view(root)
    assert view is not None
    return _tag_files_mapping(view.glob("common/country_tags", "*.txt").values())


def _country_definition_relative(declared: str) -> Path | None:
    """Resolve a tag-file target relative to ``common/``."""

    cleaned = declared.replace("\\", "/").lstrip("/")
    if not cleaned:
        return None
    relative = Path(cleaned)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    return Path("common") / relative


def resolve_country_filename(
    base: Path | ContentView, tag: str, mapping: dict[str, str] | None = None
) -> Path | None:
    view = as_view(base)
    assert view is not None
    mapping = mapping if mapping is not None else tag_file_mapping(view)
    rel = mapping.get(tag)
    if rel:
        target = _country_definition_relative(rel)
        if target is not None:
            found = view.file(target)
            if found is not None:
                return found
    return view.file(Path("common") / "countries" / f"{tag}.txt")


def load_vanilla_tags(hoi4_install: Path | ContentView) -> set[str]:
    return set(tag_file_mapping(hoi4_install))


def load_mod_tags(mod_root: Path) -> list[str]:
    tags: set[str] = set()
    d = mod_root / "common/country_tags"
    if not d.exists():
        return []
    for f in d.glob("*.txt"):
        tags.update(tag for tag, _ in country_tag_entries(read_text(f)))
    return sorted(tags)


def add_country_tag(mod_root: Path, tag: str) -> Path:
    tag = require_country_tag(tag)
    p = mod_root / "common/country_tags/00_generated_tags.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    line = f'{tag} = "countries/{tag}.txt"\n'
    if not p.exists():
        write_text(p, line)
        return p
    original = p.read_bytes()
    content = read_text(p)
    if any(existing == tag for existing, _ in country_tag_entries(content)):
        return p
    separator = "\n" if content and not content.endswith("\n") else ""
    p.write_bytes(encode_text(content + separator + line, like=original))
    return p


_PHYSICAL_NEWLINE_RE = re.compile(r"\r\n|\r|\n")


def sort_generated_country_tags(text: str) -> str:
    """Canonicalize an SDK-owned generated country-tag table."""

    # A registration that owns its whole line (no comment, nothing else on
    # it) is canonical and sorted; the last one of a tag wins. Every other
    # line, comments and commented registrations included, stays first in
    # its original order. Split strictly on CR/LF physical newlines so Unicode
    # line separators inside comments (e.g. U+2028/U+2029/U+0085) stay intact.
    normalized = _PHYSICAL_NEWLINE_RE.sub("\n", text)
    entries: dict[str, str] = {}
    owned: list[tuple[int, int]] = []
    for item in _tag_registrations(normalized):
        if type(item.value) is not Scalar or not item.value.quoted:
            continue
        line_start = normalized.rfind("\n", 0, item.start) + 1
        line_end = normalized.find("\n", item.end)
        line_end = len(normalized) if line_end < 0 else line_end
        if (
            normalized[line_start : item.start].strip(" \t")
            or normalized[item.end : line_end].strip(" \t")
        ):
            continue
        entries[item.name] = normalized[item.start : item.end]
        owned.append((line_start, line_end))
    remaining: list[str] = []
    position = 0
    for start, end in owned:
        remaining.append(normalized[position:start])
        position = end
    remaining.append(normalized[position:])
    other = [
        line.rstrip(" \t")
        for line in "".join(remaining).split("\n")
        if line.strip(" \t")
    ]
    lines = [*other, *(entries[tag] for tag in sorted(entries))]
    return "\n".join(lines) + ("\n" if lines else "")


def remove_country_tag(mod_root: Path, tag: str) -> Path | None:
    tag = require_country_tag(tag)
    path = mod_root / "common" / "country_tags" / "00_generated_tags.txt"
    if not path.exists():
        return None
    original = path.read_bytes()
    text = read_text(path)
    updated = remove_country_tag_entries(text, {tag})
    if updated == text:
        return None
    path.write_bytes(encode_text(updated, like=original))
    return path
