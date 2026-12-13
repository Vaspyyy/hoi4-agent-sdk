"""HOI4 bookmark models and lossless file editing.

Bookmark files frequently repeat the same country tag for different DLC
variants.  Countries are therefore represented as an ordered list and never a
dictionary keyed by tag.
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .patching import (
    AssignmentSpan,
    append_assignment,
    assignment_spans,
    replace_assignment,
    replace_assignment_body,
    scalar_values_equivalent,
    set_block,
    set_scalar,
    top_level_assignments,
)
from .script import pdx_string, pdx_value
from .syntax import Scalar, as_scalar, parse, quote, unquote
from .textio import read_text

_COUNTRY_TAG = re.compile(r"^[A-Z0-9]{3}$")
BOOKMARK_OTHER_COUNTRY = "---"
DEFAULT_BOOKMARK_EFFECT = "randomize_weather = 22345"


@dataclass
class BookmarkCountry:
    """One selectable country of a bookmark, with the text and lists shown for it.

    ``history`` and ``ideology`` are localisation keys; ``available`` is a
    trigger body; ``ideas`` and ``focuses`` are the ids shown on the
    selection screen. ``minor`` puts the country in the row of minor
    countries (``minor = yes``) instead of among the major powers. The last
    three fields are bookkeeping.
    """

    tag: str
    history: str = ""
    ideology: str = ""
    available: str = ""
    required_dlc: list[str] = field(default_factory=list)
    ideas: list[str] = field(default_factory=list)
    focuses: list[str] = field(default_factory=list)
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set)
    source_index: int | None = None
    minor: bool = False


@dataclass
class Bookmark:
    """A start date of the game's start screen and the countries it offers.

    ``name`` and ``description`` are localisation keys; ``date`` uses
    HOI4's ``year.month.day.hour`` format; ``filters`` and ``effect`` are
    block bodies. The last three fields are bookkeeping.
    """

    name: str
    description: str = ""
    date: str = "1936.1.1.12"
    picture: str = "GFX_select_date_1936"
    default_country: str = ""
    default: bool | None = None
    filters: str = ""
    effect: str = DEFAULT_BOOKMARK_EFFECT
    countries: list[BookmarkCountry] = field(default_factory=list)
    path: Path | None = None
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set)
    source_index: int | None = None


def _block_body(text: str, span: AssignmentSpan) -> str:
    assert span.body_start is not None and span.body_end is not None
    return text[span.body_start : span.body_end]


def _container_spans(text: str) -> list[AssignmentSpan]:
    """Return every top-level ``bookmarks = { ... }`` block, in source order."""

    return [
        span
        for span in top_level_assignments(text)
        if span.key == "bookmarks"
        and span.is_block
        and span.tag is None
        and span.body_start is not None
    ]


def _bookmark_spans(container_body: str) -> list[AssignmentSpan]:
    return [
        span
        for span in top_level_assignments(container_body)
        if span.key == "bookmark" and span.is_block and span.body_start is not None
    ]


def load_bookmarks_file(path: Path, *, text: str | None = None) -> list[Bookmark]:
    """Load every ``bookmark`` of every top-level ``bookmarks`` block.

    ``source_index`` counts bookmarks across all ``bookmarks`` blocks of the
    file, in source order. ``text`` is the file's content when the caller has
    read it.
    """

    if text is None:
        text = read_text(path)
    result: list[Bookmark] = []
    for container in _container_spans(text):
        container_body = _block_body(text, container)
        for span in _bookmark_spans(container_body):
            body = _block_body(container_body, span)
            result.append(_parse_bookmark(body, path, len(result)))
    return result


def _parse_bookmark(body: str, path: Path, source_index: int) -> Bookmark:
    scalars: dict[str, str] = {}
    filters = ""
    effect = ""
    countries: list[BookmarkCountry] = []
    country_index = 0
    for span in top_level_assignments(body):
        if not span.is_block:
            scalars[span.key] = _unquote(body[span.value_start : span.value_end])
            continue
        if span.body_start is None or span.body_end is None:
            continue
        child_body = body[span.body_start : span.body_end]
        if span.key == "filters":
            filters = child_body
        elif span.key == "effect":
            effect = child_body
        elif is_bookmark_country_key(span.key):
            countries.append(_parse_country(span.key, child_body, country_index))
            country_index += 1
    default_raw = scalars.get("default")
    return Bookmark(
        name=scalars.get("name", ""),
        description=scalars.get("desc", ""),
        date=scalars.get("date", "1936.1.1.12"),
        picture=scalars.get("picture", "GFX_select_date_1936"),
        default_country=scalars.get("default_country", ""),
        default=None if default_raw is None else default_raw.lower() == "yes",
        filters=filters,
        effect=effect,
        countries=countries,
        path=path,
        raw_block=body,
        source_index=source_index,
    )


def _parse_country(tag: str, body: str, source_index: int) -> BookmarkCountry:
    scalars: dict[str, str] = {}
    blocks: dict[str, str] = {}
    required_dlc: list[str] = []
    for span in top_level_assignments(body):
        if span.is_block and span.body_start is not None and span.body_end is not None:
            child_body = body[span.body_start : span.body_end]
            if span.key == "required_dlc":
                required_dlc.extend(_bare_tokens(child_body))
            else:
                blocks[span.key] = child_body
        elif not span.is_block:
            value = _unquote(body[span.value_start : span.value_end])
            if span.key == "required_dlc":
                required_dlc.append(value)
            else:
                scalars[span.key] = value
    return BookmarkCountry(
        tag=tag,
        history=scalars.get("history", ""),
        ideology=scalars.get("ideology", ""),
        available=blocks.get("available", ""),
        required_dlc=required_dlc,
        ideas=_bare_tokens(blocks.get("ideas", "")),
        focuses=_bare_tokens(blocks.get("focuses", "")),
        raw_block=body,
        source_index=source_index,
        minor=scalars.get("minor", "") == "yes",
    )


def _same_as_source(value: object, source_value: object, present: bool) -> bool:
    """Whether writing ``value`` would only spell out what the source already says.

    Such a field is left alone, so setting a field to its current value (an
    empty ``ideas = { }`` included) changes no bytes. A value that only
    matches the reader's default for a missing key is still written.
    """

    return value == source_value and (present or not value)


_COUNTRY_FIELDS = frozenset(
    {
        "history",
        "ideology",
        "available",
        "required_dlc",
        "ideas",
        "focuses",
        "minor",
    }
)


def _set_last_scalar(text: str, key: str, value: str | None) -> str:
    """Update the effective last scalar assignment for ``key``, or remove all when ``None``."""

    spans = assignment_spans(text, key)
    if value is None or len(spans) <= 1:
        return set_scalar(text, key, value)
    scalar_spans = [span for span in spans if not span.is_block]
    if not scalar_spans:
        return set_scalar(text, key, value)
    last = scalar_spans[-1]
    rendered = as_scalar(value)
    current = text[last.value_start : last.value_end]
    if scalar_values_equivalent(current, rendered):
        return text
    return text[: last.value_start] + rendered + text[last.value_end :]


def _set_last_block(text: str, key: str, body: str | None) -> str:
    """Update the effective last block assignment for ``key``, or remove all when ``None``."""

    spans = assignment_spans(text, key)
    if body is None or len(spans) <= 1:
        return set_block(text, key, body)
    block_spans = [span for span in spans if span.is_block]
    if not block_spans:
        return set_block(text, key, body)
    last = block_spans[-1]
    line_start = text.rfind("\n", 0, last.start) + 1
    split_at = line_start if not text[line_start : last.start].strip() else last.start
    tail = text[split_at:]
    patched_tail = set_block(tail, key, body)
    if "\r\n" in text and "\r\n" not in tail and "\n" in patched_tail:
        patched_tail = patched_tail.replace("\r\n", "\n").replace("\n", "\r\n")
    return text[:split_at] + patched_tail


def _set_required_dlc(body: str, rendered: str | None) -> str:
    """Reconcile all ``required_dlc`` assignments so reload matches the model list."""

    if rendered is None:
        return set_block(body, "required_dlc", None)
    spans = assignment_spans(body, "required_dlc")
    for span in reversed(spans[:-1]):
        body = replace_assignment(body, span, None)
    return set_block(body, "required_dlc", rendered)


def serialize_bookmark_country(country: BookmarkCountry, indent: int = 0) -> str:
    if country.raw_block:
        body = _patch_country_body(country.raw_block, country, sync_all=True)
    else:
        body = _patch_country_body("", country, all_fields=True)
    return _wrap_block(pdx_string(country.tag), body, indent)


def _patch_country_body(
    body: str,
    country: BookmarkCountry,
    *,
    all_fields: bool = False,
    sync_all: bool = False,
) -> str:
    fields = set(_COUNTRY_FIELDS) if (all_fields or sync_all) else country.touched_fields
    if not all_fields and body:
        source = _parse_country(country.tag, body, 0)
        present = {span.key for span in top_level_assignments(body)}
        fields = {
            name
            for name in fields
            if not _same_as_source(
                getattr(country, name), getattr(source, name), name in present
            )
        }
    for field_name in sorted(fields):
        if field_name == "history":
            value = getattr(country, field_name)
            body = _set_last_scalar(body, field_name, pdx_string(value) if value else None)
        elif field_name == "required_dlc":
            values = normalize_required_dlc(country.required_dlc)
            rendered = " ".join(pdx_string(value) for value in values)
            body = _set_required_dlc(body, rendered or None)
        elif field_name == "ideology":
            body = _set_last_scalar(
                body, field_name, pdx_value(country.ideology) if country.ideology else None
            )
        elif field_name == "minor":
            body = _set_last_scalar(body, field_name, "yes" if country.minor else None)
        elif field_name == "available":
            body = _set_last_block(body, field_name, country.available or None)
        elif field_name in {"ideas", "focuses"}:
            values = getattr(country, field_name)
            body = _set_last_block(
                body, field_name, " ".join(quote(value) for value in values) or None
            )
        else:
            raise ValueError(f"Unknown bookmark country field: {field_name}")
    return body


def serialize_bookmark(bookmark: Bookmark, indent: int = 0) -> str:
    body = _patch_bookmark_body(bookmark.raw_block, bookmark)
    if not bookmark.raw_block:
        body = _patch_bookmark_body("", bookmark, all_fields=True)
    return _wrap_block("bookmark", body, indent)


def _patch_bookmark_body(
    body: str,
    bookmark: Bookmark,
    *,
    all_fields: bool = False,
) -> str:
    fields = {
        "name",
        "description",
        "date",
        "picture",
        "default_country",
        "default",
        "filters",
        "effect",
    } if all_fields else bookmark.touched_fields
    scalar_keys = {
        "name": "name",
        "description": "desc",
        "date": "date",
        "picture": "picture",
        "default_country": "default_country",
    }
    if not all_fields and body:
        source = _parse_bookmark(body, bookmark.path or Path(), 0)
        present = {span.key for span in top_level_assignments(body)}
        fields = {
            name
            for name in fields
            if not _same_as_source(
                getattr(bookmark, name),
                getattr(source, name),
                scalar_keys.get(name, name) in present,
            )
        }
    for field_name in sorted(fields):
        if field_name in scalar_keys:
            value = getattr(bookmark, field_name)
            body = _set_last_scalar(
                body, scalar_keys[field_name], pdx_value(value) if value else None
            )
        elif field_name == "default":
            value = None if bookmark.default is None else ("yes" if bookmark.default else "no")
            body = _set_last_scalar(body, "default", value)
        elif field_name == "filters":
            body = _set_last_block(body, "filters", bookmark.filters or None)
        elif field_name in ("effect", "countries"):
            # Effect blocks conventionally follow the country entries. Handle
            # this after country patching so a new bookmark matches that shape.
            # The country entries are patched below, whatever was touched.
            continue
        else:
            raise ValueError(f"Unknown bookmark field: {field_name}")
    body = _patch_bookmark_countries(body, bookmark.countries)
    if "effect" in fields:
        body = _set_last_block(body, "effect", bookmark.effect or None)
    return body


def _patch_bookmark_countries(body: str, countries: list[BookmarkCountry]) -> str:
    remaining = list(countries)
    spans = top_level_assignments(body)
    country_spans = [
        (country_index, span)
        for country_index, span in enumerate(
            span
            for span in spans
            if span.is_block
            and span.body_start is not None
            and span.body_end is not None
            and is_bookmark_country_key(span.key)
        )
    ]
    for source_index, span in reversed(country_spans):
        match_index = next(
            (
                i
                for i, country in enumerate(remaining)
                if country.source_index == source_index and country.tag == span.key
            ),
            None,
        )
        # Loaded entries belong to one source occurrence. New entries have no
        # source index and are appended below, even when their tag already exists.
        if match_index is None:
            body = replace_assignment(body, span, None)
            continue
        country = remaining.pop(match_index)
        if country.raw_block and not country.touched_fields:
            continue
        patched = _patch_country_body(country.raw_block, country)
        if country.raw_block:
            body = replace_assignment_body(body, span, patched)
        else:
            body = replace_assignment(body, span, serialize_bookmark_country(country, 0))
    for country in remaining:
        body = append_assignment(body, serialize_bookmark_country(country, 0))
    return body


def serialize_bookmarks_file(bookmarks: list[Bookmark], *, original: str = "") -> str:
    if not original:
        body = "\n".join(serialize_bookmark(bookmark, 0) for bookmark in bookmarks)
        return _wrap_block("bookmarks", body, 0) + "\n"
    containers = _container_spans(original)
    if not containers:
        body = "\n".join(serialize_bookmark(bookmark, 0) for bookmark in bookmarks)
        return append_assignment(original, _wrap_block("bookmarks", body, 0))
    remaining = list(bookmarks)
    patched: list[tuple[AssignmentSpan, str]] = []
    first_index = 0
    for container_number, container in enumerate(containers):
        body = _block_body(original, container)
        spans = _bookmark_spans(body)
        body = _patch_bookmark_container(body, spans, first_index, remaining)
        first_index += len(spans)
        if container_number == len(containers) - 1:
            # New bookmarks go to the end of the last ``bookmarks`` block.
            for bookmark in remaining:
                body = append_assignment(body, serialize_bookmark(bookmark, 0))
        patched.append((container, body))
    text = original
    for container, body in reversed(patched):
        text = replace_assignment_body(text, container, body)
    return text


def _patch_bookmark_container(
    body: str,
    spans: list[AssignmentSpan],
    first_index: int,
    remaining: list[Bookmark],
) -> str:
    """Patch the bookmarks of one container body; matched ones leave ``remaining``."""

    for offset, span in reversed(list(enumerate(spans))):
        source_index = first_index + offset
        match_index = next(
            (i for i, bookmark in enumerate(remaining) if bookmark.source_index == source_index),
            None,
        )
        if match_index is None:
            body = replace_assignment(body, span, None)
            continue
        bookmark = remaining.pop(match_index)
        # Reconcile countries even when no surviving field was touched: the
        # list may have lost entries (including its final country). Untouched
        # country blocks are retained verbatim by the patcher.
        body = replace_assignment_body(
            body, span, _patch_bookmark_body(bookmark.raw_block, bookmark)
        )
    return body


def patch_bookmark_dates_defines(
    original: str,
    *,
    start_date: str,
    end_date: str,
) -> str:
    """Patch literal Lua date overrides, preserving comments and other source text.

    Computed assignments to either target are rejected rather than changed
    partially. Every active literal assignment is updated, including later
    assignments that would otherwise override an earlier edit.
    """

    tokens = _lua_tokens(original)
    replacements: list[tuple[int, int, str]] = []
    found: set[str] = set()
    dates = {"START_DATE": start_date, "END_DATE": end_date}
    for index in range(len(tokens) - 5):
        prefix = tokens[index : index + 6]
        if [token[1] for token in prefix[:4]] != ["NDefines", ".", "NGame", "."]:
            continue
        key = prefix[4][1]
        if key not in dates or prefix[5][1] != "=":
            continue
        if index and tokens[index - 1][1] in {".", ":"}:
            continue
        rhs = tokens[index + 6] if index + 6 < len(tokens) else None
        if rhs is None or rhs[0] != "string":
            raise ValueError(f"Unsupported Lua expression for NDefines.NGame.{key}")
        following = tokens[index + 7] if index + 7 < len(tokens) else None
        if following is not None:
            between = original[rhs[3] : following[2]]
            if following[1] in _LUA_BINARY_OPERATOR_STARTS or (
                "\n" not in between and "\r" not in between and following[1] != ";"
            ):
                raise ValueError(f"Unsupported Lua expression for NDefines.NGame.{key}")
        found.add(key)
        replacements.append((rhs[2], rhs[3], pdx_string(dates[key])))

    result = original
    for start, end, value in reversed(replacements):
        result = result[:start] + value + result[end:]
    if "\r\n" in original:
        newline = "\r\n"
    elif "\r" in original and "\n" not in original:
        newline = "\r"
    else:
        newline = "\n"
    for key, value in dates.items():
        if key not in found:
            if result and not result.endswith(("\n", "\r")):
                result += newline
            result += f"NDefines.NGame.{key} = {pdx_string(value)}{newline}"
    return result


# Tokens that continue an expression after a string literal. Comparison and
# bitwise operators are listed by their first character because the tokenizer
# emits them one symbol at a time (``==`` becomes ``=`` ``=``).
_LUA_BINARY_OPERATOR_STARTS = frozenset(
    {"..", "+", "-", "*", "/", "%", "^", "and", "or", "=", "~", "<", ">", "&", "|"}
)


def _lua_tokens(source: str) -> list[tuple[str, str, int, int]]:
    """Return Lua code tokens while skipping comments and opaque string bodies."""

    tokens: list[tuple[str, str, int, int]] = []
    index = 0
    while index < len(source):
        start = index
        char = source[index]
        if char.isspace():
            index += 1
            continue
        if source.startswith("--", index):
            index += 2
            opener = re.match(r"\[(=*)\[", source[index:])
            if opener is not None:
                closing = "]" + opener.group(1) + "]"
                end = source.find(closing, index + len(opener.group(0)))
                index = len(source) if end < 0 else end + len(closing)
            else:
                line_end = re.compile(r"[\r\n]").search(source, index)
                index = len(source) if line_end is None else line_end.start()
            continue
        if char in {'"', "'"}:
            index += 1
            while index < len(source):
                if source[index] == "\\":
                    index += 2
                elif source[index] == char:
                    index += 1
                    break
                else:
                    index += 1
            tokens.append(("string", source[start:index], start, index))
            continue
        if char == "[":
            opener = re.match(r"\[(=*)\[", source[index:])
            if opener is not None:
                closing = "]" + opener.group(1) + "]"
                end = source.find(closing, index + len(opener.group(0)))
                index = len(source) if end < 0 else end + len(closing)
                tokens.append(("long_string", source[start:index], start, index))
                continue
        if char.isalpha() or char == "_":
            index += 1
            while index < len(source) and (source[index].isalnum() or source[index] == "_"):
                index += 1
            tokens.append(("identifier", source[start:index], start, index))
            continue
        index += 2 if source.startswith("..", index) else 1
        tokens.append(("symbol", source[start:index], start, index))
    return tokens


def require_bookmark_date(value: str, *, label: str = "bookmark date") -> str:
    """Validate and return a HOI4 date in ``YYYY.M.D[.H]`` form."""

    text = str(value)
    parts = text.split(".")
    if len(parts) not in {3, 4} or not all(part.isascii() and part.isdigit() for part in parts):
        raise ValueError(f"Invalid {label} {value!r}; expected YYYY.M.D or YYYY.M.D.H")
    year, month, day = (int(part) for part in parts[:3])
    hour = int(parts[3]) if len(parts) == 4 else 0
    if year < 1 or not 1 <= month <= 12 or not 1 <= day <= 31 or not 0 <= hour <= 23:
        raise ValueError(f"Invalid {label} {value!r}")
    return text


def _bare_tokens(body: str) -> list[str]:
    """Return the scalars of a list block body such as ``"DLC A" DLC_B``."""

    if not body:
        return []
    return [item.value for item in parse(body).root.items if type(item) is Scalar]


def is_bookmark_country_key(value: str) -> bool:
    """Return whether ``value`` is a country tag or vanilla's ``---`` separator."""

    return value == BOOKMARK_OTHER_COUNTRY or _COUNTRY_TAG.fullmatch(value) is not None


