"""
Focus Tree System

Read, modify, and write HOI4 national focus trees.

A focus file holds ``focus_tree = { ... }`` blocks and top-level
``shared_focus = { ... }`` / ``joint_focus = { ... }`` (and bare ``focus``)
blocks. Each tree becomes a :class:`FocusTree`; the top-level blocks of a file
are collected in one container tree with ``kind == "file"`` whose ID is the file
name without extension.

Everything is read from :mod:`hoi4.syntax` tree queries. Writing patches the
original text: a changed field replaces only its own span, so comments, keys
the model does not know and the spelling of unchanged values stay as they were.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Hashable, Sequence
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from pathlib import Path
from typing import TypeVar

from .patching import (
    AssignmentSpan,
    append_assignment,
    assignment_spans,
    dedent_block_body,
    replace_assignment,
    replace_assignment_body,
    set_block,
    set_scalar,
)
from .syntax import Assignment, Block, Document, parse, quote, require_well_formed, unquote
from .textio import read_text
from .types import Focus, FocusTree

#: Keys of focus blocks that may stand at the top level of a focus file.
FOCUS_KINDS = ("focus", "shared_focus", "joint_focus")

_T = TypeVar("_T")

DEFAULT_ICON = "GFX_goal_generic_construct_civilian"
_DEFAULTS = {"x": 0, "y": 0, "cost": 10}
_FLAG_KEYS = (
    "cancel_if_invalid",
    "continue_if_invalid",
    "available_if_capitulated",
    "dynamic",
)
_BLOCK_FIELDS = (
    "available",
    "bypass",
    "bypass_effect",
    "cancel",
    "cancel_effect",
    "select_effect",
    "completion_reward",
    "complete_tooltip",
    "allow_branch",
    "ai_will_do",
)


# ── loading ──────────────────────────────────────────────────────


def load_focus_tree(
    path: Path, text: str | None = None, *, tree_id: str | None = None
) -> FocusTree | None:
    """Return the first tree of a file, or the one with ``tree_id``."""

    trees = load_focus_trees(path, text=text)
    if tree_id is not None:
        return next((tree for tree in trees if tree.id == tree_id), None)
    return trees[0] if trees else None


def load_focus_trees(
    path: Path, text: str | None = None, *, document: Document | None = None
) -> list[FocusTree]:
    """Return the ``focus_tree`` blocks of a file, then its top-level focus container.

    ``document`` is the file already parsed (from ``text``, if given).
    """

    if document is None:
        document = parse(text if text is not None else read_text(path))
    root = document.root
    constants = _file_constants(root)
    trees = [
        _parse_tree(item.block, tree_id, path, constants)
        for item, tree_id in _tree_items(root, path.stem)
        if item.block is not None
    ]
    loose: list[Focus] = []
    for item in _top_level_blocks(root):
        block = item.block
        if block is not None and item.name in FOCUS_KINDS:
            focus = _parse_focus(block, constants, kind=item.name)
            if focus is not None:
                loose.append(focus)
    if loose:
        trees.append(FocusTree(id=path.stem, focuses=loose, path=path, kind="file"))
    return trees


def _top_level_blocks(root: Block) -> list[Assignment]:
    """The ``key = { ... }`` statements at the top level of a file."""

    return [item for item in root.assignments() if item.block is not None and item.op == "="]


def _tree_items(root: Block, stem: str) -> list[tuple[Assignment, str]]:
    """Each ``focus_tree`` block of a file with the ID the SDK knows it by.

    A tree with its own ``id`` uses that. A tree without one gets a stand-in
    made from the file name: ``stem`` for the first, then ``stem_2``,
    ``stem_3`` and so on, skipping any ID already used in the same file. The
    file's container of top-level focus blocks also uses ``stem``, so an
    unnamed tree does not take it when the file has such blocks. Loading and
    saving both call this on the same original text, so they always agree on
    which source block a tree is.
    """

    blocks = _top_level_blocks(root)
    trees = [item for item in blocks if item.name == "focus_tree"]
    taken = {tree_id for item in trees if (tree_id := _block_id(item))}
    if any(item.name in FOCUS_KINDS and _block_id(item) for item in blocks):
        taken.add(stem)
    result: list[tuple[Assignment, str]] = []
    for item in trees:
        tree_id = _block_id(item)
        if not tree_id:
            tree_id, number = stem, 1
            while tree_id in taken:
                number += 1
                tree_id = f"{stem}_{number}"
            taken.add(tree_id)
        result.append((item, tree_id))
    return result


def _block_id(item: Assignment) -> str | None:
    block = item.block
    return block.scalar("id") if block is not None else None


def _file_constants(root: Block) -> dict[str, str]:
    """Scripted constants such as ``@cost_tier_1 = 5`` defined at the top of a file."""

    constants: dict[str, str] = {}
    for item in root.assignments():
        value = item.scalar
        if item.name.startswith("@") and value is not None:
            constants.setdefault(item.name, value)
    return constants


def _parse_tree(
    block: Block, tree_id: str, path: Path, constants: dict[str, str]
) -> FocusTree:
    tree = FocusTree(
        id=tree_id,
        country_tag=_country_tag(block),
        focuses=_focuses_in(block, constants),
        path=path.resolve(),
        raw_block=block.body.strip(),
    )
    _read_tree_fields(tree, block)
    return tree


def _read_tree_fields(tree: FocusTree, block: Block) -> None:
    """Fill the tree-level fields that can be edited after loading."""

    tree.default = _bool(block.scalar("default"))
    tree.reset_on_civilwar = _bool(block.scalar("reset_on_civilwar"))
    position = block.block("continuous_focus_position")
    tree.continuous_focus_position = dedent_block_body(position.body) if position else ""
    initial_pos = block.block("initial_show_position")
    tree.initial_show_position = dedent_block_body(initial_pos.body) if initial_pos else ""
    tree.shared_focuses = _scalars(block, "shared_focus")


def _country_tag(tree_block: Block) -> str:
    """The first ``tag``/``original_tag`` in the tree's ``country`` selector."""

    selector = tree_block.block("country")
    if selector is None:
        return ""
    found = [
        (item.start, item.scalar)
        for item, _ in selector.walk()
        if item.name in ("tag", "original_tag")
        and item.scalar is not None
        and len(item.scalar) == 3
        and item.scalar.isalnum()
        and item.scalar.isupper()
    ]
    return min(found)[1] if found else ""


