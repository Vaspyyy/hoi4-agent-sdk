"""Focus tree authoring and layout."""

from __future__ import annotations

import copy
import dataclasses
import weakref
from pathlib import Path
from typing import Any, Unpack
from collections.abc import Sequence

from ..fields import FocusFields, FocusTreeFields
from ..focus import FOCUS_KINDS
from ..focus_layout import resolve_focus_positions, visual_overlap_issues
from ..paths import (
    require_country_tag,
    require_script_id,
)
from ..types import (
    Focus,
    FocusTree,
)
from ..errors import NotFoundError, already_exists, not_found
from ._context import ContextLayer
from ._shared import MISSING, _D, _Missing
from .. import effects
from ._shared import (
    _check_fields,
    _check_model,
    _require_items,
    _set_fields,
)

# Tree-level fields of a real ``focus_tree``; a file container has none.
_TREE_ONLY_FIELDS = frozenset(
    {
        "default",
        "reset_on_civilwar",
        "continuous_focus_position",
        "initial_show_position",
        "shared_focuses",
    }
)

# Absolute coordinates placed by ``auto_layout_branch()``, keyed by object id
# with a weakref so ``Focus.__dict__`` stays untouched and entries clear on GC.
_AUTO_LAYOUT_POSITIONS: dict[int, tuple[weakref.ref[Focus], str, int, int]] = {}


def _mark_auto_layout_position(focus: Focus, tree_id: str, x: int, y: int) -> None:
    """Record absolute coordinates set by ``auto_layout_branch`` for ``tree_id``."""
    key = id(focus)

    def _cleanup(ref: weakref.ref[Focus], k: int = key) -> None:
        entry = _AUTO_LAYOUT_POSITIONS.get(k)
        if entry is not None and entry[0] is ref:
            _AUTO_LAYOUT_POSITIONS.pop(k, None)

    _AUTO_LAYOUT_POSITIONS[key] = (weakref.ref(focus, _cleanup), tree_id, x, y)


def _consume_auto_layout_position(focus: Focus, tree_id: str) -> tuple[int, int] | None:
    """Return and clear recorded auto-layout coordinates if ``focus`` still holds them."""
    entry = _AUTO_LAYOUT_POSITIONS.pop(id(focus), None)
    if entry is None:
        return None
    ref, recorded_tree_id, x, y = entry
    if ref() is not focus or recorded_tree_id != tree_id:
        return None
    if focus.x != x or focus.y != y:
        return None
    return (x, y)


def _require_focus_kind(tree: FocusTree, kind: str) -> None:
    """A focus inside a ``focus_tree`` is a ``focus``; a top-level block can be any kind."""

    allowed = FOCUS_KINDS if tree.kind == "file" else ("focus",)
    if kind not in allowed:
        raise ValueError(
            f"Focus kind {kind!r} is not allowed in {tree.kind} '{tree.id}'. "
            f"Use one of: {', '.join(allowed)}"
        )


def _require_new_focus_ids(tree: FocusTree, focuses: Sequence[Focus]) -> None:
    """Raise ``AlreadyExistsError`` when a focus id is in ``tree`` or repeats in ``focuses``."""
    taken = {focus.id for focus in tree.focuses}
    for focus in focuses:
        if focus.id in taken:
            raise already_exists(
                "focus",
                focus.id,
                hint=f"It is in focus tree '{tree.id}' (or twice in this call); "
                "use update_focus() or ensure_focus() to change it.",
            )
        taken.add(focus.id)