def require_bookmark_country_key(value: str) -> str:
    """Normalize a bookmark country key while retaining the ``---`` pseudo-country."""

    normalized = str(value).upper()
    if not is_bookmark_country_key(normalized):
        raise ValueError(
            f"Invalid bookmark country key {value!r}; expected a 3-character tag or '---'"
        )
    return normalized


def normalize_required_dlc(values: Iterable[str] | str | None) -> list[str]:
    """Validate and copy a bookmark country's ordered DLC requirement list."""

    if values is None:
        return []
    selected = (values,) if isinstance(values, str) else values
    result: list[str] = []
    for value in selected:
        text = str(value)
        if not text:
            continue
        if any(character in text for character in "\r\n\x00"):
            raise ValueError(f"Invalid required DLC name: {value!r}")
        result.append(text)
    return result


def _unquote(value: str) -> str:
    return unquote(value.strip())


def _wrap_block(key: str, body: str, indent: int) -> str:
    prefix = "\t" * indent
    clean = textwrap.dedent(body).strip("\r\n")
    if not clean.strip():
        return f"{prefix}{key} = {{ }}"
    lines = clean.splitlines()
    if len(lines) == 1:
        lines = [lines[0].strip()]
    elif (
        not body.startswith(("\n", "\r"))
        and lines[0][:1] == " "
        and any(line and not line[0].isspace() for line in lines[1:])
    ):
        lines[0] = lines[0].lstrip(" ")
    inner = "\n".join(prefix + "\t" + line if line else "" for line in lines)
    return f"{prefix}{key} = {{\n{inner}\n{prefix}}}"