def _focuses_in(block: Block, constants: dict[str, str]) -> list[Focus]:
    focuses: list[Focus] = []
    for item in block.assignments("focus"):
        body = item.block
        if body is None:
            continue
        focus = _parse_focus(body, constants)
        if focus is not None:
            focuses.append(focus)
    return focuses


def _parse_focus(block: Block, constants: dict[str, str], *, kind: str = "focus") -> Focus | None:
    focus_id = block.scalar("id")
    if not focus_id:
        return None
    icon_blocks: list[str] = []
    for item in block.assignments("icon"):
        icon_body = item.block
        if icon_body is not None:
            icon_blocks.append(dedent_block_body(icon_body.body))
    offsets: list[str] = []
    for item in block.assignments("offset"):
        offset_body = item.block
        if offset_body is not None:
            offsets.append(dedent_block_body(offset_body.body))
    focus = Focus(
        id=focus_id,
        x=int(_number(block, "x", constants)),
        y=int(_number(block, "y", constants)),
        cost=_number(block, "cost", constants),
        prerequisites=_ref_groups(block, "prerequisite"),
        mutually_exclusive=_ref_groups(block, "mutually_exclusive"),
        relative_position_id=block.scalar("relative_position_id") or "",
        search_filters=_list_values(block, "search_filters"),
        cancel_if_invalid=_bool(block.scalar("cancel_if_invalid")),
        continue_if_invalid=_bool(block.scalar("continue_if_invalid")),
        available_if_capitulated=_bool(block.scalar("available_if_capitulated")),
        will_lead_to_war_with=block.scalar("will_lead_to_war_with") or "",
        raw_block=block.body.strip(),
        icon_blocks=icon_blocks,
        kind=kind,
        dynamic=_bool(block.scalar("dynamic")),
        offsets=offsets,
    )
    for name in _BLOCK_FIELDS:
        value = block.block(name)
        setattr(focus, name, dedent_block_body(value.body) if value is not None else "")
    plain_icon = block.scalar("icon")
    if plain_icon:
        focus.icon = plain_icon
    else:
        named = focus.icon_names()[1:]
        focus.icon = named[0] if named else DEFAULT_ICON
    return focus


def _number(block: Block, key: str, constants: dict[str, str]) -> float:
    """Read a numeric field, resolving file constants; fall back to the game default."""

    raw = block.scalar(key)
    if raw is not None and raw.startswith("@"):
        raw = constants.get(raw)
    parsed = _parse_number(raw)
    return _DEFAULTS[key] if parsed is None else parsed


