"""On-action authoring."""

from __future__ import annotations

from typing import Any, Unpack

from pathlib import Path

from ..fields import EnsureOnActionFields, OnActionFields
from ..paths import (
    require_script_id,
    resolve_mod_output_path,
)
from ..script import (
    normalize_block_body,
)
from ..types import (
    OnAction,
)
from ..errors import AlreadyExistsError, NotFoundError, not_found
from ._core import CoreLayer
from ._shared import MISSING, _D, _Missing
from ._shared import (
    _check_field_names,
    _check_fields,
    _check_model_lists,
    _create_arguments,
    _set_fields,
)


class OnActionsLayer(CoreLayer):
    """On-action authoring."""

    # ── On Actions ───────────────────────────────────────────────

    def list_on_actions(self, *, include_vanilla: bool = False) -> list[str]:
        """Return the sorted ids of the on-action hooks the mod uses."""
        return self._listed("on_action", self._on_actions, include_vanilla=include_vanilla)

    def get_on_action_occurrences(
        self, action_id: str, *, include_vanilla: bool = True, default: _D | _Missing = MISSING
    ) -> tuple[OnAction, ...] | _D:
        """Return every compositional occurrence of an on-action hook.

        Args:
            default: Returned instead of raising ``NotFoundError`` when the
                hook has no occurrence.

        Raises:
            NotFoundError: The mod has no occurrence of this hook and no
                default was given.
        """

        if action_id is None:
            raise TypeError("On-action ID cannot be None")
        occurrences = list(self._on_action_occurrences.get(action_id, ()))
        if include_vanilla:
            occurrences.extend(model for _, model in self._inherited_matches("on_action", action_id))
        if not occurrences:
            if default is not MISSING:
                return default
            raise not_found(
                "on-action", action_id, self.list_on_actions(include_vanilla=include_vanilla)
            )
        return tuple(occurrences)

    def _select_on_action_occurrence(
        self,
        action_id: str,
        *,
        occurrence: int | None,
        source_path: str | Path | None,
        require_unique: bool,
    ) -> tuple[int, OnAction]:
        actions = self._on_action_occurrences.get(action_id)
        if not actions:
            sources = self._inherited_sources("on_action", action_id)
            if sources:
                raise self._read_only_error("on_action", action_id, sources[0], hint="On-actions compose across files; add a hook of your own with create_on_action().")
            raise not_found("on-action", action_id, self.list_on_actions())
        candidates = list(enumerate(actions))
        if source_path is not None:
            target = resolve_mod_output_path(self.mod_root, source_path)
            candidates = [
                (index, action)
                for index, action in candidates
                if (action.path or self.mod_root / "common/on_actions/mod_on_actions.txt")
                .resolve(strict=False)
                == target
            ]
            if not candidates:
                raise NotFoundError(
                    f"On-action '{action_id}' has no occurrence in {target}.",
                    kind="on-action occurrence",
                    id=action_id,
                )
        if occurrence is None:
            if require_unique and len(candidates) != 1:
                locations = ", ".join(
                    f"{index}: {action.path or '<generated>'}"
                    for index, action in candidates
                )
                raise ValueError(
                    f"On-action '{action_id}' has {len(candidates)} compositional "
                    f"occurrences ({locations}). Specify occurrence= or source_path= "
                    "to choose one safely."
                )
            occurrence = 0
        if occurrence < 0 or occurrence >= len(candidates):
            raise NotFoundError(
                f"On-action '{action_id}' occurrence {occurrence} is out of range "
                f"for {len(candidates)} matching occurrence(s).",
                kind="on-action occurrence",
                id=occurrence,
            )
        return candidates[occurrence]

    def get_on_action(
        self,
        action_id: str,
        *,
        occurrence: int = 0,
        source_path: str | Path | None = None,
        include_vanilla: bool = True,
        default: _D | _Missing = MISSING,
    ) -> OnAction | _D:
        """Return one hook occurrence, defaulting to the first in load order.

        Args:
            default: Returned instead of raising ``NotFoundError`` when the
                hook or the chosen occurrence does not exist.

        Raises:
            NotFoundError: The hook, or the chosen occurrence, does not exist
                and no default was given.
        """

        actions = self.get_on_action_occurrences(action_id, include_vanilla=include_vanilla, default=())
        if source_path is not None and actions:
            # A path as an occurrence reports it (absolute, also of the game or
            # a base mod), or a path inside the mod or an inherited layer.
            wanted = Path(source_path)
            if not wanted.is_absolute():
                wanted = Path(str(source_path).replace("\\", "/"))
            target = (
                wanted.resolve(strict=False)
                if wanted.is_absolute()
                else resolve_mod_output_path(self.mod_root, wanted)
            )
            actions = tuple(
                action
                for action in actions
                if action.path is not None
                and (
                    action.path.resolve(strict=False) == target
                    or (
                        not wanted.is_absolute()
                        and self._inherited_relatives.get(action.path) == wanted
                    )
                )
            )
            if not actions and default is MISSING:
                raise NotFoundError(
                    f"On-action '{action_id}' has no occurrence in {source_path}.",
                    kind="on-action occurrence",
                    id=action_id,
                )
        if 0 <= occurrence < len(actions):
            return actions[occurrence]
        if default is not MISSING:
            return default
        if actions:
            raise NotFoundError(
                f"On-action '{action_id}' occurrence {occurrence} is out of range "
                f"for {len(actions)} matching occurrence(s).",
                kind="on-action occurrence",
                id=occurrence,
            )
        raise not_found("on-action", action_id, self.list_on_actions(include_vanilla=include_vanilla))

    def create_on_action(
        self,
        action_id: str,
        *,
        effect: str = "",
        events: list[str] | None = None,
        random_events: list[str] | None = None,
        path: str | Path | None = None,
        overwrite: bool = False,
    ) -> OnAction:
        """Add an occurrence of the on-action hook ``action_id`` in one file; staged until ``save()``.

        The game runs every occurrence of a hook, so the mod may add one per
        file. An occurrence in the same file counts as existing.

        Args:
            effect: Body of the ``effect`` block.
            events: Event ids fired by the hook.
            random_events: The entries of ``random_events``, flattened: a
                weight followed by an event id, such as ``["100", "my.1"]``.
            path: The file. Without it, the existing occurrence's file when
                overwriting, else ``common/on_actions/mod_on_actions.txt``.
            overwrite: Replace the occurrence in that file.

        Returns:
            The new occurrence.

        Raises:
            AlreadyExistsError: The file already has an occurrence of the hook
                and ``overwrite`` is false.
            ValueError: The id is not valid, ``path`` is outside the mod, or
                ``overwrite`` cannot tell which occurrence to replace.
        """
        action_id = require_script_id(action_id, label="on-action ID")
        _check_model_lists("create_on_action", OnAction, {"effect": effect})
        existing = self._on_action_occurrences.get(action_id, [])
        default_path = self.mod_root / "common" / "on_actions" / "mod_on_actions.txt"
        if path is None and overwrite and len(existing) > 1:
            raise ValueError(
                f"On-action '{action_id}' has multiple compositional occurrences; "
                "specify path= to choose which file to overwrite"
            )
        target = (
            self._output_path(path)
            if path is not None
            else (
                existing[0].path
                if overwrite and len(existing) == 1 and existing[0].path is not None
                else default_path
            )
        )
        target_existing = [
            action
            for action in existing
            if (action.path or default_path).resolve(strict=False) == target
        ]
        if target_existing and not overwrite:
            raise AlreadyExistsError(
                f"On-action '{action_id}' already has an occurrence in {target}. "
                "Use overwrite=True to replace that occurrence, update_on_action() "
                "to patch it, or choose another path for an additive extension."
            )
        if len(target_existing) > 1:
            raise ValueError(
                f"On-action '{action_id}' occurs multiple times in {target}; "
                "create_on_action(overwrite=True) cannot choose one safely. Use "
                "update_on_action(..., source_path=..., occurrence=...)."
            )
        replaced = target_existing[0] if target_existing else None
        if replaced is not None and replaced.path is not None:
            self._dirty_on_action_files.add(replaced.path)
        self._note_target(target)
        action = OnAction(
            id=action_id,
            effect=normalize_block_body(effect),
            events=list(events or ()),
            random_events=list(random_events or ()),
            path=target,
            touched=True,
            source_path=replaced.source_path if replaced is not None else None,
            source_occurrence=(
                replaced.source_occurrence if replaced is not None else -1
            ),
        )
        if replaced is None:
            existing.append(action)
            self._on_action_occurrences[action_id] = existing
            self._on_actions.setdefault(action_id, action)
        else:
            index = existing.index(replaced)
            existing[index] = action
            if self._on_actions.get(action_id) is replaced:
                self._on_actions[action_id] = action
        self._dirty.add("on_actions")
        self._dirty_on_actions.add(action_id)
        self._dirty_on_action_files.add(target)
        return action

    def ensure_on_action(self, action_id: str, **fields: Unpack[EnsureOnActionFields]) -> OnAction:
        """Ensure one occurrence, using the requested/default file as its identity.

        Returns:
            The created or updated occurrence.

        Raises:
            TypeError: A field name is unknown; nothing changed.
            ValueError: The hook occurs several times in the chosen file.
        """
        kwargs: dict[str, Any] = dict(fields)

        occurrences = self._on_action_occurrences.get(action_id, [])
        if occurrences:
            _check_fields("ensure_on_action", occurrences[0], kwargs, allow_path=True)
        else:
            _check_field_names(
                "ensure_on_action",
                kwargs,
                _create_arguments(self.create_on_action, skip={"action_id"}),
            )
            _check_model_lists(
                "ensure_on_action",
                OnAction,
                {
                    key: value
                    for key, value in kwargs.items()
                    if key not in {"events", "random_events"}
                },
            )
        path_arg = kwargs.get("path")
        if len(occurrences) == 1 and path_arg is None:
            return self.update_on_action(action_id, occurrence=0, **kwargs)
        if occurrences:
            target = (
                self._output_path(path_arg)
                if path_arg is not None
                else self.mod_root / "common" / "on_actions" / "mod_on_actions.txt"
            )
            matching = [
                index
                for index, action in enumerate(occurrences)
                if (
                    action.path
                    or self.mod_root / "common" / "on_actions" / "mod_on_actions.txt"
                ).resolve(strict=False)
                == target
            ]
            if len(matching) == 1:
                return self.update_on_action(action_id, occurrence=matching[0], **kwargs)
            if len(matching) > 1:
                raise ValueError(
                    f"On-action '{action_id}' occurs multiple times in {target}; "
                    "ensure_on_action() cannot choose one safely"
                )
        return self.create_on_action(action_id, **kwargs)

    def update_on_action(
        self,
        action_id: str,
        *,
        occurrence: int | None = None,
        source_path: str | Path | None = None,
        **fields: Unpack[OnActionFields],
    ) -> OnAction:
        """Patch one occurrence of an on-action hook.

        When the hook has several occurrences, pass ``occurrence=`` or
        ``source_path=`` to choose one.

        Returns:
            The updated occurrence.

        Raises:
            NotFoundError: The hook, or the chosen occurrence, does not exist.
            TypeError: A field name is unknown; nothing changed.
            ValueError: The hook has several occurrences and none was chosen.
        """
        kwargs: dict[str, Any] = dict(fields)
        _, action = self._select_on_action_occurrence(
            action_id,
            occurrence=occurrence,
            source_path=source_path,
            require_unique=True,
        )
        if "id" in kwargs:
            raise ValueError("On-action IDs are immutable; create a new on-action instead")
        _check_fields("update_on_action", action, kwargs, allow_path=True)
        old_path = action.path
        if "effect" in kwargs and isinstance(kwargs["effect"], str):
            kwargs["effect"] = normalize_block_body(kwargs["effect"])
        moved = False
        if "path" in kwargs:
            new_path = self._output_path(kwargs["path"])
            moved = old_path is None or old_path.resolve(strict=False) != new_path
            kwargs["path"] = new_path
        _set_fields(action, kwargs, allow_path=True)
        if moved:
            action.source_path = None
            action.source_occurrence = -1
        action.touched = True
        self._dirty.add("on_actions")
        self._dirty_on_actions.add(action_id)
        if old_path is not None:
            self._dirty_on_action_files.add(old_path)
        self._dirty_on_action_files.add(
            action.path or self.mod_root / "common" / "on_actions" / "mod_on_actions.txt"
        )
        return action

    def delete_on_action(
        self,
        action_id: str,
        *,
        occurrence: int | None = None,
        source_path: str | Path | None = None,
    ) -> None:
        """Stage the deletion of one occurrence of an on-action hook.

        When the hook has several occurrences, pass ``occurrence=`` or
        ``source_path=`` to choose one.

        Raises:
            NotFoundError: The hook, or the chosen occurrence, does not exist.
            ValueError: The hook has several occurrences and none was chosen.
        """
        index, action = self._select_on_action_occurrence(
            action_id,
            occurrence=occurrence,
            source_path=source_path,
            require_unique=True,
        )
        actions = self._on_action_occurrences[action_id]
        del actions[index]
        if actions:
            self._on_actions[action_id] = actions[0]
        else:
            del self._on_action_occurrences[action_id]
            del self._on_actions[action_id]
        self._dirty.add("on_actions")
        self._dirty_on_actions.discard(action_id)
        self._dirty_on_action_files.add(
            action.path or self.mod_root / "common" / "on_actions" / "mod_on_actions.txt"
        )
