"""Idea (national spirit) authoring."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, Unpack

from pathlib import Path

from ..fields import EnsureIdeaFields, IdeaFields
from ..idea_icons import (
    DEFAULT_IDEA_ICON,
    normalize_idea_icon,
)
from ..paths import (
    require_script_id,
)
from ..types import (
    Idea,
)
from ..errors import AlreadyExistsError
from ._countries import CountriesLayer
from ._shared import MISSING, _D, _Missing
from ._shared import (
    _check_field_names,
    _check_fields,
    _check_model_lists,
    _create_arguments,
    _set_fields,
)


def _refuse_desc(method: str, idea_id: str, kwargs: dict[str, Any]) -> None:
    """Refuse ``desc``: the game reads an idea's description from localisation only.

    The writer never puts ``desc`` into the idea, so setting it would change
    nothing in the files while the returned object said it was set.
    """
    if "desc" in kwargs:
        raise TypeError(
            f"{method}(): 'desc' is not a field of an idea. The description is the "
            f"localisation key '{idea_id}_desc': call set_loc('{idea_id}_desc', text)."
        )


def _targeted_modifier_list(method: str, value: object) -> list[str]:
    """Validate and copy a sequence of ``targeted_modifier`` block bodies."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TypeError(
            f"{method}(): targeted_modifier must be a sequence of strings, got {type(value).__name__}"
        )
    items = list(value)
    for item in items:
        if not isinstance(item, str):
            raise TypeError(
                f"{method}(): targeted_modifier entries must be strings, got {type(item).__name__}"
            )
    return items


