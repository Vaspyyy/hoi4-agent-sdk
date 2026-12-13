"""
State management - read, modify, and write HOI4 state files.

States live in history/states/*.txt. Each file defines one state with
an owner, cores, manpower, victory points, and province assignments.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from .map_editing import list_ints, patch_int_list_body
from .parser import PdxNode, parse_pdx, serialize_pdx
from .patching import (
    AssignmentSpan,
    block_bodies_equivalent,
    plain_values_equivalent,
    replace_assignment,
    set_block,
    top_level_assignments,
)
from .syntax import (
    Assignment,
    Block,
    parse,
    quote,
    require_entry,
    require_key,
    require_well_formed,
    unquote,
)
from .textio import encode_text, read_text
from .types import State


def _state_assignment(block: Block) -> Assignment | None:
    """Return the file's top-level ``state = { ... }`` statement."""

    for item in block.assignments("state"):
        if item.op == "=" and item.block is not None:
            return item
    return None


def _int_or_none(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def state_id_of(text: str) -> int | None:
    """Return the ``id`` of the state a state file defines, or ``None``.

    Only the ``id`` directly inside the top-level ``state`` block counts: an
    ``id`` in a comment or in a nested block does not identify the state.
    """

    state = _state_assignment(parse(text).root)
    if state is None or state.block is None:
        return None
    return _int_or_none(state.block.scalar("id"))


def _filename_state_id(path: Path) -> int | None:
    digits = ""
    for char in path.stem.lstrip():
        if not char.isdigit():
            break
        digits += char
    return int(digits) if digits else None


def _state_files(states: Path | Iterable[Path]) -> list[Path]:
    if not isinstance(states, Path):
        return list(states)
    return sorted(states.glob("*.txt")) if states.is_dir() else []


def find_state_file(states_dir: Path | Iterable[Path], state_id: int) -> Path | None:
    """Return the file in ``states_dir`` whose state block has ``id = state_id``.

    ``states_dir`` is a folder, or its state files sorted by name. Files whose
    name starts with the ID are checked first, but the file's own ``id``
    always decides, because file names are not authoritative.
    """

    paths = _state_files(states_dir)
    likely = [path for path in paths if _filename_state_id(path) == state_id]
    others = [path for path in paths if _filename_state_id(path) != state_id]
    for path in likely + others:
        if state_id_of(read_text(path)) == state_id:
            return path
    return None


def read_state(state_file: Path, text: str | None = None) -> State:
    txt = text if text is not None else read_text(state_file)
    state_assignment = _state_assignment(parse(txt).root)
    state_block = state_assignment.block if state_assignment is not None else None
    if state_block is None:
        return State(id=0, path=state_file, raw_text=txt)

    state_obj = State(
        id=_int_or_none(state_block.scalar("id")) or 0,
        path=state_file,
        raw_text=txt,
        source_path=state_file,
    )

    name = state_block.scalar("name")
    if name:
        state_obj.name = name

    category = state_block.scalar("state_category")
    if category:
        state_obj.state_category = category

    state_obj.impassable = state_block.scalar("impassable") == "yes"

    manpower = state_block.scalar("manpower")
    if manpower:
        state_obj.manpower = manpower

    factor = state_block.scalar("buildings_max_level_factor")
    if factor:
        state_obj.buildings_max_level_factor = factor

    local_supplies = state_block.scalar("local_supplies")
    if local_supplies:
        state_obj.local_supplies = local_supplies

    resources = state_block.block("resources")
    if resources is not None:
        for item in resources.assignments():
            value = item.scalar
            if value is not None:
                state_obj.resources[item.name] = _coerce_scalar(value)

    provinces = state_block.block("provinces")
    if provinces is not None:
        state_obj.provinces = [
            int(scalar.value) for scalar in provinces.values() if scalar.value.isdigit()
        ]

    history = state_block.block("history")
    if history is not None:
        state_obj.history = textwrap.dedent(history.body).strip()
        (
            state_obj.owner,
            state_obj.cores,
            state_obj.victory_points,
            state_obj.buildings,
            state_obj.is_demilitarized_zone,
        ) = _extract_history_fields(history)

    return state_obj


def _extract_history_fields(history: Block) -> tuple[str, list[str], str, str, bool]:
    # Buildings are legal in the history block, not at state scope, and
    # dated history blocks have their own: only the direct child counts.
    buildings_block = history.block("buildings")
    buildings = (
        textwrap.dedent(buildings_block.body).strip() if buildings_block is not None else ""
    )
    owner = history.scalar("owner") or ""
    # The game sets the zone with this effect in the history block (dated
    # blocks have their own). There is no key for it at state scope.
    is_zone = _history_sets_zone(history)
    cores = [item.scalar for item in history.assignments("add_core_of") if item.scalar]
    vp_parts: list[str] = []
    for item in history.assignments("victory_points"):
        block = item.block
        if block is not None:
            vp_parts.extend(scalar.value for scalar in block.values())
        elif item.scalar:
            vp_parts.append(item.scalar)
    victory_points = " ".join(vp_parts)
    return owner, cores, victory_points, buildings, is_zone


def parse_state_history_fields(
    history_text: str,
) -> tuple[str, list[str], str, str, bool]:
    """Return ``(owner, cores, victory_points, buildings, is_demilitarized_zone)`` from a history body."""

    block = parse(f"history = {{\n{history_text}\n}}").root.block("history")
    if block is None:
        return "", [], "", "", False
    return _extract_history_fields(block)


def _coerce_scalar(value: str) -> str | int | float:
    try:
        if "." in value:
            return float(value)
        return int(value)
    except ValueError:
        return value


# ── Source-preserving edits ─────────────────────────────────────────────
#
# Every edit below works on the text of one block body and replaces only the
# span that changed. New statements are inserted on their own line, indented
# like their siblings (or one step deeper than the line that opens the block),
# using the file's own indentation step.


_DATE_KEY_RE = re.compile(r"\d{1,4}\.\d{1,2}\.\d{1,2}(?:\.\d{1,2})?")


@dataclass(frozen=True)
class _Layout:
    """Indentation of one block: of the line that opens it, and one step."""

    outer: str
    unit: str

    @property
    def inner(self) -> str:
        return self.outer + self.unit


def _indent_unit(text: str) -> str:
    """Return the file's indentation step: a tab, or its smallest space indent."""

    smallest: int | None = None
    for line in text.split("\n"):
        if not line[:1].isspace() or not line.strip():
            continue
        if line[0] == "\t":
            return "\t"
        width = len(line) - len(line.lstrip(" "))
        if width and (smallest is None or width < smallest):
            smallest = width
    return " " * smallest if smallest else "\t"


def _own_line_indent(text: str, offset: int, *, file_start: bool = False) -> str | None:
    """Return the indentation before ``offset`` if nothing else precedes it on its line.

    In a block body the text before the first line break belongs to the line
    that opens the block, so it only counts when ``file_start`` is true.
    """

    line_start = text.rfind("\n", 0, offset) + 1
    if line_start == 0 and not file_start:
        return None
    prefix = text[line_start:offset]
    return prefix if not prefix.strip() else None


def _item_indent(body: str, layout: _Layout) -> str:
    """Return the indentation of statements inside a block body."""

    for item in parse(body).root.items:
        indent = _own_line_indent(body, item.start)
        if indent is not None:
            return indent
    return layout.inner


def _child_layout(body: str, item: Assignment | AssignmentSpan, layout: _Layout) -> _Layout:
    """Return the layout of a block that is a statement of ``body``."""

    indent = _own_line_indent(body, item.start)
    return _Layout(indent if indent is not None else _item_indent(body, layout), layout.unit)


def _continue_lines(statement: str, indent: str) -> str:
    lines = statement.split("\n")
    return lines[0] + "".join("\n" + (indent + line if line else "") for line in lines[1:])


def _render_block(key: str, body: str, unit: str) -> str:
    """Render ``key = { ... }`` relative to its own line's indentation."""

    cleaned = textwrap.dedent(body).strip()
    if not cleaned:
        return f"{key} = {{ }}"
    lines = "\n".join(unit + line.rstrip() if line.strip() else "" for line in cleaned.splitlines())
    return f"{key} = {{\n{lines}\n}}"


def _line_end_after(body: str, offset: int) -> int | None:
    line_end = body.find("\n", offset)
    return None if line_end < 0 else line_end


def _insert_statement(
    body: str,
    statement: str,
    layout: _Layout,
    *,
    after_keys: Sequence[str] = (),
    first: bool = False,
    before_dated: bool = False,
) -> str:
    """Insert ``statement`` into a block body on a line of its own.

    It goes after the last statement with the first of ``after_keys`` that is
    present, else before the first statement (``first``) or the first dated
    history block (``before_dated``), else at the end. A block that was empty
    or written on one line is spread over lines, so the result is always
    cleanly indented.
    """

    doc = parse(body)
    items = doc.root.items
    if not items and not body.strip():
        return "\n" + layout.inner + _continue_lines(statement, layout.inner) + "\n" + layout.outer
    if items and "\n" not in body:
        # ``history = { owner = X }``: one statement per line from now on.
        body = "".join("\n" + layout.inner + item.raw for item in items) + "\n" + layout.outer
        doc = parse(body)
        items = doc.root.items
    if items:
        inner = _item_indent(body, layout)
    else:
        inner = layout.inner
        for start, _ in doc.comments:
            comment_indent = _own_line_indent(body, start)
            if comment_indent is not None:
                inner = comment_indent
                break
    rendered = _continue_lines(statement, inner)
    for key in after_keys:
        anchors = [item for item in items if type(item) is Assignment and item.name == key]
        if not anchors:
            continue
        position = _line_end_after(body, anchors[-1].end)
        if position is not None:
            return body[:position] + "\n" + inner + rendered + body[position:]
        break
    targets: list[int] = []
    if first and items:
        targets.append(items[0].start)
    if before_dated:
        targets.extend(
            item.start
            for item in items
            if type(item) is Assignment and _DATE_KEY_RE.fullmatch(item.name)
        )
    for target in targets:
        if _own_line_indent(body, target) is not None:
            line_start = body.rfind("\n", 0, target) + 1
            return body[:line_start] + inner + rendered + "\n" + body[line_start:]
    content_end = len(body.rstrip(" \t\r\n"))
    line_end = content_end
    while line_end < len(body) and body[line_end] in " \t":
        line_end += 1
    if line_end < len(body) and body[line_end] in "\r\n":
        return body[:line_end] + "\n" + inner + rendered + body[line_end:]
    return body[:line_end] + "\n" + inner + rendered + "\n" + layout.outer


def _find_direct_assignment(
    text: str,
    key: str,
    *,
    block: bool | None = None,
) -> AssignmentSpan | None:
    for span in top_level_assignments(text):
        if span.key == key and (block is None or span.is_block is block):
            return span
    return None


def _assignment_body(text: str, span: AssignmentSpan | None) -> str:
    if span is None or span.body_start is None or span.body_end is None:
        return ""
    return text[span.body_start : span.body_end]


def _replace_body(text: str, span: AssignmentSpan, body: str) -> str:
    assert span.body_start is not None and span.body_end is not None
    return text[: span.body_start] + body + text[span.body_end :]


# State properties that hold text, not a number.
_TEXT_SCALARS = frozenset({"name", "state_category"})


def _scalar_text(value: str | int | float) -> str:
    """Spell a state property for script; numbers may be ``int`` or ``float``."""

    if isinstance(value, bool):
        raise TypeError(f"Expected a number or text, got {value!r}")
    if isinstance(value, float):
        # ``repr`` is the shortest exact spelling; avoid exponents like 1e-05.
        text = repr(value)
        if "e" in text or "E" in text:
            # Every digit of the number, however small it is.
            text = format(Decimal(text), "f")
            text = text if "." in text else text + ".0"
        return text
    # Text is taken as it is: a space at an end is part of the value.
    return str(value)


def _quote_like(existing: str, value: str) -> str:
    # ``value`` is plain model text: quotes are added when the file has them
    # or the text needs them (a space, a brace, a quote of its own).
    return quote(value, force=existing.startswith('"') and existing.endswith('"'))


def _set_direct_scalar(
    text: str,
    key: str,
    value: str | None,
    layout: _Layout,
    *,
    after_keys: Sequence[str] = (),
    first: bool = False,
    before_dated: bool = False,
) -> str:
    spans = [
        span for span in top_level_assignments(text) if span.key == key and not span.is_block
    ]
    if value is None:
        result = text
        for span in reversed(spans):
            result = replace_assignment(result, span, None)
        return result
    if spans:
        span = spans[0]
        existing = text[span.value_start : span.value_end]
        replacement = _quote_like(existing, value)
        if replacement == existing:
            return text
        return text[: span.value_start] + replacement + text[span.value_end :]
    return _insert_statement(
        text, f"{key} = {quote(value)}", layout,
        after_keys=after_keys, first=first, before_dated=before_dated,
    )


def _set_direct_block(
    text: str,
    key: str,
    body: str | None,
    layout: _Layout,
    *,
    after_keys: Sequence[str] = (),
    before_dated: bool = False,
) -> str:
    """Set the body of ``key = { ... }``.

    An existing block is edited statement by statement (``patching.set_block``),
    so its comments and unchanged statements keep their bytes. Raises
    :class:`~hoi4.syntax.ParseError` for a body with a stray or missing brace.
    """

    named = [span for span in top_level_assignments(text) if span.key == key]
    spans = [span for span in named if span.is_block]
    if body is None:
        result = text
        for span in reversed(spans):
            result = replace_assignment(result, span, None)
        return result
    cleaned = textwrap.dedent(body).strip()
    # A body with a stray or missing brace would change the script around it.
    require_well_formed(cleaned, f"the new body of '{key}'")
    if not spans:
        return _insert_statement(
            text, _render_block(key, body, layout.unit), layout,
            after_keys=after_keys, before_dated=before_dated,
        )
    span = spans[0]
    current = _assignment_body(text, span)
    if not cleaned:
        return text if not current.strip() else _replace_body(text, span, " ")
    if named[0] is span and span.tag is None:
        return set_block(text, key, cleaned)
    if block_bodies_equivalent(current, body):
        return text
    child = _child_layout(text, span, layout)
    lines = "".join(
        "\n" + (child.inner + line.rstrip() if line.strip() else "")
        for line in cleaned.splitlines()
    )
    return _replace_body(text, span, lines + "\n" + child.outer)


# A number as the game reads it (``5``, ``-5``, ``+5``, ``.5``, ``1e3``) or a
# script constant (``@capital_points``).
_VICTORY_POINT_NUMBER = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|@[A-Za-z_][A-Za-z0-9_]*"
)