def _parse_number(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    if value == value.to_integral_value() and "." not in raw:
        return int(value)
    return float(value)


def _format_number(value: float) -> str:
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _ref_groups(block: Block, key: str) -> list[list[str]]:
    return [group for _, group in _ref_group_items(block, key)]


def _ref_group_items(block: Block, key: str) -> list[tuple[Assignment, list[str]]]:
    """``prerequisite = { focus = A focus = B }`` items with their focus IDs.

    Groups without any ``focus = ...`` are not modeled and stay untouched.
    """

    groups: list[tuple[Assignment, list[str]]] = []
    for item in block.assignments(key):
        body = item.block
        if body is None:
            continue
        refs = [ref.scalar for ref in body.assignments("focus") if ref.scalar]
        if refs:
            groups.append((item, refs))
    return groups


def _list_values(block: Block, key: str) -> list[str]:
    body = block.block(key)
    return [value.value for value in body.values()] if body is not None else []


def _scalars(block: Block, key: str) -> list[str]:
    return [item.scalar for item in block.assignments(key) if item.scalar is not None]


def _bool(value: str | None) -> bool | None:
    if value not in ("yes", "no"):
        return None
    return value == "yes"


def _yes_no(value: bool | None) -> str | None:
    return None if value is None else ("yes" if value else "no")


# ── rendering new script ─────────────────────────────────────────


def serialize_focus_tree(tree: FocusTree) -> str:
    """Render one tree (or a file container) as a complete snippet."""

    if tree.kind == "file":
        return "\n".join(_render_focus(focus, focus.kind) for focus in tree.focuses) + "\n"
    if tree.raw_block:
        body = _patch_focus_tree_body(tree, "\n\t" + _reindent(tree.raw_block, "\t") + "\n", {})
        return "focus_tree = {" + body + "}\n"
    parts: list[str] = []
    if tree.country_tag:
        parts.append("focus_tree = {")
        parts.append(f"\tid = {quote(tree.id)}")
        parts.append("")
        parts.append("\tcountry = {")
        parts.append("\t\tfactor = 0")
        parts.append("\t\tmodifier = {")
        parts.append("\t\t\tadd = 10")
        parts.append(f"\t\t\ttag = {quote(tree.country_tag)}")
        parts.append("\t\t}")
        parts.append("\t}")
        parts.append("")
    else:
        parts.append("focus_tree = {")
        parts.append(f"\tid = {quote(tree.id)}")
        parts.append("")

    if tree.default is not None:
        parts.append(f"\tdefault = {'yes' if tree.default else 'no'}")
        parts.append("")
    if tree.reset_on_civilwar is not None:
        parts.append(f"\treset_on_civilwar = {'yes' if tree.reset_on_civilwar else 'no'}")
        parts.append("")
    if tree.continuous_focus_position:
        require_well_formed(
            tree.continuous_focus_position, "the body of 'continuous_focus_position'"
        )
        parts.append("\tcontinuous_focus_position = {")
        for line in tree.continuous_focus_position.strip().split("\n"):
            parts.append(f"\t\t{line.strip()}")
        parts.append("\t}")
        parts.append("")
    if tree.initial_show_position:
        parts.append(
            _reindent(
                _render_block("initial_show_position", tree.initial_show_position, compact=False),
                "\t",
            )
        )
        parts.append("")
    for shared_focus in tree.shared_focuses:
        parts.append(f"\tshared_focus = {quote(shared_focus)}")
    if tree.shared_focuses:
        parts.append("")

    for focus in tree.focuses:
        parts.append(_reindent(_render_focus(focus), "\t"))
        parts.append("")

    parts.append("}")
    parts.append("")
    return "\n".join(parts)


def _render_focus(focus: Focus, key: str = "focus") -> str:
    """Render one focus block at indent zero."""

    if focus.raw_block:
        body = "\n\t" + _reindent(focus.raw_block, "\t") + "\n"
        return f"{key} = {{" + _patch_focus_body(focus, body, {}) + "}"
    lines = [f"{key} = {{", f"\tid = {quote(focus.id)}"]
    for icon_body in focus.icon_blocks:
        lines.append(_reindent(_render_block("icon", icon_body), "\t"))
    if focus.icon:
        lines.append(f"\ticon = {quote(focus.icon)}")
    lines.append(f"\tx = {focus.x}")
    lines.append(f"\ty = {focus.y}")
    if focus.relative_position_id:
        lines.append(f"\trelative_position_id = {quote(focus.relative_position_id)}")
    for offset_body in focus.offsets:
        lines.append(_reindent(_render_block("offset", offset_body), "\t"))
    lines.append(f"\tcost = {_format_number(focus.cost)}")
    for key_name, groups in (
        ("prerequisite", focus.prerequisites),
        ("mutually_exclusive", focus.mutually_exclusive),
    ):
        for group in groups:
            lines.append(f"\t{_ref_group_statement(key_name, group)}")
    if focus.search_filters:
        lines.append(f"\tsearch_filters = {{ {_quoted_list(focus.search_filters)} }}")
    for flag in _FLAG_KEYS:
        flag_value = _yes_no(getattr(focus, flag))
        if flag_value is not None:
            lines.append(f"\t{flag} = {flag_value}")
    if focus.will_lead_to_war_with:
        lines.append(f"\twill_lead_to_war_with = {quote(focus.will_lead_to_war_with)}")
    for name in _BLOCK_FIELDS:
        value = getattr(focus, name)
        if value:
            lines.append(_reindent(_render_block(name, value, compact=False), "\t"))
    lines.append("}")
    return "\n".join(lines)


def _ref_group_statement(key: str, group: list[str]) -> str:
    """``prerequisite = { focus = A focus = B }`` on one line."""

    return f"{key} = {{ " + " ".join(f"focus = {quote(ref)}" for ref in group) + " }"


def _quoted_list(values: list[str]) -> str:
    """The entries of a list block such as ``search_filters``, quoted where needed."""

    return " ".join(quote(value) for value in values)


def _render_block(key: str, body: str, *, compact: bool = True) -> str:
    cleaned = _reindent(body.strip(), "")
    # A body with a stray or missing brace would change the script around it.
    require_well_formed(cleaned, f"the body of '{key}'")
    if not cleaned:
        return f"{key} = {{ }}"
    if compact and "\n" not in cleaned and "#" not in cleaned and len(cleaned) <= 60:
        return f"{key} = {{ {cleaned} }}"
    return f"{key} = {{\n" + _reindent(cleaned, "\t") + "\n}"


def _reindent(text: str, indent: str) -> str:
    """Put ``indent`` before every line of a stripped body, keeping relative depth.

    A stored body (``raw_block``) starts at its first token, so its first line
    has no indentation while the following lines keep their source indent.
    """

    lines = text.strip("\n").splitlines()
    if not lines:
        return ""
    first, rest = lines[0], lines[1:]
    first_indent = len(first) - len(first.lstrip(" \t"))
    # Lines after the first are its siblings or children; siblings sit at the
    # smallest indent found.
    widths = [len(line) - len(line.lstrip(" \t")) for line in rest if line.strip()]
    if first_indent:
        widths.append(first_indent)
    common = min(widths) if widths else 0
    out = [indent + first[min(first_indent, common) :].rstrip()]
    for line in rest:
        out.append(indent + line[common:].rstrip() if line.strip() else "")
    return "\n".join(out)


# ── patching an existing file ────────────────────────────────────


def serialize_focus_file(
    trees: list[FocusTree], original: str = "", *, path: Path | None = None
) -> str:
    """Write ``trees`` (all models that live in one file) over ``original``.

    Each block the models own is patched in place; blocks the models no longer
    contain are removed, new ones are appended. Everything else in the file
    (``style``, constants, focus blocks without an ``id``) stays byte-identical.

    A source block belongs to the model with the same ID. A ``focus_tree``
    without an ``id`` is known by the stand-in ID that loading gave it (see
    :func:`_tree_items`), worked out from ``path`` (by default the path of the
    first tree that has one). When one ID appears on several blocks, the first
    block belongs to the model, the same one loading kept; the later copies
    stay as they are.
    """

    if not original:
        if not trees:
            return ""
        return "\n".join(serialize_focus_tree(tree).rstrip() for tree in trees) + "\n"
    root = parse(original).root
    constants = _file_constants(root)
    if path is None:
        path = next((tree.path for tree in trees if tree.path is not None), None)
    current: dict[str, FocusTree] = {}
    for tree in trees:
        if tree.kind != "file":
            current.setdefault(tree.id, tree)
    loose: dict[str, Focus] = {}
    for tree in trees:
        if tree.kind == "file":
            for focus in tree.focuses:
                loose.setdefault(focus.id, focus)
    ordered_loose = list(loose.values())

    # Pair every source block with its model in file order, then patch from
    # the end of the file backwards so earlier spans stay valid.
    # Without a path no tree of this file is loaded any more, so an unnamed
    # tree has no owner and its stand-in ID does not matter.
    tree_ids = {item.start: tree_id for item, tree_id in _tree_items(root, path.stem if path else "")}
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[AssignmentSpan, FocusTree | Focus | None]] = []
    for item in _top_level_blocks(root):
        owner: FocusTree | Focus | None
        if item.name == "focus_tree":
            block_id = tree_ids[item.start]
            if ("tree", block_id) in seen:
                continue  # a duplicate that loading skipped: leave it alone
            seen.add(("tree", block_id))
            owner = current.pop(block_id, None)
        elif item.name in FOCUS_KINDS and (block_id := _block_id(item) or ""):
            if ("focus", block_id) in seen:
                continue
            seen.add(("focus", block_id))
            owner = loose.pop(block_id, None)
        else:
            continue  # not a focus block, or a focus without an id: not modeled
        pairs.append((_assignment_span(item), owner))

    surviving_loose_ids = {owner.id for _, owner in pairs if isinstance(owner, Focus)}
    first_surviving_loose_id = next(
        (owner.id for _, owner in pairs if isinstance(owner, Focus)),
        None,
    )
    leading_loose, after_loose, trailing_loose = _plan_new_focus_insertions(
        ordered_loose, surviving_loose_ids
    )

    text = original
    for span, owner in reversed(pairs):
        if owner is None:
            text = replace_assignment(text, span, None)
        elif isinstance(owner, Focus):
            for new_focus in reversed(after_loose.get(owner.id, ())):
                text = _insert_after_respecting_siblings(
                    text, span, _render_focus(new_focus, new_focus.kind), FOCUS_KINDS
                )
            text = _patch_focus_span(text, span, owner, owner.kind, constants)
            if owner.id == first_surviving_loose_id:
                for new_focus in reversed(leading_loose):
                    text = _insert_before(text, span, _render_focus(new_focus, new_focus.kind))
        elif owner.raw_block:
            assert span.body_start is not None and span.body_end is not None
            tree_body = text[span.body_start : span.body_end]
            text = replace_assignment_body(
                text, span, _patch_focus_tree_body(owner, tree_body, constants)
            )
        else:
            text = replace_assignment(text, span, serialize_focus_tree(owner).strip())
    for new_tree in current.values():
        text = append_assignment(text, serialize_focus_tree(new_tree).strip())
    for new_focus in trailing_loose:
        text = append_assignment(text, _render_focus(new_focus, new_focus.kind))
    return text