class IdeasLayer(CountriesLayer):
    """Idea (national spirit) authoring."""

    # ── Ideas ───────────────────────────────────────────────────

    def list_ideas(self, *, include_vanilla: bool = False) -> list[str]:
        """Return the mod's idea IDs, or all visible IDs when requested."""
        return self._listed("idea", self._ideas, include_vanilla=include_vanilla)

    def get_idea(self, idea_id: str, *, include_vanilla: bool = True, default: _D | _Missing = MISSING) -> Idea | _D:
        """Return the idea ``idea_id``.

        Args:
            default: Returned instead of raising ``NotFoundError`` when it
                does not exist. Without it, a missing id raises.

        Raises:
            NotFoundError: No idea has this id.
        """
        return self._lookup("idea", self._ideas, idea_id, include_vanilla=include_vanilla, default=default)

    def _default_idea_file(self, idea_id: str) -> Path:
        """The file a new idea goes to when the caller passes no ``path``.

        Uses a country's cached idea file, ``common/ideas/<TAG>_ideas.txt`` for
        a 3-letter uppercase tag prefix, or ``common/ideas/mod_ideas.txt``.
        When that path does not yet belong to the mod and would hide an
        inherited game or base-mod file, picks a ``_mod_ideas`` sibling name.
        """
        prefix = idea_id.split("_")[0] if "_" in idea_id else idea_id
        if prefix in self._cached_idea_file:
            return self._cached_idea_file[prefix]
        ideas_dir = Path("common") / "ideas"
        candidates: tuple[Path, ...]
        if len(prefix) == 3 and prefix.isupper():
            candidates = (
                ideas_dir / f"{prefix}_ideas.txt",
                ideas_dir / f"{prefix}_mod_ideas.txt",
            )
            fallback_stem = f"{prefix}_mod_ideas"
        else:
            candidates = (ideas_dir / "mod_ideas.txt",)
            fallback_stem = "mod_ideas"

        def would_hide_inherited(relative: Path) -> bool:
            target = self.mod_root / relative
            if (
                target.exists()
                or target in self._script_file_updates
                or bool(self._original_files.get(target))
                or any(idea.path == target for idea in self._ideas.values())
            ):
                return False
            return self._inherits_file(relative)

        for relative in candidates:
            if not would_hide_inherited(relative):
                return self.mod_root / relative
        index = 2
        while True:
            relative = ideas_dir / f"{fallback_stem}_{index}.txt"
            if not would_hide_inherited(relative):
                return self.mod_root / relative
            index += 1

    def create_idea(
        self,
        idea_id: str,
        *,
        icon: str = DEFAULT_IDEA_ICON,
        modifier: dict[str, str | int | float | bool] | None = None,
        category: str = "country",
        path: str | Path | None = None,
        overwrite: bool = False,
        removal_cost: str | int | float | None = None,
        available: str = "",
        cancel: str = "",
        on_add: str = "",
        on_remove: str = "",
        hidden_modifier: dict[str, str | int | float | bool] | None = None,
        targeted_modifier: Sequence[str] = (),
        equipment_bonus: str = "",
    ) -> Idea:
        """Create an idea (a national spirit, law or advisor slot entry); staged until ``save()``.

        Args:
            icon: The picture name, with or without the ``GFX_idea_`` prefix.
            modifier: The modifier values by name, such as
                ``{"stability_factor": 0.1}``.
            category: The idea category, such as ``"country"`` (national
                spirits) or a law category.
            path: The output file. Without it, the existing idea's file, the
                file of the tag the id starts with (``ABC_x`` goes to
                ``common/ideas/ABC_ideas.txt``) or ``common/ideas/mod_ideas.txt``,
                falling back to a non-shadowing name when that file is inherited.
            overwrite: Replace an existing idea of this id.
            removal_cost: The political power it costs to remove; ``None``
                leaves it out.
            available: Body of the ``available`` trigger block.
            cancel: Body of the ``cancel`` trigger block (removes the idea when true).
            on_add: Body of the ``on_add`` effect block.
            on_remove: Body of the ``on_remove`` effect block.
            hidden_modifier: Modifier values written inside a nested
                ``hidden_modifier = { ... }`` block of ``modifier``.
            targeted_modifier: Bodies of repeated ``targeted_modifier = { ... }``
                blocks, in order.
            equipment_bonus: Body of the ``equipment_bonus`` block.

        Returns:
            The new idea.

        Raises:
            AlreadyExistsError: The id exists and ``overwrite`` is false.
            TypeError: ``modifier`` or ``hidden_modifier`` is not a dict,
                ``targeted_modifier`` is not a sequence of strings, or a
                non-nullable field is ``None``.
            ValueError: The id is not a valid script id, or ``path`` is
                outside the mod.
        """
        idea_id = require_script_id(idea_id, label="idea ID")
        _check_model_lists(
            "create_idea",
            Idea,
            {
                "icon": icon,
                "category": category,
                "available": available,
                "cancel": cancel,
                "on_add": on_add,
                "on_remove": on_remove,
                "targeted_modifier": targeted_modifier,
                "equipment_bonus": equipment_bonus,
            },
        )
        if modifier is not None and not isinstance(modifier, dict):
            raise TypeError(f"create_idea(): modifier must be a dict, got {type(modifier).__name__}")
        if hidden_modifier is not None and not isinstance(hidden_modifier, dict):
            raise TypeError(
                f"create_idea(): hidden_modifier must be a dict, got {type(hidden_modifier).__name__}"
            )
        targeted_list = _targeted_modifier_list("create_idea", targeted_modifier)
        existing = self._ideas.get(idea_id)
        if existing is not None and not overwrite:
            raise AlreadyExistsError(
                f"Idea '{idea_id}' already exists. Use overwrite=True to replace it or update_idea() to patch it."
            )
        idea = Idea(
            id=idea_id,
            icon=normalize_idea_icon(icon),
            removal_cost=removal_cost,
            modifier=dict(modifier or {}),
            category=category,
            available=available,
            cancel=cancel,
            on_add=on_add,
            on_remove=on_remove,
            hidden_modifier=dict(hidden_modifier or {}),
            targeted_modifier=targeted_list,
            equipment_bonus=equipment_bonus,
            touched=True,
        )
        if existing is not None and existing.path is not None:
            self._dirty_idea_files.add(existing.path)
        if path is not None:
            idea.path = self._output_path(path)
        elif existing is not None and existing.path is not None:
            idea.path = existing.path
        else:
            idea.path = self._default_idea_file(idea_id)
        if idea.path is not None and idea.path.parent.name == "ideas":
            self._idea_file_containers.setdefault(idea.path, "ideas")
        if idea.path is not None:
            self._note_target(idea.path)
        self._ideas[idea_id] = idea
        self._dirty.add("ideas")
        self._dirty_ideas.add(idea_id)
        return idea

    def ensure_idea(self, idea_id: str, *, merge_modifier: bool = False, **fields: Unpack[EnsureIdeaFields]) -> Idea:
        """Create an idea if missing, otherwise update the existing idea.

        Existing modifiers are replaced by default. Pass
        ``merge_modifier=True`` to merge supplied keys instead.

        Returns:
            The created or updated idea.

        Raises:
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        existing = self.get_idea(idea_id, include_vanilla=False, default=None)
        if existing is None:
            self._refuse_inherited("idea", idea_id)
        if existing is not None:
            _refuse_desc("ensure_idea", idea_id, kwargs)
            if kwargs.get("modifier", ...) is None:
                del kwargs["modifier"]  # None means "leave the modifier as it is"
            if kwargs.get("hidden_modifier", ...) is None:
                del kwargs["hidden_modifier"]
            _check_fields("ensure_idea", existing, kwargs, allow_path=True)
            return self.update_idea(idea_id, merge_modifier=merge_modifier, **kwargs)
        _check_field_names(
            "ensure_idea", kwargs, _create_arguments(self.create_idea, skip={"idea_id"})
        )
        _check_model_lists(
            "ensure_idea",
            Idea,
            {
                key: value
                for key, value in kwargs.items()
                if key not in {"modifier", "hidden_modifier"}
            },
        )
        return self.create_idea(idea_id, **kwargs)

    def update_idea(self, idea_id: str, *, merge_modifier: bool = False, **fields: Unpack[IdeaFields]) -> Idea:
        """Update an idea, replacing its modifier mapping by default.

        ``modifier={}`` therefore clears the block. Pass
        ``merge_modifier=True`` for the legacy key-by-key merge behavior.

        Returns:
            The updated idea.

        Raises:
            NotFoundError: No idea has this id.
            TypeError: A field name is unknown, or ``desc`` is passed (an
                idea's description is localisation); nothing changed.
            ValueError: ``id`` is passed (ids cannot change).
        """
        kwargs: dict[str, Any] = dict(fields)
        idea = self._mod_definition("idea", self._ideas, idea_id)
        if "id" in kwargs:
            raise ValueError("Idea IDs are immutable; create a new idea instead")
        _refuse_desc("update_idea", idea_id, kwargs)
        if kwargs.get("modifier", ...) is None:
            del kwargs["modifier"]  # None means "leave the modifier as it is"
        if kwargs.get("hidden_modifier", ...) is None:
            del kwargs["hidden_modifier"]
        _check_fields("update_idea", idea, kwargs, allow_path=True)
        if "hidden_modifier" in kwargs:
            hidden_val = kwargs["hidden_modifier"]
            if not isinstance(hidden_val, dict):
                raise TypeError(
                    f"hidden_modifier must be a dict, got {type(hidden_val).__name__}"
                )
            kwargs["hidden_modifier"] = dict(hidden_val)
        if "targeted_modifier" in kwargs:
            kwargs["targeted_modifier"] = _targeted_modifier_list(
                "update_idea", kwargs["targeted_modifier"]
            )
        if "icon" in kwargs:
            kwargs["icon"] = normalize_idea_icon(kwargs["icon"])
        touched_fields = set(kwargs) - {"path"}
        old_path = idea.path
        if "path" in kwargs:
            kwargs["path"] = self._output_path(kwargs["path"])
        modifier_supplied = "modifier" in kwargs
        modifier_val = kwargs.pop("modifier", None)
        if modifier_supplied and modifier_val is not None:
            if not isinstance(modifier_val, dict):
                raise TypeError(f"modifier must be a dict, got {type(modifier_val).__name__}")
            if merge_modifier:
                idea.modifier.update(modifier_val)
                if "modifier" not in idea.touched_fields:
                    idea.modifier_merge = True
            else:
                idea.modifier = dict(modifier_val)
                idea.modifier_merge = False
            touched_fields.add("modifier")
        if kwargs:
            _set_fields(idea, kwargs, allow_path=True)
        idea.touched = True
        idea.touched_fields.update(touched_fields)
        if old_path is not None:
            self._dirty_idea_files.add(old_path)
        if idea.path is not None:
            self._dirty_idea_files.add(idea.path)
        self._dirty.add("ideas")
        self._dirty_ideas.add(idea_id)
        return idea

    def delete_idea(self, idea_id: str) -> None:
        """Stage the deletion of an idea.

        Raises:
            NotFoundError: No idea has this id.
        """
        idea = self._mod_definition("idea", self._ideas, idea_id)
        if idea.path is not None:
            self._dirty_idea_files.add(idea.path)
        del self._ideas[idea_id]
        self._dirty.add("ideas")
        self._dirty_ideas.discard(idea_id)

    def set_default_idea_file(self, tag: str, path: str | Path) -> None:
        """Make ``path`` the file that new ideas named ``<tag>_...`` go to.

        Raises:
            NotFoundError: A game install is configured and no one defines ``tag``.
            ValueError: ``tag`` is invalid or ``path`` is outside the mod.
        """
        tag = self._require_country_reference(tag)
        self._cached_idea_file[tag] = self._output_path(path)
        # Not an edit that a save writes: discard() and a save of other
        # things forget it with the section, as a full reload used to.
        self._reload_on_discard.add("ideas")