def _victory_point_pairs(value: str) -> list[tuple[str, str]]:
    values = value.split()
    if len(values) % 2:
        raise ValueError("Victory points require province/value pairs")
    for item in values:
        # A province id and its points are numbers or script constants;
        # anything else (a brace, an operator) would not stay inside the
        # victory_points block.
        if not _VICTORY_POINT_NUMBER.fullmatch(item):
            raise ValueError(f"Victory points have to be numbers, found {item!r}")
    return list(zip(values[::2], values[1::2], strict=True))


def _victory_point_spans(text: str) -> list[AssignmentSpan]:
    return [span for span in top_level_assignments(text) if span.key == "victory_points"]


def _victory_point_block_values(text: str, span: AssignmentSpan) -> list[str]:
    if not span.is_block:
        return []
    return [scalar.value for scalar in parse(_assignment_body(text, span)).root.values()]


def _has_non_pair_victory_points(text: str) -> bool:
    return any(len(_victory_point_block_values(text, span)) != 2
               for span in _victory_point_spans(text))


def _optimal_span_alignment(
    span_count: int,
    target_count: int,
    weight: Callable[[int, int], int],
) -> list[tuple[int, int]]:
    """Return an order-preserving ``(span_index, target_index)`` matching of maximum weight."""

    dp: list[list[int]] = [[0] * (target_count + 1) for _ in range(span_count + 1)]
    for i in range(span_count - 1, -1, -1):
        for j in range(target_count - 1, -1, -1):
            best = max(dp[i + 1][j], dp[i][j + 1])
            score = weight(i, j)
            if score > 0 and score + dp[i + 1][j + 1] > best:
                best = score + dp[i + 1][j + 1]
            dp[i][j] = best
    matched: list[tuple[int, int]] = []
    i = 0
    j = 0
    while i < span_count and j < target_count:
        score = weight(i, j)
        if score > 0 and dp[i][j] == score + dp[i + 1][j + 1]:
            matched.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return matched