def _assignment_span(item: Assignment) -> AssignmentSpan:
    block = item.block
    assert block is not None
    return AssignmentSpan(
        item.name, item.start, item.end, item.value.start, item.value.end, True,
        block.body_start, block.body_end,
    )


def _patch_focus_span(
    text: str, span: AssignmentSpan, focus: Focus, key: str, constants: dict[str, str]
) -> str:
    """Patch one ``<key> = { ... }`` focus block of ``text`` in place."""

    if span.body_start is None or span.body_end is None:
        return text
    if focus.raw_block:
        body = text[span.body_start : span.body_end]
        text = replace_assignment_body(text, span, _patch_focus_body(focus, body, constants))
    else:
        return replace_assignment(text, span, _render_focus(focus, key))
    if span.key != key:
        # ``shared_focus = {`` became ``joint_focus = {``: only the key changes.
        text = text[: span.start] + key + text[span.start + len(span.key) :]
    return text


def _plan_new_focus_insertions(
    ordered_focuses: list[Focus],
    surviving_ids: set[str],
) -> tuple[list[Focus], dict[str, list[Focus]], list[Focus]]:
    """Group new focuses (not in ``surviving_ids``) by where they belong in file order.

    Returns ``(leading, after, trailing)``:
    - ``leading``: new focuses before the first surviving focus.
    - ``after``: mapping from a surviving focus ID to new focuses that follow it
      and precede a later surviving focus.
    - ``trailing``: new focuses after the last surviving focus (or all new
      focuses when none survive), to append at the end.
    """

    if not surviving_ids:
        return [], {}, list(ordered_focuses)
    last_surviving_idx = max(
        idx for idx, focus in enumerate(ordered_focuses) if focus.id in surviving_ids
    )
    leading: list[Focus] = []
    after: dict[str, list[Focus]] = {}
    trailing: list[Focus] = []
    last_seen_surviving: str | None = None
    for idx, focus in enumerate(ordered_focuses):
        if focus.id in surviving_ids:
            last_seen_surviving = focus.id
        elif idx > last_surviving_idx:
            trailing.append(focus)
        elif last_seen_surviving is None:
            leading.append(focus)
        else:
            after.setdefault(last_seen_surviving, []).append(focus)
    return leading, after, trailing