class FocusLayer(ContextLayer):
    """Focus tree authoring and layout."""

    # ── Focus Trees ──────────────────────────────────────────────

    def list_focus_trees(self, *, include_vanilla: bool = False) -> list[str]:
        """Return the sorted ids of the mod's focus trees.

        Args:
            include_vanilla: Also list the focus trees of the base mods and
                the game: every id that ``get_focus_tree()`` finds.
        """
        return self._listed("focus_tree", self._focus_trees, include_vanilla=include_vanilla)

    def get_focus_tree(
        self,
        tree_id: str,
        *,
        include_vanilla: bool = True,
        default: _D | _Missing = MISSING,
    ) -> FocusTree | _D:
        """Return the focus tree ``tree_id``: the mod's, else a base mod's, else the game's.

        A tree of a base mod or the game is a copy to read: changing it
        changes nothing. To edit one, copy its file into the mod with
        ``load_inherited_content()`` (the edit's ``ReadOnlyError`` names it).

        Args:
            include_vanilla: Look at the base mods and the game too. With
                ``False`` only the mod's trees count.
            default: Returned instead of raising ``NotFoundError`` when it
                does not exist. Without it, a missing id raises.

        Raises:
            NotFoundError: No focus tree has this id.
        """
        return self._lookup(
            "focus_tree",
            self._focus_trees,
            tree_id,
            include_vanilla=include_vanilla,
            default=default,
        )

    def _mod_focus_tree(self, tree_id: str) -> FocusTree:
        """The mod's focus tree ``tree_id``, which an edit may change."""
        return self._mod_definition("focus_tree", self._focus_trees, tree_id)

    def _focus_file_is_mod_owned(self, path: Path) -> bool:
        """Whether ``path`` is already an existing or staged mod focus file."""
        return (
            path.exists()
            or path in self._original_files
            or any(tree.path == path for tree in self._focus_trees.values())
        )

    def _default_focus_file(self, tag: str) -> Path:
        """The mod output file a new focus tree of ``tag`` goes to.

        ``common/national_focus/<TAG>_focus.txt``, unless the game or a base
        mod has a file of that name that the mod has neither on disk nor staged:
        a new mod file there would replace the inherited file as a whole.
        """
        focus_dir = self.mod_root / "common" / "national_focus"
        candidate = focus_dir / f"{tag}_focus.txt"
        if self._focus_file_is_mod_owned(candidate):
            return candidate
        if not self._inherits_file(candidate.relative_to(self.mod_root)):
            return candidate
        candidate = focus_dir / f"{tag}_mod_focus.txt"
        while not self._focus_file_is_mod_owned(candidate) and self._inherits_file(
            candidate.relative_to(self.mod_root)
        ):
            candidate = candidate.with_name(f"{candidate.stem}_mod.txt")
        return candidate

    def create_focus_tree(
        self, tree_id: str, tag: str, *, overwrite: bool = False
    ) -> FocusTree:
        """Create an empty focus tree for the country ``tag``.

        Returns:
            The new tree.

        Raises:
            AlreadyExistsError: The tree exists in the mod and ``overwrite`` is false.
            ReadOnlyError: The tree is defined only by the game or a base mod
                and ``overwrite`` is false.
            NotFoundError: A game install is configured and no one defines ``tag``.
        """
        tree_id = require_script_id(tree_id, label="focus tree ID")
        existing = self._focus_trees.get(tree_id)
        if existing is not None and not overwrite:
            raise already_exists(
                "focus tree",
                tree_id,
                hint="Use overwrite=True to replace it or update_focus_tree()/add_focus() "
                "to patch it.",
            )
        if existing is None and not overwrite:
            self._refuse_inherited("focus_tree", tree_id)
        tag = self._require_country_reference(tag)
        path = (
            existing.path
            if existing is not None and existing.path is not None
            else self._default_focus_file(tag)
        )
        tree = FocusTree(id=tree_id, country_tag=tag, path=path, touched=True)
        self._focus_trees[tree_id] = tree
        # The loader has read this file if it is there; noted all the same,
        # like every target an edit names.
        self._note_target(path)
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)
        return tree

    def ensure_focus_tree(self, tree_id: str, tag: str, **fields: Unpack[FocusTreeFields]) -> FocusTree:
        """Create a focus tree if missing, otherwise patch tree-level fields.

        Returns:
            The created or updated tree.

        Raises:
            TypeError: A field name is unknown; nothing changed.
            ValueError: The tree exists for another country, or ``path`` escapes
                the mod root.
        """
        kwargs: dict[str, Any] = dict(fields)
        existing = self.get_focus_tree(tree_id, include_vanilla=False, default=None)
        if existing is None:
            self._refuse_inherited("focus_tree", tree_id)
        tag = require_country_tag(tag)
        _check_fields(
            "ensure_focus_tree",
            existing or FocusTree(id=tree_id),
            kwargs,
            allow_path=True,
            exclude={"country_tag", "kind"},
        )
        if existing is not None:
            if existing.country_tag and existing.country_tag != tag:
                raise ValueError(
                    f"Focus tree '{tree_id}' belongs to '{existing.country_tag}', not '{tag}'; "
                    "create a new tree instead."
                )
            return self.update_focus_tree(tree_id, **kwargs) if kwargs else existing
        tree_id = require_script_id(tree_id, label="focus tree ID")
        tag = self._require_country_reference(tag)
        target_path = (
            self._output_path(kwargs.pop("path"))
            if "path" in kwargs
            else self._default_focus_file(tag)
        )
        tree = FocusTree(id=tree_id, country_tag=tag, path=target_path, touched=True)
        if kwargs:
            _set_fields(tree, kwargs, allow_path=True, method="ensure_focus_tree")
        self._focus_trees[tree_id] = tree
        self._note_target(target_path)
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)
        return tree

    def delete_focus_tree(self, tree_id: str) -> None:
        """Stage the deletion of a focus tree.

        Raises:
            NotFoundError: No focus tree has this id.
        """
        tree = self._mod_focus_tree(tree_id)
        del self._focus_trees[tree_id]
        if tree.path:
            self._dirty_focus_files.add(tree.path)
        self._dirty.add("focus")
        self._dirty_focus_trees.discard(tree_id)

    def update_focus_tree(self, tree_id: str, **fields: Unpack[FocusTreeFields]) -> FocusTree:
        """Patch tree-level fields; country selector reassignment is unsupported.

        Returns:
            The updated tree.

        Raises:
            NotFoundError: No focus tree has this id.
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        tree = self._mod_focus_tree(tree_id)
        if "country_tag" in kwargs:
            raise TypeError(
                "update_focus_tree() cannot update country_tag, even to the existing tag. "
                "Remove country_tag from this call; country selector reassignment "
                "is not supported. Set country_tag when creating a new tree instead."
            )
        if "id" in kwargs:
            raise ValueError("Focus tree IDs are immutable; create a new tree instead")
        if "kind" in kwargs:
            raise ValueError("A focus tree's kind is fixed by its file; it cannot be changed")
        if tree.kind == "file" and _TREE_ONLY_FIELDS & set(kwargs):
            raise ValueError(
                f"'{tree_id}' holds the top-level focus blocks of a file, not a focus_tree; "
                f"it has no {', '.join(sorted(_TREE_ONLY_FIELDS & set(kwargs)))}"
            )
        _check_fields("update_focus_tree", tree, kwargs, allow_path=True)
        old_path = tree.path
        if "path" in kwargs:
            kwargs["path"] = self._output_path(kwargs["path"])
        _set_fields(tree, kwargs, allow_path=True)
        tree.touched = True
        if old_path is not None:
            self._dirty_focus_files.add(old_path)
        if tree.path is not None:
            self._dirty_focus_files.add(tree.path)
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)
        return tree

    # ── Focuses ──────────────────────────────────────────────────

    def add_focus(self, tree_id: str, focus: Focus) -> Focus:
        """Append ``focus`` to a tree.

        Returns:
            The added focus (the object passed in, now part of the tree).

        Raises:
            TypeError: ``focus`` is not a ``Focus``; nothing changed.
            NotFoundError: No focus tree has this id.
            AlreadyExistsError: The tree already has a focus with this id;
                use ``update_focus()`` or ``ensure_focus()``.
        """
        _check_model("add_focus", focus, "focus", (Focus,))
        tree = self._mod_focus_tree(tree_id)
        _require_focus_kind(tree, focus.kind)
        _require_new_focus_ids(tree, [focus])
        _AUTO_LAYOUT_POSITIONS.pop(id(focus), None)
        focus.touched = True
        tree.focuses.append(focus)
        tree.touched = True
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)
        return focus

    def remove_focus(self, tree_id: str, focus_id: str) -> None:
        """Remove one focus from a tree.

        Raises:
            NotFoundError: The tree or the focus does not exist.
        """
        tree = self._mod_focus_tree(tree_id)
        tree.focuses.remove(self._require_focus(tree, focus_id))
        tree.touched = True
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)

    def get_focus(
        self,
        tree_id: str,
        focus_id: str,
        *,
        include_vanilla: bool = True,
        default: _D | _Missing = MISSING,
    ) -> Focus | _D:
        """Return the focus ``focus_id`` of the tree ``tree_id``.

        The tree is found like ``get_focus_tree()`` finds it: a focus of a
        base mod's or the game's tree is a copy to read.

        Args:
            include_vanilla: Look at the trees of the base mods and the game
                too. With ``False`` only the mod's trees count.
            default: Returned instead of raising ``NotFoundError`` when it
                does not exist. Without it, a missing id raises.

        Raises:
            NotFoundError: The tree or the focus does not exist.
        """
        if focus_id is None:
            raise TypeError("Focus ID cannot be None")
        try:
            return self._require_focus(
                self.get_focus_tree(tree_id, include_vanilla=include_vanilla), focus_id
            )
        except NotFoundError:
            if default is not MISSING:
                return default
            raise

    def update_focus(self, tree_id: str, focus_id: str, **fields: Unpack[FocusFields]) -> Focus:
        """Patch fields of one focus.

        Returns:
            The updated focus.

        Raises:
            NotFoundError: The tree or the focus does not exist.
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        tree = self._mod_focus_tree(tree_id)
        focus = self._require_focus(tree, focus_id)
        if "id" in kwargs:
            raise ValueError("Focus IDs are immutable; create a new focus instead")
        _check_fields("update_focus", focus, kwargs)
        if "kind" in kwargs:
            _require_focus_kind(tree, kwargs["kind"])
        _set_fields(focus, kwargs)
        focus.touched = True
        tree.touched = True
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)
        return focus

    @staticmethod
    def _require_focus_or_none(tree: FocusTree, focus_id: str) -> Focus | None:
        return next((focus for focus in tree.focuses if focus.id == focus_id), None)

    @staticmethod
    def _require_focus(tree: FocusTree, focus_id: str) -> Focus:
        """Return the focus ``focus_id`` of ``tree`` or raise ``NotFoundError``."""
        for focus in tree.focuses:
            if focus.id == focus_id:
                return focus
        raise not_found(
            "focus",
            focus_id,
            (focus.id for focus in tree.focuses),
            where=f"focus tree '{tree.id}'",
            plural="focuses",
        )

    def ensure_focus(self, tree_id: str, focus: Focus) -> Focus:
        """Add ``focus`` if the tree lacks its id, otherwise replace the modeled fields.

        Returns:
            The added focus, or the existing focus with the new fields.

        Raises:
            TypeError: ``focus`` is not a ``Focus``; nothing changed.
            NotFoundError: No focus tree has this id.
        """
        _check_model("ensure_focus", focus, "focus", (Focus,))
        existing = self._require_focus_or_none(self._mod_focus_tree(tree_id), focus.id)
        if existing is None:
            return self.add_focus(tree_id, focus)
        updates = {
            field.name: copy.deepcopy(getattr(focus, field.name))
            for field in dataclasses.fields(Focus)
            # ``kind`` is where the block lives, not content to replace.
            if field.name not in {"id", "raw_block", "touched", "kind"}
        }
        return self.update_focus(tree_id, focus.id, **updates)

    def focus_tree_bounds(self, tree_id: str) -> dict[str, int]:
        """Return the grid area the tree's focuses take, after resolving relative positions.

        Returns:
            ``min_x``, ``max_x``, ``min_y``, ``max_y``, ``width`` and
            ``height`` in focus grid cells; all ``0`` for an empty tree.

        Raises:
            NotFoundError: No focus tree has this id.
            ValueError: A focus position cannot be resolved (for example a
                ``relative_position_id`` that points nowhere or in a circle).
        """
        tree = self.get_focus_tree(tree_id)
        if not tree.focuses:
            return {"min_x": 0, "max_x": 0, "min_y": 0, "max_y": 0, "width": 0, "height": 0}
        layout = resolve_focus_positions(tree)
        layout.require_complete()
        xs = [pos[0] for pos in layout.positions.values()]
        ys = [pos[1] for pos in layout.positions.values()]
        return {
            "min_x": min(xs),
            "max_x": max(xs),
            "min_y": min(ys),
            "max_y": max(ys),
            "width": max(xs) - min(xs) + 1,
            "height": max(ys) - min(ys) + 1,
        }

    def place_continuous_focus_below_tree(
        self, tree_id: str, *, padding: int = 400, x: int = 50
    ) -> str:
        """Put the continuous focus box ``padding`` below the tree; return the position.

        Raises:
            NotFoundError: No focus tree has this id.
        """
        bounds = self.focus_tree_bounds(tree_id)
        y = (bounds["max_y"] + 1) * 100 + padding
        position = f"x = {x} y = {y}"
        self.update_focus_tree(tree_id, continuous_focus_position=position)
        return position

    def assert_no_visual_overlap(self, tree_id: str, *, min_continuous_padding: int = 100) -> None:
        """Check that no two focuses of a tree are drawn on top of each other.

        Raises:
            NotFoundError: No focus tree has this id.
            ValueError: Focuses overlap, or the continuous focus position is
                closer than ``min_continuous_padding`` to the tree.
        """
        tree = self.get_focus_tree(tree_id)
        layout = resolve_focus_positions(tree)
        layout.require_complete()
        own = {focus.id for focus in tree.focuses}
        outside = any(
            ref not in own
            for focus in tree.focuses
            for group in focus.prerequisites
            for ref in group
        )
        # A focus below a shared focus of another file is hidden with it.
        parents, conditions = self._shared_focuses() if outside else (None, None)
        issues = visual_overlap_issues(
            tree,
            layout,
            min_continuous_padding=min_continuous_padding,
            shared_focus_parents=parents,
            shared_focus_conditions=conditions,
        )
        if issues:
            raise ValueError("; ".join(issues))

    def auto_layout_branch(
        self,
        tree_id: str,
        focuses: list[Focus],
        *,
        anchor_focus_id: str | None = None,
        x: int | None = None,
        y_start: int | None = None,
        spacing_y: int = 1,
        chain_prerequisites: bool = True,
    ) -> list[Focus]:
        """Place ``focuses`` in one column and chain their prerequisites.

        The focuses are positioned, not added; pass them to ``add_focus()``
        or ``insert_branch()`` afterwards. With ``anchor_focus_id`` the column
        starts below that focus and the first focus requires it.

        Returns:
            The same focuses, positioned.

        Raises:
            NotFoundError: The tree or the anchor focus does not exist.
            ValueError: Focus positions needed for layout cannot be resolved.
        """
        tree = self.get_focus_tree(tree_id)
        anchor = self._require_focus(tree, anchor_focus_id) if anchor_focus_id else None
        if not focuses:
            return []
        if x is None or y_start is None:
            layout = resolve_focus_positions(tree)
            if anchor is not None:
                if anchor.id not in layout.positions:
                    layout.require_complete()
                anchor_x, anchor_y = layout.positions[anchor.id]
                if x is None:
                    x = anchor_x
                if y_start is None:
                    y_start = anchor_y + spacing_y
            else:
                if tree.focuses and not layout.positions:
                    layout.require_complete()
                if x is None:
                    x = max((pos[0] for pos in layout.positions.values()), default=0) + 2
                if y_start is None:
                    y_start = (
                        max((pos[1] for pos in layout.positions.values()), default=-1)
                        + spacing_y
                    )
        assert x is not None and y_start is not None
        previous = anchor_focus_id
        for index, focus in enumerate(focuses):
            focus.x = x
            focus.y = y_start + index * spacing_y
            focus.relative_position_id = ""
            _mark_auto_layout_position(focus, tree_id, focus.x, focus.y)
            if chain_prerequisites and previous and not focus.prerequisites:
                focus.prerequisites = [[previous]]
            previous = focus.id
        return focuses

    def insert_focus_after(
        self,
        tree_id: str,
        anchor_focus_id: str,
        focus: Focus,
        *,
        add_prerequisite: bool = True,
        relative_position: bool = True,
    ) -> Focus:
        """Insert ``focus`` right after ``anchor_focus_id`` in the tree's file order.

        By default the new focus requires the anchor and is positioned
        relative to it.

        Returns:
            The inserted focus.

        Raises:
            TypeError: ``focus`` is not a ``Focus``; nothing changed.
            NotFoundError: The tree or the anchor focus does not exist.
            AlreadyExistsError: The tree already has a focus with this id.
        """
        _check_model("insert_focus_after", focus, "focus", (Focus,))
        tree = self._mod_focus_tree(tree_id)
        _require_focus_kind(tree, focus.kind)
        anchor = self._require_focus(tree, anchor_focus_id)
        _require_new_focus_ids(tree, [focus])
        laid_out = _consume_auto_layout_position(focus, tree_id)
        if add_prerequisite and not focus.prerequisites:
            focus.prerequisites = [[anchor_focus_id]]
        if relative_position and not focus.relative_position_id:
            if laid_out is not None:
                layout = resolve_focus_positions(tree)
                anchor_pos = layout.positions.get(anchor_focus_id)
                if anchor_pos is not None:
                    focus.x = laid_out[0] - anchor_pos[0]
                    focus.y = laid_out[1] - anchor_pos[1]
                    focus.relative_position_id = anchor_focus_id
            else:
                focus.relative_position_id = anchor_focus_id
        focus.touched = True
        tree.focuses.insert(tree.focuses.index(anchor) + 1, focus)
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)
        return focus

    def insert_branch(
        self,
        tree_id: str,
        anchor_focus_id: str,
        focuses: list[Focus],
        *,
        chain_prerequisites: bool = True,
    ) -> list[Focus]:
        """Insert a chain of focuses after ``anchor_focus_id``, each after the previous.

        Returns:
            The inserted focuses.

        Raises:
            TypeError: ``focuses`` holds something that is not a ``Focus``; nothing changed.
            NotFoundError: The tree or the anchor focus does not exist.
            AlreadyExistsError: A focus id is already in the tree or repeats
                in ``focuses``; nothing is inserted.
        """
        focuses = _require_items("insert_branch", "focuses", focuses, (Focus,))
        tree = self._mod_focus_tree(tree_id)
        self._require_focus(tree, anchor_focus_id)
        for focus in focuses:
            _require_focus_kind(tree, focus.kind)
        _require_new_focus_ids(tree, focuses)
        previous = anchor_focus_id
        for focus in focuses:
            if chain_prerequisites and not focus.prerequisites:
                focus.prerequisites = [[previous]]
            self.insert_focus_after(tree_id, previous, focus, add_prerequisite=False)
            previous = focus.id
        return focuses

    def append_to_focus_reward(self, tree_id: str, focus_id: str, effect: str) -> Focus:
        """Append ``effect`` to a focus's ``completion_reward``.

        Returns:
            The changed focus.

        Raises:
            NotFoundError: The tree or the focus does not exist.
        """
        tree = self._mod_focus_tree(tree_id)
        focus = self._require_focus(tree, focus_id)
        focus.completion_reward = "\n".join(
            part for part in [focus.completion_reward.strip(), effect.strip()] if part
        )
        focus.touched = True
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)
        return focus

    def set_focuses_mutually_exclusive(
        self, tree_id: str, focus_a_id: str, focus_b_id: str
    ) -> None:
        """Make two focuses of a tree mutually exclusive, both ways.

        Raises:
            NotFoundError: The tree or one of the focuses does not exist.
        """
        tree = self._mod_focus_tree(tree_id)
        focus_a = self._require_focus(tree, focus_a_id)
        focus_b = self._require_focus(tree, focus_b_id)
        if [focus_b_id] not in focus_a.mutually_exclusive:
            focus_a.mutually_exclusive.append([focus_b_id])
        if [focus_a_id] not in focus_b.mutually_exclusive:
            focus_b.mutually_exclusive.append([focus_a_id])
        focus_a.touched = True
        focus_b.touched = True
        self._dirty.add("focus")
        self._dirty_focus_trees.add(tree_id)

    def set_focus_loc(
        self,
        focus_id: str,
        name: str,
        description: str,
        *,
        path: str | Path | None = None,
    ) -> None:
        """Set a focus's name and ``<id>_desc`` text (English), optionally in ``path``.

        Raises:
            ValueError: ``path`` is outside ``localisation/english``.
        """
        self.set_loc(focus_id, name, path=path)
        self.set_loc(f"{focus_id}_desc", description, path=path)

    def create_industrial_branch(
        self,
        tree_id: str,
        tag: str,
        *,
        anchor_focus_id: str | None = None,
        state_id: int | None = None,
        grounded: bool = True,
    ) -> list[Focus]:
        """Add a ready-made chain of four industry focuses for ``tag``; staged until ``save()``.

        The focuses are ``<TAG>_map_domestic_industry``,
        ``<TAG>_modernize_transport_links``, ``<TAG>_support_domestic_steel``
        and ``<TAG>_precision_workshops``, with English names and
        descriptions. The tree is created when it does not exist.

        Args:
            anchor_focus_id: Insert the chain after this focus. Without it,
                the chain goes to the right of the existing focuses.
            state_id: The state that gets the infrastructure and factories.
                Defaults to the country's capital, else state 1.
            grounded: Make the first focus cost 5 days instead of 10.

        Returns:
            The four added focuses.

        Raises:
            NotFoundError: ``anchor_focus_id`` is not in the tree.
            AlreadyExistsError: One of the focus ids is already in the tree.
            ValueError: ``tag`` is not a valid tag (when the tree is created).
        """
        tag = tag.upper()
        # Check everything before the first change, so a call that raises
        # leaves nothing staged (no new tree, no localisation).
        existing = self.get_focus_tree(tree_id) if tree_id in self._focus_trees else None
        if existing is None:
            self._refuse_inherited("focus_tree", tree_id)
        if anchor_focus_id:
            if existing is None:
                raise not_found(
                    "focus",
                    anchor_focus_id,
                    (),
                    where=f"focus tree '{tree_id}'",
                    plural="focuses",
                )
            self._require_focus(existing, anchor_focus_id)
        current = existing.focuses if existing is not None else []
        # Without a country (or a game install that defines it) there is no
        # capital to build in; state 1 stands in, as before.
        context = self.get_country_context(tag, default={})
        target_state = (
            state_id or context.get("capital") or (context.get("states") or [{}])[0].get("id") or 1
        )
        if anchor_focus_id:
            x_base, y_base = 0, 1
        elif existing is not None and current:
            layout = resolve_focus_positions(existing)
            if layout.positions:
                x_base = max(pos[0] for pos in layout.positions.values()) + 2
                y_base = max(pos[1] for pos in layout.positions.values()) + 1
            else:
                x_base, y_base = 0, 0
        else:
            x_base, y_base = 0, 0
        prefix = tag
        focuses = [
            Focus(
                id=f"{prefix}_map_domestic_industry",
                icon="GFX_goal_generic_construct_civ_factory",
                x=x_base,
                y=y_base,
                cost=5 if grounded else 10,
                search_filters=["FOCUS_FILTER_INDUSTRY"],
                completion_reward="add_political_power = 50",
            ),
            Focus(
                id=f"{prefix}_modernize_transport_links",
                icon="GFX_goal_generic_construct_infrastructure",
                x=0,
                y=1,
                cost=10,
                search_filters=["FOCUS_FILTER_INDUSTRY"],
                completion_reward=effects.add_infrastructure(int(target_state), 1),
            ),
            Focus(
                id=f"{prefix}_support_domestic_steel",
                icon="GFX_goal_generic_production",
                x=0,
                y=1,
                cost=10,
                search_filters=["FOCUS_FILTER_INDUSTRY"],
                completion_reward="\n".join(
                    [
                        effects.add_civilian_factory(int(target_state), 1),
                        effects.add_industry_bonus(
                            f"{prefix}_steel_industry_bonus", uses=1, bonus=0.5
                        ),
                    ]
                ),
            ),
            Focus(
                id=f"{prefix}_precision_workshops",
                icon="GFX_goal_generic_construct_mil_factory",
                x=0,
                y=1,
                cost=10,
                search_filters=["FOCUS_FILTER_INDUSTRY", "FOCUS_FILTER_RESEARCH"],
                completion_reward="\n".join(
                    [
                        effects.add_military_factory(int(target_state), 1),
                        effects.add_industry_bonus(
                            f"{prefix}_precision_tools_bonus", uses=1, bonus=0.5
                        ),
                    ]
                ),
            ),
        ]
        loc_text = {
            focuses[0].id: (
                "Map Domestic Industry",
                "A careful survey of local workshops, transport bottlenecks, and available capital will let us expand without pretending we are a great power.",
            ),
            focuses[1].id: (
                "Modernize Transport Links",
                "Industry depends on reliable roads and rail connections. Targeted improvements can make our small economy more resilient.",
            ),
            focuses[2].id: (
                "Support Domestic Steel",
                "Steel remains the backbone of our heavy industry. State support can help established firms modernize production.",
            ),
            focuses[3].id: (
                "Precision Workshops",
                "Small states must compete through skilled labor and precision tools rather than sheer scale.",
            ),
        }
        if existing is not None:
            _require_new_focus_ids(existing, focuses)
        else:
            self.create_focus_tree(tree_id, tag)
        for focus in focuses:
            name, desc = loc_text[focus.id]
            self.set_focus_loc(focus.id, name, desc)

        if anchor_focus_id:
            self.insert_branch(tree_id, anchor_focus_id, focuses)
        else:
            for offset, focus in enumerate(focuses):
                focus.x = x_base
                focus.y = y_base + offset
                if offset and not focus.prerequisites:
                    focus.prerequisites = [[focuses[offset - 1].id]]
                self.add_focus(tree_id, focus)
        return focuses