def _insert_before_span(
    text: str,
    span: AssignmentSpan,
    statements: Sequence[str],
    layout: _Layout,
) -> str:
    """Insert ``statements`` immediately before ``span``, keeping earlier offsets intact."""

    if not statements:
        return text
    indent = _own_line_indent(text, span.start)
    if indent is not None:
        line_start = text.rfind("\n", 0, span.start) + 1
        prefix = "".join(
            indent + _continue_lines(statement, indent) + "\n"
            for statement in statements
        )
        return text[:line_start] + prefix + text[line_start:]
    joined = "".join(statement + " " for statement in statements)
    return text[: span.start] + joined + text[span.start :]


def _set_victory_point_pairs(text: str, value: str, layout: _Layout) -> str:
    pairs = _victory_point_pairs(value)
    spans = _victory_point_spans(text)
    span_pairs: list[tuple[str, str] | None] = []
    for span in spans:
        vals = _victory_point_block_values(text, span)
        span_pairs.append((vals[0], vals[1]) if len(vals) == 2 else None)

    def _pair_weight(span_idx: int, pair_idx: int) -> int:
        existing = span_pairs[span_idx]
        if existing is None:
            return 0
        if existing == pairs[pair_idx]:
            return 2
        if existing[0] == pairs[pair_idx][0]:
            return 1
        return 0

    matched = _optimal_span_alignment(len(spans), len(pairs), _pair_weight)
    if not matched:
        result = text
        for span in reversed(spans):
            result = replace_assignment(result, span, None)
        for province, points in pairs:
            result = _insert_statement(
                result,
                f"victory_points = {{ {province} {points} }}",
                layout,
                after_keys=("victory_points",),
                before_dated=True,
            )
        return result

    match_by_span = {span_idx: (pos, pair_idx) for pos, (span_idx, pair_idx) in enumerate(matched)}
    before_match: list[list[tuple[str, str]]] = [[] for _ in matched]
    prev_pair = -1
    for pos, (_, pair_idx) in enumerate(matched):
        before_match[pos] = pairs[prev_pair + 1 : pair_idx]
        prev_pair = pair_idx
    after_all = pairs[prev_pair + 1 :]

    result = text
    for index in range(len(spans) - 1, -1, -1):
        span = spans[index]
        match = match_by_span.get(index)
        if match is None:
            result = replace_assignment(result, span, None)
            continue
        pos, pair_idx = match
        province, points = pairs[pair_idx]
        if span_pairs[index] != (province, points):
            assert span.body_start is not None and span.body_end is not None
            body_values = parse(result[span.body_start : span.body_end]).root.values()
            if len(body_values) == 2:
                pts_start = span.body_start + body_values[1].start
                pts_end = span.body_start + body_values[1].end
                result = result[:pts_start] + points + result[pts_end:]
            else:
                result = replace_assignment(
                    result, span, f"victory_points = {{ {province} {points} }}"
                )
        if before_match[pos]:
            result = _insert_before_span(
                result,
                span,
                [f"victory_points = {{ {p} {v} }}" for p, v in before_match[pos]],
                layout,
            )
    for province, points in after_all:
        result = _insert_statement(
            result,
            f"victory_points = {{ {province} {points} }}",
            layout,
            after_keys=("victory_points",),
            before_dated=True,
        )
    return result