def _patch_focus_tree_body(tree: FocusTree, body: str, constants: dict[str, str]) -> str:
    if tree.touched:
        root = parse(body).root
        baseline = FocusTree(id=root.scalar("id") or tree.id)
        _read_tree_fields(baseline, root)
        if baseline.id != tree.id:
            body = set_scalar(body, "id", quote(tree.id))
        if baseline.default != tree.default:
            body = set_scalar(body, "default", _yes_no(tree.default))
        if baseline.reset_on_civilwar != tree.reset_on_civilwar:
            body = set_scalar(body, "reset_on_civilwar", _yes_no(tree.reset_on_civilwar))
        if baseline.continuous_focus_position != tree.continuous_focus_position:
            body = set_block(
                body, "continuous_focus_position", tree.continuous_focus_position or None
            )
        if baseline.initial_show_position != tree.initial_show_position:
            body = set_block(
                body, "initial_show_position", tree.initial_show_position or None
            )
        if baseline.shared_focuses != tree.shared_focuses:
            body = _sync_scalar_list(body, "shared_focus", tree.shared_focuses)

    current: dict[str, Focus] = {}
    for focus in tree.focuses:
        current.setdefault(focus.id, focus)
    ordered_models = list(current.values())

    seen: set[str] = set()
    pairs: list[tuple[AssignmentSpan, Focus | None]] = []
    for item in parse(body).root.assignments("focus"):
        block = item.block
        if block is None or item.op != "=":
            continue
        focus_id = block.scalar("id")
        if not focus_id:
            continue
        if focus_id in seen:
            continue  # a later duplicate copy in source: leave it byte-identical
        seen.add(focus_id)
        pairs.append((_assignment_span(item), current.pop(focus_id, None)))

    surviving_ids = {owner.id for _, owner in pairs if owner is not None}
    first_surviving_id = next(
        (owner.id for _, owner in pairs if owner is not None),
        None,
    )
    leading, after, trailing = _plan_new_focus_insertions(ordered_models, surviving_ids)

    for span, owner in reversed(pairs):
        if owner is None:
            body = replace_assignment(body, span, None)
        else:
            for new_focus in reversed(after.get(owner.id, ())):
                body = _insert_after_respecting_siblings(
                    body, span, _render_focus(new_focus), ("focus",)
                )
            body = _patch_focus_span(body, span, owner, "focus", constants)
            if owner.id == first_surviving_id:
                for new_focus in reversed(leading):
                    body = _insert_before(body, span, _render_focus(new_focus))
    for focus in trailing:
        body = append_assignment(body, _render_focus(focus))
    return body


def _patch_focus_body(focus: Focus, body: str, constants: dict[str, str]) -> str:
    """Write the fields of ``focus`` that differ from what ``body`` says.

    The baseline is the focus read back from ``body`` itself, so a field the
    caller did not change is never rewritten and keeps its exact spelling.

    ``focus.icon`` is the plain ``icon = GFX_...`` statement. A focus that has
    only ``icon = { ... }`` blocks (or no icon at all) reports a stand-in
    value there: the first sprite its blocks name, or the default icon. That
    stand-in is never written back. A plain ``icon`` is written only when
    ``focus.icon`` differs from what the body reported before this edit, which
    means the caller set it; an empty ``focus.icon`` removes the plain
    statement.
    """

    if not focus.touched:
        return body
    baseline = _baseline(body, constants)

    if baseline.id != focus.id:
        body = set_scalar(body, "id", quote(focus.id))
    for key in ("x", "y", "cost"):
        value = getattr(focus, key)
        if getattr(baseline, key) != value:
            body = set_scalar(body, key, _format_number(value))
    if baseline.relative_position_id != focus.relative_position_id:
        body = set_scalar(
            body, "relative_position_id", _quote_or_none(focus.relative_position_id)
        )
    for flag in _FLAG_KEYS:
        if getattr(baseline, flag) != getattr(focus, flag):
            body = set_scalar(body, flag, _yes_no(getattr(focus, flag)))
    if baseline.will_lead_to_war_with != focus.will_lead_to_war_with:
        body = set_scalar(
            body, "will_lead_to_war_with", _quote_or_none(focus.will_lead_to_war_with)
        )
    if baseline.search_filters != focus.search_filters:
        body = set_block(body, "search_filters", _quoted_list(focus.search_filters) or None)
    for name in _BLOCK_FIELDS:
        if getattr(baseline, name) != getattr(focus, name):
            body = set_block(body, name, getattr(focus, name) or None)
    if baseline.prerequisites != focus.prerequisites:
        body = _sync_ref_groups(body, "prerequisite", focus.prerequisites)
    if baseline.mutually_exclusive != focus.mutually_exclusive:
        body = _sync_ref_groups(body, "mutually_exclusive", focus.mutually_exclusive)
    if baseline.icon_blocks != focus.icon_blocks:
        body = _sync_icon_blocks(body, focus.icon_blocks)
    if baseline.offsets != focus.offsets:
        body = _sync_offsets(body, focus.offsets)
    if baseline.icon != focus.icon:
        body = _set_plain_icon(body, focus.icon)
    return body