def _set_repeated_scalars(
    text: str,
    key: str,
    values: Sequence[str],
    layout: _Layout,
    *,
    after_keys: Sequence[str] = (),
) -> str:
    spans = [
        span for span in top_level_assignments(text) if span.key == key and not span.is_block
    ]
    span_values = [unquote(text[span.value_start : span.value_end].strip()) for span in spans]

    def _scalar_weight(span_idx: int, value_idx: int) -> int:
        if span_values[span_idx] == values[value_idx]:
            return 2
        if span_values[span_idx].upper() == values[value_idx].upper():
            return 1
        return 0

    matched = _optimal_span_alignment(len(spans), len(values), _scalar_weight)
    if not matched:
        result = text
        for span in reversed(spans):
            result = replace_assignment(result, span, None)
        for value in values:
            result = _insert_statement(
                result,
                f"{key} = {quote(value)}",
                layout,
                after_keys=(key, *after_keys),
                before_dated=True,
            )
        return result

    match_by_span = {
        span_idx: (pos, value_idx) for pos, (span_idx, value_idx) in enumerate(matched)
    }
    before_match: list[list[str]] = [[] for _ in matched]
    prev_value = -1
    for pos, (_, value_idx) in enumerate(matched):
        before_match[pos] = list(values[prev_value + 1 : value_idx])
        prev_value = value_idx
    after_all = list(values[prev_value + 1 :])

    result = text
    for index in range(len(spans) - 1, -1, -1):
        span = spans[index]
        match = match_by_span.get(index)
        if match is None:
            result = replace_assignment(result, span, None)
            continue
        pos, value_idx = match
        target_value = values[value_idx]
        if span_values[index] != target_value:
            existing = result[span.value_start : span.value_end]
            replacement = _quote_like(existing, target_value)
            result = result[: span.value_start] + replacement + result[span.value_end :]
        if before_match[pos]:
            result = _insert_before_span(
                result,
                span,
                [f"{key} = {quote(v)}" for v in before_match[pos]],
                layout,
            )
    for value in after_all:
        result = _insert_statement(
            result,
            f"{key} = {quote(value)}",
            layout,
            after_keys=(key, *after_keys),
            before_dated=True,
        )
    return result