def _baseline(body: str, constants: dict[str, str]) -> Focus:
    return _parse_focus(parse(body).root, constants) or Focus(id="")


def _quote_or_none(value: str) -> str | None:
    """``value`` spelled as a scalar, or ``None`` (remove the statement) when empty."""

    return quote(value) if value else None


# ── span helpers for repeated keys ───────────────────────────────


def _set_block_at(text: str, span: AssignmentSpan, body: str) -> str:
    """Give one block assignment a new body, rendered like its current one."""

    line_start = text.rfind("\n", 0, span.start) + 1
    if text[line_start : span.start].strip():
        line_start = span.start
    piece = set_block(text[line_start : span.end], span.key, body)
    return text[:line_start] + piece + text[span.end :]


def _insert_after(text: str, span: AssignmentSpan, statement: str) -> str:
    """Insert ``statement`` after the statement at ``span``.

    When that statement starts its own line, or a comment ends its line, the
    new one gets a line of its own below it. Whatever follows on the old line
    (a comment, or more statements such as ``x = 1``) stays where it is, so a
    trailing comment keeps describing the statement it was written for.
    """

    line_start = text.rfind("\n", 0, span.start) + 1
    prefix = text[line_start : span.start]
    line_end = text.find("\n", span.end)
    own_line = not prefix.strip()
    commented = line_end >= 0 and any(
        span.end <= start < line_end for start, _ in parse(text).comments
    )
    if (
        (own_line or commented)
        and line_end >= 0
        and _line_ends_at_depth_zero(text, span.end, line_end)
    ):
        indent = prefix if own_line else _indent_below(text, line_start, line_end)
        rendered = "".join(indent + line + "\n" if line else "\n" for line in statement.splitlines())
        return text[: line_end + 1] + rendered + text[line_end + 1 :]
    if prefix.strip() or line_end >= 0:
        # A one-line block, or a block that opens later on this line and runs
        # on: stay on the line. A multi-line statement keeps its own line
        # breaks, so a comment in it never swallows the rest.
        return text[: span.end] + " " + statement + text[span.end :]
    lines = statement.splitlines()
    rendered = "\n".join(prefix + line if line else line for line in lines)
    return text[: span.end] + "\n" + rendered + text[span.end :]


def _indent_below(text: str, line_start: int, line_end: int) -> str:
    """The indentation for a new line after the line at ``line_start``.

    That line's own indentation. The line of the opening brace has none inside
    the body: then the indentation of the next line with content, or one level
    more than the closing brace.
    """

    if line_start > 0:
        line = text[line_start:line_end]
        return line[: len(line) - len(line.lstrip(" \t"))]
    rest = text[line_end + 1 :].split("\n")
    for line in rest:
        if line.strip():
            return line[: len(line) - len(line.lstrip(" \t"))]
    return rest[-1] + "\t"


def _line_ends_at_depth_zero(text: str, start: int, line_end: int) -> bool:
    """Whether every statement that begins in ``text[start:line_end]`` also ends there.

    False when a block opened on this line closes on a later line, because
    a new line inserted after this one would then land inside that block.
    """

    return all(
        item.end <= line_end
        for item in parse(text).root.items
        if start <= item.start < line_end
    )


def _insert_before(text: str, span: AssignmentSpan, statement: str) -> str:
    line_start = text.rfind("\n", 0, span.start) + 1
    prefix = text[line_start : span.start]
    if prefix.strip():
        separator = "\n" if "\n" in statement else " "
        return text[: span.start] + statement + separator + text[span.start :]
    lines = statement.splitlines()
    rendered = "\n".join(prefix + line if line else line for line in lines)
    return text[:line_start] + rendered + "\n" + text[line_start:]


def _has_key_on_same_line(
    text: str, start: int, line_end: int, keys: Collection[str]
) -> bool:
    """Whether another top-level assignment with a key in ``keys`` starts on the same line."""

    return any(
        type(item) is Assignment and item.name in keys and start <= item.start < line_end
        for item in parse(text).root.items
    )


def _insert_after_respecting_siblings(
    text: str, span: AssignmentSpan, statement: str, sibling_keys: Collection[str]
) -> str:
    """Insert ``statement`` after ``span`` without jumping past a sibling on the same line."""

    line_end = text.find("\n", span.end)
    end_bound = len(text) if line_end < 0 else line_end
    if _has_key_on_same_line(text, span.end, end_bound, sibling_keys):
        return text[: span.end] + " " + statement + text[span.end :]
    return _insert_after(text, span, statement)


def _sync_ordered_spans(
    body: str,
    spans: list[AssignmentSpan],
    old_keys: Sequence[Hashable],
    new_values: Sequence[_T],
    new_keys: Sequence[Hashable],
    *,
    sibling_keys: Collection[str],
    update_in_place: Callable[[str, AssignmentSpan, _T], str],
    render_new: Callable[[_T], str],
    empty_anchor: AssignmentSpan | None = None,
) -> str:
    """Reconcile repeated source ``spans`` with ``new_values``, preserving surviving spans.

    Unchanged entries matched by :class:`difflib.SequenceMatcher` stay at their
    original spans with their comments and formatting untouched. Removed spans
    are deleted, paired replacements update in place, and newly added entries
    are inserted in forward order at their requested position.
    """

    if not spans:
        if empty_anchor is not None:
            for value in reversed(new_values):
                body = _insert_before(body, empty_anchor, render_new(value))
        else:
            for value in new_values:
                body = append_assignment(body, render_new(value))
        return body

    matcher = SequenceMatcher(None, old_keys, new_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in reversed(matcher.get_opcodes()):
        if tag == "equal":
            continue
        if tag == "delete":
            for index in reversed(range(i1, i2)):
                body = replace_assignment(body, spans[index], None)
        elif tag == "insert":
            added = new_values[j1:j2]
            if i1 == 0:
                for value in reversed(added):
                    body = _insert_before(body, spans[0], render_new(value))
            else:
                for value in reversed(added):
                    body = _insert_after_respecting_siblings(
                        body, spans[i1 - 1], render_new(value), sibling_keys
                    )
        elif tag == "replace":
            old_count = i2 - i1
            new_count = j2 - j1
            pair_count = min(old_count, new_count)
            if new_count > old_count:
                for value in reversed(new_values[j1 + pair_count : j2]):
                    body = _insert_after_respecting_siblings(
                        body, spans[i2 - 1], render_new(value), sibling_keys
                    )
            elif old_count > new_count:
                for index in reversed(range(i1 + pair_count, i2)):
                    body = replace_assignment(body, spans[index], None)
            for offset in reversed(range(pair_count)):
                body = update_in_place(body, spans[i1 + offset], new_values[j1 + offset])
    return body


def _sync_scalar_list(body: str, key: str, values: list[str]) -> str:
    """Make the ``key = value`` statements of ``body`` match ``values``, in place."""

    spans = [span for span in assignment_spans(body, key) if not span.is_block]
    old_keys = [unquote(body[span.value_start : span.value_end]) for span in spans]
    return _sync_ordered_spans(
        body,
        spans,
        old_keys,
        values,
        values,
        sibling_keys=(key,),
        update_in_place=lambda text, span, value: (
            text[: span.value_start] + quote(value) + text[span.value_end :]
        ),
        render_new=lambda value: f"{key} = {quote(value)}",
    )


def _sync_ref_groups(body: str, key: str, groups: list[list[str]]) -> str:
    """Make the modeled ``key = { focus = ... }`` groups of ``body`` match ``groups``."""

    items = _ref_group_items(parse(body).root, key)
    spans = [_assignment_span(item) for item, _ in items]
    old_keys = [tuple(group) for _, group in items]
    new_keys = [tuple(group) for group in groups]
    return _sync_ordered_spans(
        body,
        spans,
        old_keys,
        groups,
        new_keys,
        sibling_keys=(key,),
        update_in_place=lambda text, span, group: _set_block_at(
            text, span, "\n".join(f"focus = {quote(ref)}" for ref in group)
        ),
        render_new=lambda group: _ref_group_statement(key, group),
    )


def _sync_icon_blocks(body: str, icon_blocks: list[str]) -> str:
    """Make the ``icon = { ... }`` blocks of ``body`` match ``icon_blocks``, in place."""

    spans = [span for span in assignment_spans(body, "icon") if span.is_block]
    old_keys: list[str] = []
    for span in spans:
        assert span.body_start is not None and span.body_end is not None
        old_keys.append(dedent_block_body(body[span.body_start : span.body_end]))
    new_keys = [dedent_block_body(icon_body) for icon_body in icon_blocks]
    plain = [span for span in assignment_spans(body, "icon") if not span.is_block]
    return _sync_ordered_spans(
        body,
        spans,
        old_keys,
        icon_blocks,
        new_keys,
        sibling_keys=("icon",),
        update_in_place=_set_block_at,
        render_new=lambda icon_body: _render_block("icon", icon_body),
        empty_anchor=plain[0] if plain else None,
    )


def _set_plain_icon(body: str, icon: str) -> str:
    """Set (or with an empty ``icon`` remove) the plain ``icon = GFX_...`` entry.

    Icon blocks are not touched. A new plain entry goes after the last icon
    block, or at the end of the body when there is none.
    """

    plain = [span for span in assignment_spans(body, "icon") if not span.is_block]
    if not icon:
        for span in reversed(plain):
            body = replace_assignment(body, span, None)
        return body
    if plain:
        span = plain[0]
        return body[: span.value_start] + quote(icon) + body[span.value_end :]
    blocks = [span for span in assignment_spans(body, "icon") if span.is_block]
    if blocks:
        return _insert_after(body, blocks[-1], f"icon = {quote(icon)}")
    return append_assignment(body, f"icon = {quote(icon)}")


def _sync_offsets(body: str, offsets: list[str]) -> str:
    """Make the ``offset = { ... }`` blocks of ``body`` match ``offsets``, in place."""

    spans = [span for span in assignment_spans(body, "offset") if span.is_block]
    old_keys: list[str] = []
    for span in spans:
        assert span.body_start is not None and span.body_end is not None
        old_keys.append(dedent_block_body(body[span.body_start : span.body_end]))
    new_keys = [dedent_block_body(offset_body) for offset_body in offsets]
    return _sync_ordered_spans(
        body,
        spans,
        old_keys,
        offsets,
        new_keys,
        sibling_keys=("offset",),
        update_in_place=_set_block_at,
        render_new=lambda offset_body: _render_block("offset", offset_body),
    )


# ── DNF prerequisite lowering ────────────────────────────────────


def lower_dnf_prerequisites(
    clauses: Sequence[Sequence[str]],
    *,
    visual_anchor: bool = False,
) -> tuple[list[list[str]], str]:
    """Lower a Disjunctive Normal Form (OR of ANDs) prerequisite formula to HOI4.

    Each element of ``clauses`` is a conjunction (AND) of focus IDs, and the
    overall formula is the disjunction (OR) of all clauses:
    ``[[A, C], [B, C]]`` means ``(A AND C) OR (B AND C)``.

    HOI4 ``prerequisite`` blocks are Conjunctive Normal Form (AND of ORs).
    This helper never flattens OR-of-ANDs:

    * Empty input or any empty clause (always satisfied) returns ``([], "")``.
    * Single-clause conjunctions and algebraically factorizable DNF formulas
      (such as ``[[A, C], [B, C]] -> ([["A", "B"], ["C"]], "")``) are lowered
      exclusively into HOI4 CNF ``prerequisites`` with an empty
      ``extra_trigger``.
    * Irreducible DNF formulas (such as ``[[A], [B, C]]``) keep any common
      exact CNF factors in ``prerequisites`` and emit an exact HOI4
      ``OR = { ... }`` ``has_completed_focus`` trigger body in
      ``extra_trigger`` for the irreducible remainder, preserving the exact
      boolean truth table.

    Args:
        clauses: DNF formula as a sequence of conjunction clauses of focus IDs.
        visual_anchor: When true and an irreducible remainder produces a
            non-empty ``extra_trigger``, also append a truth-table-preserving
            OR prerequisite group containing the distinct focus IDs of the
            irreducible remainder so the focus tree UI draws connector lines.

    Returns:
        ``(prerequisites, extra_trigger)`` where ``prerequisites`` is suitable
        for :attr:`Focus.prerequisites` and ``extra_trigger`` is a trigger
        block body (without outer braces) suitable for :attr:`Focus.available`,
        or ``""`` when ``prerequisites`` alone is exact.

    Raises:
        TypeError: ``clauses`` or one of its elements is a string/bytes or a
            focus ID is not a string.
        ValueError: A focus ID is empty or whitespace-only.
    """

    if isinstance(clauses, (str, bytes)):
        raise TypeError("clauses must be a sequence of focus-ID sequences, not a string")

    order: dict[str, int] = {}
    normalized: list[frozenset[str]] = []
    for clause in clauses:
        if isinstance(clause, (str, bytes)):
            raise TypeError(
                "each clause in clauses must be a sequence of focus IDs, not a string"
            )
        members: set[str] = set()
        for focus_id in clause:
            if not isinstance(focus_id, str):
                raise TypeError(f"focus ID must be a str, got {type(focus_id).__name__}")
            if not focus_id.strip():
                raise ValueError("focus ID in prerequisite clause cannot be empty")
            order.setdefault(focus_id, len(order))
            members.add(focus_id)
        if not members:
            # An empty conjunction is vacuously true, so the disjunction is always true.
            return ([], "")
        normalized.append(frozenset(members))

    if not normalized:
        return ([], "")

    # Minimize monotone DNF by absorption: keep only prime implicants
    # (unique minimal clauses under subset inclusion).
    unique_clauses = list(dict.fromkeys(normalized))
    minimal = [
        clause
        for clause in unique_clauses
        if not any(other < clause for other in unique_clauses)
    ]

    # Repeatedly extract exact disjoint OR-group factors G where
    # remaining == { {g} | T for g in G, T in Q }.
    cnf_groups: list[list[str]] = []
    remaining: set[frozenset[str]] = set(minimal)
    while remaining and remaining != {frozenset()}:
        vars_present = sorted({fid for clause in remaining for fid in clause}, key=order.__getitem__)
        by_quotient: dict[frozenset[frozenset[str]], list[str]] = {}
        for fid in vars_present:
            quotient = frozenset(clause - {fid} for clause in remaining if fid in clause)
            by_quotient.setdefault(quotient, []).append(fid)

        extracted: tuple[list[str], frozenset[frozenset[str]]] | None = None
        for quotient, group in by_quotient.items():
            if len(group) * len(quotient) == len(remaining):
                extracted = (group, quotient)
                break
        if extracted is None:
            break
        group, quotient = extracted
        cnf_groups.append(group)
        remaining = set(quotient)

    if remaining == {frozenset()}:
        cnf_groups.sort(key=lambda group: min(order[fid] for fid in group))
        return (cnf_groups, "")

    ordered_remainder = sorted(
        (sorted(clause, key=order.__getitem__) for clause in remaining),
        key=lambda clause: tuple(order[fid] for fid in clause),
    )

    if visual_anchor:
        anchor_group = sorted(
            {fid for clause in ordered_remainder for fid in clause},
            key=order.__getitem__,
        )
        cnf_groups.append(anchor_group)

    cnf_groups.sort(key=lambda group: min(order[fid] for fid in group))
    return (cnf_groups, _render_dnf_trigger(ordered_remainder))


def _render_dnf_trigger(clauses: list[list[str]]) -> str:
    """Render an irreducible monotone DNF (at least 2 non-empty clauses) as HOI4 trigger script."""

    lines = ["OR = {"]
    for clause in clauses:
        if len(clause) == 1:
            lines.append(f"\thas_completed_focus = {quote(clause[0])}")
        else:
            lines.append("\tAND = {")
            for focus_id in clause:
                lines.append(f"\t\thas_completed_focus = {quote(focus_id)}")
            lines.append("\t}")
    lines.append("}")
    return "\n".join(lines)