def _set_resources(
    text: str,
    original: dict[str, str | int | float],
    updated: dict[str, str | int | float],
    layout: _Layout,
) -> str:
    """Change only the resource lines that differ, inside the existing block."""

    span = _find_direct_assignment(text, "resources", block=True)
    if not updated:
        return _set_direct_block(text, "resources", None, layout)
    if span is None:
        return _set_direct_block(
            text, "resources", _render_resources(updated), layout,
            after_keys=("buildings_max_level_factor", "state_category", "manpower"),
        )
    body = _assignment_body(text, span)
    child = _child_layout(text, span, layout)
    for key in updated:
        require_key(key, "a resource name")
    for key in original:
        if key not in updated:
            body = _set_direct_scalar(body, key, None, child)
    for key, value in updated.items():
        # Both sides are plain model values: ``10`` and ``10.0`` are the same
        # number, ``"10"`` with quote characters is another value.
        if key not in original or not plain_values_equivalent(
            _scalar_text(original[key]), _scalar_text(value)
        ):
            body = _set_direct_scalar(body, key, _scalar_text(value), child)
    return _replace_body(text, span, body)


def _render_resources(resources: dict[str, str | int | float]) -> str:
    return "\n".join(
        require_entry(key, quote(_scalar_text(value)), f"the resource '{key}'")
        for key, value in resources.items()
    )


def _render_new_state(state: State) -> str:
    """Render a state that has no source text (or none with a state block)."""

    root = PdxNode()
    state_block = PdxNode(key="state")
    root.children.append(state_block)

    state_block.children.append(PdxNode(key="id", value=str(state.id)))

    if state.name:
        state_block.children.append(PdxNode(key="name", value=state.name))

    state_block.children.append(
        PdxNode(key="manpower", value=_scalar_text(state.manpower) or "0")
    )
    state_block.children.append(PdxNode(key="state_category", value=state.state_category))

    if state.impassable:
        state_block.children.append(PdxNode(key="impassable", value="yes"))

    factor = _scalar_text(state.buildings_max_level_factor)
    if factor and not plain_values_equivalent(factor, "1.0"):
        state_block.children.append(PdxNode(key="buildings_max_level_factor", value=factor))
    local_supplies = _scalar_text(state.local_supplies)
    if local_supplies:
        state_block.children.append(PdxNode(key="local_supplies", value=local_supplies))
    if state.resources:
        _replace_resources(state_block, state.resources)

    prov_block = PdxNode(key="provinces")
    for pid in state.provinces:
        prov_block.children.append(PdxNode(key=None, value=str(pid)))
    state_block.children.append(prov_block)

    # A body with a stray or missing brace would change the state around it.
    require_well_formed(state.history, "the history of a new state")
    require_well_formed(state.buildings, "the buildings of a new state")
    history = PdxNode(key="history")
    if state.history:
        parsed_history = parse_pdx(f"history = {{\n{state.history}\n}}")
        if parsed_history.children and parsed_history.children[0].is_block():
            history = parsed_history.children[0]
    if state.owner:
        history.set_value("owner", state.owner)
    if state.cores:
        history.remove("add_core_of")
        for core in state.cores:
            history.children.append(PdxNode(key="add_core_of", value=core))
    if state.victory_points:
        history.remove("victory_points")
        for province, points in _victory_point_pairs(state.victory_points):
            vp_block = PdxNode(key="victory_points", block=True)
            vp_block.children.extend([PdxNode(value=province), PdxNode(value=points)])
            history.children.append(vp_block)
    if state.buildings:
        _replace_block(history, "buildings", state.buildings)
    # A history that sets the zone itself is kept as written; the flag only
    # adds the effect where it is missing.
    if state.is_demilitarized_zone and not history_text_sets_zone(state.history):
        history.children.append(PdxNode(key="set_demilitarized_zone", value="yes"))
    state_block.children.append(history)

    return serialize_pdx(root)


def _patch_existing_state(state: State) -> str:
    original = read_state(state.path or Path("<memory-state>"), text=state.raw_text)
    raw = state.raw_text
    state_assignment = _state_assignment(parse(raw).root)
    if state_assignment is None or state_assignment.block is None:
        return _render_new_state(state)
    state_block = state_assignment.block
    state_body = state_block.body
    outer = _own_line_indent(raw, state_assignment.start, file_start=True)
    layout = _Layout(outer or "", _indent_unit(raw))

    scalar_fields = {
        "id": str(state.id),
        "name": state.name,
        "manpower": _scalar_text(state.manpower) or "0",
        "state_category": state.state_category,
        "local_supplies": _scalar_text(state.local_supplies),
        "buildings_max_level_factor": _scalar_text(state.buildings_max_level_factor),
    }
    original_scalars = {
        "id": str(original.id),
        "name": original.name,
        "manpower": _scalar_text(original.manpower) or "0",
        "state_category": original.state_category,
        "local_supplies": _scalar_text(original.local_supplies),
        "buildings_max_level_factor": _scalar_text(original.buildings_max_level_factor),
    }
    placement: dict[str, tuple[str, ...]] = {
        "id": (),
        "name": ("id",),
        "manpower": ("name", "id"),
        "state_category": ("manpower", "name", "id"),
    }
    for key, value in scalar_fields.items():
        # A number is compared by value: ``2000`` given for a file's
        # ``2000.0`` is no change. Text is compared as it is: a name with
        # quote characters or a space at its end is another name, and so is
        # ``001`` for ``1``.
        if value == original_scalars[key] or (
            key not in _TEXT_SCALARS
            and plain_values_equivalent(value, original_scalars[key])
        ):
            continue
        rendered_value: str | None = value
        if key in {"local_supplies", "buildings_max_level_factor"} and not value:
            rendered_value = None
        state_body = _set_direct_scalar(
            state_body, key, rendered_value, layout,
            after_keys=placement.get(key, ("state_category", "manpower")),
            first=key == "id",
        )

    if state.impassable != original.impassable:
        state_body = _set_direct_scalar(
            state_body, "impassable", "yes" if state.impassable else None, layout,
            after_keys=("state_category", "manpower"),
        )
    if state.resources != original.resources:
        state_body = _set_resources(state_body, original.resources, state.resources, layout)
    if state.provinces != original.provinces:
        state_body = _set_state_provinces(state_body, original.provinces, state.provinces, layout)

    history_replaced = state.history.strip() != original.history.strip()
    if history_replaced:
        state_body = _set_direct_block(state_body, "history", state.history, layout)

    history_span = _find_direct_assignment(state_body, "history", block=True)
    # Victory points are rewritten only when their value changed, or when the
    # caller passed them explicitly and the file combines several pairs in one
    # block. An edit of another field keeps the file's spelling.
    victory_points_changed = state.victory_points.split() != original.victory_points.split()
    rewrite_victory_points = victory_points_changed or (
        state._victory_points_requested
        and _has_non_pair_victory_points(_assignment_body(state_body, history_span))
    )
    history_changed = history_replaced or rewrite_victory_points or any(
        (
            state.owner != original.owner,
            state.cores != original.cores,
            state.buildings.strip() != original.buildings.strip(),
            state.is_demilitarized_zone != original.is_demilitarized_zone,
        )
    )
    if history_span is None and history_changed:
        state_body = _set_direct_block(state_body, "history", "", layout)
        history_span = _find_direct_assignment(state_body, "history", block=True)
    if history_span is not None:
        history_layout = _child_layout(state_body, history_span, layout)
        history_body = _assignment_body(state_body, history_span)
        if history_replaced or state.owner != original.owner:
            history_body = _set_direct_scalar(
                history_body, "owner", state.owner or None, history_layout, first=True,
            )
        if history_replaced or state.cores != original.cores:
            history_body = _set_repeated_scalars(
                history_body, "add_core_of", state.cores, history_layout, after_keys=("owner",),
            )
        if history_replaced or rewrite_victory_points:
            history_body = _set_victory_point_pairs(
                history_body, state.victory_points, history_layout,
            )
        if history_replaced or state.buildings.strip() != original.buildings.strip():
            history_body = _set_direct_block(
                history_body, "buildings", state.buildings or None, history_layout,
                before_dated=True,
            )
        # Compared with what the history says now (a replaced one included),
        # so a history that already agrees with the flag is left as written.
        history_block = parse(f"history = {{\n{history_body}\n}}").root.block("history")
        if history_block is not None and (
            _history_sets_zone(history_block) != state.is_demilitarized_zone
        ):
            if not state.is_demilitarized_zone:
                history_body = _clear_conditional_zone(history_body, history_layout)
            history_body = _set_direct_scalar(
                history_body,
                "set_demilitarized_zone",
                "yes" if state.is_demilitarized_zone else None,
                history_layout,
                after_keys=("victory_points", "add_core_of", "owner"),
            )
        state_body = _replace_body(state_body, history_span, history_body)

    if state_body == state_block.body:
        return raw
    return raw[: state_block.body_start] + state_body + raw[state_block.body_end :]


def _history_sets_zone(history: Block) -> bool:
    """Whether a state's history makes it a demilitarized zone at the start.

    The game sets the zone with ``set_demilitarized_zone = yes`` in the
    history block; some of its files put that inside
    ``if = { limit = { has_dlc = ... } }``. Dated blocks have their own.
    """

    return history.scalar("set_demilitarized_zone") == "yes" or any(
        item.block is not None and item.block.scalar("set_demilitarized_zone") == "yes"
        for item in history.assignments("if")
    )


def history_text_sets_zone(history: str) -> bool:
    """The same for the text inside ``history = { }``."""

    block = parse(f"history = {{\n{history}\n}}").root.block("history")
    return block is not None and _history_sets_zone(block)


def clear_history_zone(history: str) -> str:
    """Remove ``set_demilitarized_zone`` (direct or conditional) from a history body."""

    if not history.strip():
        return history
    layout = _Layout("", _indent_unit(history))
    cleared = _clear_conditional_zone(history, layout)
    cleared = _set_direct_scalar(cleared, "set_demilitarized_zone", None, layout)
    return textwrap.dedent(cleared).strip()


def _clear_conditional_zone(history_body: str, layout: _Layout) -> str:
    """Remove ``set_demilitarized_zone`` from the ``if`` blocks of a history body.

    An ``if`` that only held the effect (and its ``limit``) goes with it.
    """

    for span in reversed(list(top_level_assignments(history_body))):
        if span.key != "if" or not span.is_block or span.body_start is None or span.body_end is None:
            continue
        body = history_body[span.body_start : span.body_end]
        cleared = _set_direct_scalar(body, "set_demilitarized_zone", None, layout)
        if cleared == body:
            continue
        if all(item.key == "limit" for item in top_level_assignments(cleared)):
            history_body = replace_assignment(history_body, span, None)
        else:
            history_body = history_body[: span.body_start] + cleared + history_body[span.body_end :]
    return history_body


def _set_state_provinces(
    state_body: str,
    original: Sequence[int],
    updated: Sequence[int],
    layout: _Layout,
) -> str:
    """Remove/append province atoms in place; re-render only for reorders."""
    span = _find_direct_assignment(state_body, "provinces", block=True)
    if span is not None and span.body_start is not None and span.body_end is not None:
        body = state_body[span.body_start : span.body_end]
        if list_ints(body) == list(original):
            patched = patch_int_list_body(body, original, updated)
            if patched is not None:
                return state_body[: span.body_start] + patched + state_body[span.body_end :]
    return _set_direct_block(
        state_body,
        "provinces",
        " ".join(str(province) for province in updated),
        layout,
        before_dated=False,
        after_keys=("resources", "local_supplies", "buildings_max_level_factor", "state_category"),
    )


def _replace_block(block: PdxNode, key: str, body: str) -> None:
    parsed = parse_pdx(f"{key} = {{\n{body}\n}}")
    if not parsed.children:
        return
    new_node = parsed.children[0]
    for i, child in enumerate(block.children):
        if child.key == key:
            block.children[i] = new_node
            return
    block.children.append(new_node)


def _replace_resources(block: PdxNode, resources: dict[str, str | int | float]) -> None:
    if not resources:
        return
    node = PdxNode(key="resources")
    for key, value in resources.items():
        node.children.append(
            PdxNode(key=require_key(key, "a resource name"), value=str(value))
        )
    for i, child in enumerate(block.children):
        if child.key == "resources":
            block.children[i] = node
            return
    block.children.append(node)


def serialize_state(state: State) -> str:
    if state.raw_text:
        return _patch_existing_state(state)
    return _render_new_state(state)


def write_state(mod_root: Path, state: State) -> Path:
    states_dir = mod_root / "history" / "states"
    states_dir.mkdir(parents=True, exist_ok=True)

    if state.path:
        path = state.path
    else:
        existing = find_state_file(states_dir, state.id)
        path = existing or states_dir / f"{state.id} - {state.name or state.id}.txt"

    path.parent.mkdir(parents=True, exist_ok=True)
    content = serialize_state(state)
    _write_like_existing(path, content)
    state.raw_text = content
    return path


def _write_like_existing(path: Path, content: str) -> None:
    """Write ``content``, keeping an existing file's encoding and line endings."""

    original = path.read_bytes() if path.is_file() else None
    path.write_bytes(encode_text(content, like=original))


def patch_state_owner(state_text: str, tag: str, add_core: bool = True) -> str:
    state = read_state(Path("<memory-state>"), text=state_text)
    state.owner = tag
    if add_core and tag.upper() not in {core.upper() for core in state.cores}:
        state.cores.append(tag)
    return serialize_state(state)


def patch_state_history_owner_cores_text(
    text: str,
    *,
    owner: str | None = None,
    add_cores: list[str] | None = None,
    remove_cores: list[str] | None = None,
) -> str:
    """Patch only top-level owner/core assignments in the state's history block."""
    state = read_state(Path("<memory-state>"), text=text)
    removed = {tag.upper() for tag in (remove_cores or [])}
    state.cores = [core for core in state.cores if core.upper() not in removed]
    existing_cores = {core.upper() for core in state.cores}
    for core in add_cores or []:
        tag = core.upper()
        if tag not in existing_cores:
            state.cores.append(tag)
            existing_cores.add(tag)
    if owner is not None:
        state.owner = owner.upper()
    return serialize_state(state)


def state_index_header(text: str) -> tuple[int, str, str | None] | None:
    """``(id, name, owner)`` of a state file's text, or ``None`` without an id."""

    return state_header_of(parse(text).root)


def state_header_of(root: Block) -> tuple[int, str, str | None] | None:
    """``(id, name, owner)`` of a parsed state file, or ``None`` without an id."""

    state_assignment = _state_assignment(root)
    block = state_assignment.block if state_assignment is not None else None
    if block is None:
        return None
    sid = _int_or_none(block.scalar("id"))
    if sid is None:
        return None
    history = block.block("history")
    owner = history.scalar("owner") if history is not None else None
    return sid, block.scalar("name") or "", owner


def _state_index_entry(
    state_id: int,
    name: str,
    owner: str | None,
    path: Path,
) -> dict[str, Any]:
    """Build one raw ``build_state_index`` entry dictionary."""

    filename_name = _state_name_from_filename(path, state_id)
    return {
        "id": state_id,
        "name": name,
        "display_name": filename_name or name,
        "file_name": filename_name,
        "owner": owner or None,
        "path": str(path),
    }


def build_state_index(
    states_dir: Path | Iterable[Path],
    *,
    header: Callable[[Path], tuple[int, str, str | None] | None] | None = None,
) -> list[dict[str, Any]]:
    """Return one entry per state file, identified by the file's own ``id``.

    ``states_dir`` is a folder, or its state files sorted by name. ``header``
    reads ``(id, name, owner)`` of one file (as :func:`state_index_header`
    does); pass one that remembers its answers.
    """

    out: list[dict[str, Any]] = []
    for f in _state_files(states_dir):
        found = header(f) if header is not None else state_index_header(read_text(f))
        if found is None:
            continue
        sid, name, owner = found
        out.append(_state_index_entry(sid, name, owner, f))
    return out


def _state_name_from_filename(path: Path, state_id: int) -> str:
    """The file name without its leading state id and separators.

    Works like ``re.sub(rf"^\\s*{state_id}\\s*[-_\\s]*", "", stem).strip()``
    without building a pattern per state.
    """

    stem = path.stem
    text = stem.lstrip()
    prefix = str(state_id)
    if not text.startswith(prefix):
        return stem.strip()
    rest = text[len(prefix) :]
    index = 0
    while index < len(rest) and (rest[index].isspace() or rest[index] in "-_"):
        index += 1
    return rest[index:].strip()
