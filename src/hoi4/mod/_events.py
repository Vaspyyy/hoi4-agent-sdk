"""Event authoring."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import copy
from pathlib import Path
from typing import Any, Unpack

from ..fields import EnsureEventFields, EventFields, EventOptionFields
from ..events import event_namespace
from ..paths import (
    require_event_namespace,
    require_script_id,
)
from ..script import (
    normalize_block_body,
)
from ..script_references import event_key
from ..types import (
    Event,
    EventOption,
    EventText,
)
from ..errors import AlreadyExistsError, NotFoundError, already_exists, not_found
from ._core import CoreLayer
from ._shared import MISSING, _D, _Missing
from ._shared import (
    _check_field_names,
    _check_fields,
    _check_model,
    _check_model_lists,
    _create_arguments,
    _require_items,
    _set_fields,
)


def _infer_event_namespace(event_id: str) -> str | None:
    """The namespace an event id needs: everything before its last dot.

    ``my_mod.news.1`` needs ``add_namespace = my_mod.news``.
    A dotted id whose namespace cannot be declared raises ``ValueError``.
    """

    if "." not in event_id:
        return None
    return require_event_namespace(event_namespace(event_id))


def _normalize_event_option(option: EventOption) -> EventOption:
    option.trigger = normalize_block_body(option.trigger)
    option.ai_chance = normalize_block_body(option.ai_chance)
    return option


_EVENT_TEXT_LISTS = ("conditional_titles", "conditional_descriptions")


def _validate_event_scalars(method: str, kwargs: Mapping[str, Any]) -> None:
    if "timeout_days" in kwargs and kwargs["timeout_days"] is not None:
        val = kwargs["timeout_days"]
        if isinstance(val, bool) or not isinstance(val, int):
            raise TypeError(
                f"{method}(): timeout_days must be an int or None, got {type(val).__name__}"
            )
    for flag in ("hidden", "major"):
        if flag in kwargs and kwargs[flag] is not None:
            val = kwargs[flag]
            if not isinstance(val, bool):
                raise TypeError(
                    f"{method}(): {flag} must be a bool or None, got {type(val).__name__}"
                )


def _normalize_conditional_texts(
    method: str, kwargs: dict[str, Any], lists: tuple[str, ...]
) -> None:
    """Turn the entries of a conditional text list into ``EventText`` objects.

    An entry is an ``EventText``, a ``(text, trigger)`` pair or a dict with
    ``text``; ``None`` for the list clears it. Call it before the field
    check, which wants ``EventText`` objects.
    """

    for conditional in lists:
        if conditional in kwargs:
            kwargs[conditional] = _event_texts(method, conditional, kwargs[conditional])


def _event_texts(method: str, name: str, entries: object) -> list[EventText]:
    if entries is None:
        return []
    if isinstance(entries, (str, bytes, dict)) or not isinstance(entries, Iterable):
        raise TypeError(f"{method}(): {name} must be a list, got {type(entries).__name__}")
    texts: list[EventText] = []
    for entry in entries:
        pair = isinstance(entry, (tuple, list)) and len(entry) == 2
        if not (isinstance(entry, EventText) or pair or (isinstance(entry, dict) and "text" in entry)):
            raise TypeError(
                f"{method}(): {name} must hold EventText objects, (text, trigger) pairs "
                f"or dicts with 'text', got {type(entry).__name__}"
            )
        texts.append(_event_text(entry))
    return texts


def _event_text(entry: EventText | tuple[str, str] | dict[str, str]) -> EventText:
    if isinstance(entry, EventText):
        return EventText(entry.text, normalize_block_body(entry.trigger))
    if isinstance(entry, dict):
        return EventText(str(entry["text"]), normalize_block_body(str(entry.get("trigger", ""))))
    text, trigger = entry
    return EventText(text, normalize_block_body(trigger))


class EventsLayer(CoreLayer):
    """Event authoring."""

    # ── Events ──────────────────────────────────────────────────

    def list_events(self, *, include_vanilla: bool = False) -> list[str]:
        """Return the sorted ids of the mod's events.

        Args:
            include_vanilla: Also list the events of the base mods and the
                game: every id that ``get_event()`` finds.
        """
        return self._listed("event", self._events, include_vanilla=include_vanilla)

    def _resolve_mod_event_id(self, event_id: str) -> str | None:
        """Return the stored mod event id matching ``event_id`` (namespace case-insensitively)."""

        if event_id in self._events:
            return event_id
        if not isinstance(event_id, str) or "." not in event_id:
            return None
        folded = event_key(event_id)
        for existing_id in self._events:
            if event_key(existing_id) == folded:
                return existing_id
        return None

    def _resolve_inherited_event_id(self, event_id: str) -> str | None:
        """Return a visible inherited event id matching ``event_id`` (namespace case-insensitively)."""

        if self._inherited_sources("event", event_id):
            return event_id
        if not isinstance(event_id, str) or "." not in event_id:
            return None
        folded = event_key(event_id)
        for candidate in sorted(self._inherited_index_of("event")):
            if event_key(candidate) == folded and self._inherited_sources("event", candidate):
                return candidate
        return None

    def _event_output_path(self, event_id: str, event: Event) -> Path:
        return (
            event.path
            or self.mod_root
            / "events"
            / f"{self._event_namespaces.get(event_id) or 'mod'}_events.txt"
        )

    def _event_file_shadows_inherited(self, path: Path) -> bool:
        """Whether creating a new event file at ``path`` would hide an inherited file."""

        if path in self._original_files:
            return False
        resolved = path.resolve(strict=False)
        if any(
            event.path is not None and event.path.resolve(strict=False) == resolved
            for event in self._events.values()
        ):
            return False
        return self._shadows_inherited(path)

    def _default_event_file(self, namespace: str | None) -> Path:
        """Choose the event file for ``namespace`` without shadowing an inherited file."""

        stem = namespace or "mod"
        candidate = self.mod_root / "events" / f"{stem}_events.txt"
        if not self._event_file_shadows_inherited(candidate):
            return candidate
        candidate = self.mod_root / "events" / f"{stem}_mod_events.txt"
        suffix = 2
        while self._event_file_shadows_inherited(candidate):
            candidate = self.mod_root / "events" / f"{stem}_mod_{suffix}_events.txt"
            suffix += 1
        return candidate

    def _check_event_target_namespace(
        self,
        event_id: str,
        target_path: Path,
        *,
        effective_namespace: str | None = None,
    ) -> None:
        """Refuse moving an event into a mod file that already uses another namespace."""

        src_ns = (
            effective_namespace
            if effective_namespace is not None
            else (event_namespace(event_id) or self._event_namespaces.get(event_id))
        )
        if not src_ns:
            return
        resolved_target = target_path.resolve(strict=False)
        existing_namespaces: list[str] = []
        file_ns = self._event_file_namespaces.get(target_path)
        if file_ns is None:
            for known_path, known_ns in self._event_file_namespaces.items():
                if known_path.resolve(strict=False) == resolved_target and known_ns:
                    file_ns = known_ns
                    break
        if file_ns:
            existing_namespaces.append(file_ns)
        for other_id, other_event in self._events.items():
            if other_id == event_id:
                continue
            if self._event_output_path(other_id, other_event).resolve(strict=False) != resolved_target:
                continue
            other_ns = event_namespace(other_id) or self._event_namespaces.get(other_id)
            if other_ns:
                existing_namespaces.append(other_ns)
        for existing_ns in existing_namespaces:
            if existing_ns.lower() != src_ns.lower():
                raise ValueError(
                    f"Cannot move event '{event_id}' (namespace '{src_ns}') into "
                    f"{target_path}, which already uses namespace '{existing_ns}'."
                )

    def get_event(
        self,
        event_id: str,
        *,
        include_vanilla: bool = True,
        default: _D | _Missing = MISSING,
    ) -> Event | _D:
        """Return the event ``event_id``: the mod's, else a base mod's, else the game's.

        An event of a base mod or the game is a copy to read: changing it
        changes nothing. To edit one, copy its file into the mod with
        ``load_inherited_content()`` (the edit's ``ReadOnlyError`` names it).

        Args:
            include_vanilla: Look at the base mods and the game too. With
                ``False`` only the mod's events count.
            default: Returned instead of raising ``NotFoundError`` when it
                does not exist. Without it, a missing id raises.

        Raises:
            NotFoundError: No event has this id.
        """
        if event_id is None:
            raise TypeError("Lookup ID cannot be None")
        resolved = self._resolve_mod_event_id(event_id)
        if resolved is not None:
            return self._events[resolved]
        if include_vanilla:
            inherited_id = self._resolve_inherited_event_id(event_id)
            if inherited_id is not None:
                inherited: Event | None = self._inherited_definition("event", inherited_id)
                if inherited is not None:
                    return inherited
        if default is not MISSING:
            return default
        return self._lookup(
            "event", self._events, event_id, include_vanilla=include_vanilla, default=default
        )

    def _mod_event(self, event_id: str) -> Event:
        """The mod's event ``event_id``, which an edit may change."""
        resolved = self._resolve_mod_event_id(event_id)
        if resolved is not None:
            return self._events[resolved]
        inherited_id = self._resolve_inherited_event_id(event_id)
        return self._mod_definition("event", self._events, inherited_id or event_id)

    def create_event(
        self,
        event_id: str,
        *,
        title: str = "",
        description: str = "",
        event_type: str = "country_event",
        picture: str = "GFX_report_event_generic",
        is_triggered_only: bool = False,
        fire_only_once: bool | None = None,
        trigger: str = "",
        immediate: str = "",
        mean_time_to_happen: str = "",
        options: list[EventOption] | None = None,
        overwrite: bool = False,
        conditional_titles: list[EventText] | None = None,
        conditional_descriptions: list[EventText] | None = None,
        timeout_days: int | None = None,
        hidden: bool | None = None,
        major: bool | None = None,
    ) -> Event:
        """Create an event; staged until ``save()``.

        ``conditional_titles``/``conditional_descriptions`` add
        ``title = { text = ... trigger = { ... } }`` entries, shown before the
        plain ``title``/``description`` fallback. The event goes into the
        file of its namespace (the id before the last dot).

        Args:
            title: The title's localisation key. Defaults to ``<event_id>.t``
                unless ``hidden=True``.
            description: The description's localisation key. Defaults to
                ``<event_id>.d`` unless ``hidden=True``.
            event_type: ``"country_event"``, ``"news_event"`` or
                ``"state_event"`` and the like.
            trigger: Body of the ``trigger`` block; ``immediate`` and
                ``mean_time_to_happen`` likewise.
            options: Without any, one empty option ``<event_id>.a`` (or no
                options when ``hidden=True``).
            overwrite: Replace an existing event of this id.
            timeout_days: Optional ``timeout_days`` scalar (days before auto-closing).
            hidden: Optional ``hidden = yes/no`` flag.
            major: Optional ``major = yes/no`` flag (e.g., global ``news_event``).

        Returns:
            The new event.

        Raises:
            TypeError: ``options`` holds something that is not an ``EventOption``; nothing changed.
            AlreadyExistsError: The id exists and ``overwrite`` is false.
            ValueError: The id is not a valid script id or its dotted namespace
                cannot be declared.
        """
        event_id = require_script_id(event_id, label="event ID")
        inferred_namespace = _infer_event_namespace(event_id)
        _check_model_lists(
            "create_event",
            Event,
            {
                "title": title,
                "description": description,
                "event_type": event_type,
                "picture": picture,
                "is_triggered_only": is_triggered_only,
                "trigger": trigger,
                "immediate": immediate,
                "mean_time_to_happen": mean_time_to_happen,
            },
        )
        _validate_event_scalars(
            "create_event",
            {"timeout_days": timeout_days, "hidden": hidden, "major": major},
        )
        if options is not None:
            options = _require_items("create_event", "options", options, (EventOption,))
        titles = _event_texts("create_event", "conditional_titles", conditional_titles)
        descriptions = _event_texts(
            "create_event", "conditional_descriptions", conditional_descriptions
        )
        existing_id = self._resolve_mod_event_id(event_id)
        existing = self._events.get(existing_id) if existing_id is not None else None
        if existing is not None and not overwrite:
            as_existing = f" as '{existing_id}'" if existing_id != event_id else ""
            raise AlreadyExistsError(
                f"Event '{event_id}' already exists{as_existing}. Use overwrite=True to replace it, "
                "or update_event()/update_event_option() to patch it."
            )
        existing_namespace = (
            self._event_namespaces.get(existing_id) if existing_id is not None else None
        )
        resolved_namespace = (
            existing_namespace if existing_namespace is not None else inferred_namespace
        )
        if existing is not None:
            event_path = existing.path
        else:
            canonical_default = (
                self.mod_root / "events" / f"{resolved_namespace or 'mod'}_events.txt"
            )
            chosen_default = self._default_event_file(resolved_namespace)
            event_path = chosen_default if chosen_default != canonical_default else None
        if existing is not None and existing_id is not None and existing_id != event_id:
            self._dirty_event_files.add(self._event_output_path(existing_id, existing))
            del self._events[existing_id]
            self._event_namespaces.pop(existing_id, None)
            self._dirty_events.discard(existing_id)
        resolved_options = (
            options
            if options is not None
            else ([] if hidden is True else [EventOption(name=f"{event_id}.a", effect="")])
        )
        event = Event(
            id=event_id,
            title=title if hidden is True else (title or f"{event_id}.t"),
            description=description if hidden is True else (description or f"{event_id}.d"),
            event_type=event_type,
            picture=picture,
            is_triggered_only=is_triggered_only,
            fire_only_once=fire_only_once,
            trigger=normalize_block_body(trigger),
            immediate=normalize_block_body(immediate),
            mean_time_to_happen=normalize_block_body(mean_time_to_happen),
            options=[
                _normalize_event_option(copy.deepcopy(option))
                for option in resolved_options
            ],
            path=event_path,
            touched=True,
            conditional_titles=titles,
            conditional_descriptions=descriptions,
            timeout_days=timeout_days,
            hidden=hidden,
            major=major,
        )
        self._events[event_id] = event
        self._event_namespaces[event_id] = resolved_namespace
        self._dirty.add("events")
        self._dirty_events.add(event_id)
        return event

    def ensure_event(self, event_id: str, **fields: Unpack[EnsureEventFields]) -> Event:
        """Create an event if missing, otherwise patch the existing event.

        Returns:
            The created or updated event.

        Raises:
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        existing = self.get_event(event_id, include_vanilla=False, default=None)
        if existing is None:
            inherited_id = self._resolve_inherited_event_id(event_id)
            self._refuse_inherited("event", inherited_id or event_id)
        if existing is not None:
            _normalize_conditional_texts("ensure_event", kwargs, _EVENT_TEXT_LISTS)
            _check_fields("ensure_event", existing, kwargs, allow_path=True)
            return self.update_event(existing.id, **kwargs)
        _check_field_names(
            "ensure_event", kwargs, _create_arguments(self.create_event, skip={"event_id"})
        )
        _check_model_lists(
            "ensure_event",
            Event,
            {
                key: value
                for key, value in kwargs.items()
                if key not in {"options", "conditional_titles", "conditional_descriptions"}
            },
        )
        return self.create_event(event_id, **kwargs)

    def update_event(self, event_id: str, **fields: Unpack[EventFields]) -> Event:
        """Patch fields of an event; only the changed fields are rewritten on save.

        ``title`` and ``description`` are the plain keys the game falls back
        to. Setting one leaves the conditional alternatives alone; change
        those with ``conditional_titles`` / ``conditional_descriptions``
        (an empty list removes them). ``path=`` moves the event to another file.

        Returns:
            The updated event.

        Raises:
            NotFoundError: No event has this id.
            TypeError: A field name is unknown; nothing changed.
            ValueError: The move target already uses another namespace.
        """
        kwargs: dict[str, Any] = dict(fields)
        event = self._mod_event(event_id)
        canonical_id = event.id
        if "id" in kwargs:
            raise ValueError("Event IDs are immutable; create a new event instead")
        _normalize_conditional_texts("update_event", kwargs, _EVENT_TEXT_LISTS)
        _check_fields("update_event", event, kwargs, allow_path=True)
        _validate_event_scalars("update_event", kwargs)
        old_path = self._event_output_path(canonical_id, event)
        if "path" in kwargs:
            target_path = self._output_path(kwargs["path"])
            self._check_event_target_namespace(canonical_id, target_path)
            kwargs["path"] = target_path
        for key in ("trigger", "immediate", "mean_time_to_happen"):
            if key in kwargs and isinstance(kwargs[key], str):
                kwargs[key] = normalize_block_body(kwargs[key])
        if "options" in kwargs and isinstance(kwargs["options"], list):
            kwargs["options"] = [
                _normalize_event_option(copy.deepcopy(option))
                for option in kwargs["options"]
            ]
        _set_fields(event, kwargs, allow_path=True)
        event.touched_fields.update(kwargs)
        event.touched = True
        self._dirty_event_files.add(old_path)
        self._dirty_event_files.add(self._event_output_path(canonical_id, event))
        self._dirty.add("events")
        self._dirty_events.add(canonical_id)
        return event

    def delete_event(self, event_id: str) -> None:
        """Stage the deletion of an event and its namespace mapping.

        Raises:
            NotFoundError: No event has this id.
        """
        event = self._mod_event(event_id)
        canonical_id = event.id
        old_path = self._event_output_path(canonical_id, event)
        self._dirty_event_files.add(old_path)
        del self._events[canonical_id]
        self._event_namespaces.pop(canonical_id, None)
        self._dirty.add("events")
        self._dirty_events.discard(canonical_id)

    def set_event_namespace(self, event_id: str, namespace: str) -> None:
        """Move an event to ``events/<namespace>_events.txt``.

        A dotted event ID keeps its own namespace declaration so saving does
        not emit an ``add_namespace`` that disagrees with the event ID.

        Raises:
            NotFoundError: No event has this id.
            ValueError: ``namespace`` is not a valid namespace or the target
                file already uses another namespace.
        """
        event = self._mod_event(event_id)
        canonical_id = event.id
        namespace = require_event_namespace(namespace)
        old_path = self._event_output_path(canonical_id, event)
        effective_namespace = event_namespace(canonical_id) or namespace
        target_path = self._default_event_file(namespace)
        self._check_event_target_namespace(
            canonical_id, target_path, effective_namespace=effective_namespace
        )
        event.path = target_path
        event.touched = True
        self._dirty_event_files.update({old_path, event.path})
        self._event_namespaces[canonical_id] = effective_namespace
        self._dirty.add("events")
        self._dirty_events.add(canonical_id)

    def add_event_option(self, event_id: str, option: EventOption) -> EventOption:
        """Append an independent copy of ``option`` to an event.

        Returns:
            The added option.

        Raises:
            TypeError: ``option`` is not an ``EventOption``; nothing changed.
            NotFoundError: No event has this id.
            AlreadyExistsError: The event already has an option with this name.
        """
        event = self._mod_event(event_id)
        canonical_id = event.id
        _check_model("add_event_option", option, "option", (EventOption,))
        if option.name and any(existing.name == option.name for existing in event.options):
            raise already_exists(
                "event option",
                option.name,
                hint=f"It is in event '{canonical_id}'; use update_event_option() to change it.",
            )
        added = _normalize_event_option(copy.deepcopy(option))
        added.touched = True
        event.options.append(added)
        event.touched = True
        self._dirty.add("events")
        self._dirty_events.add(canonical_id)
        return added

    def update_event_option(self, event_id: str, option: int | str, **fields: Unpack[EventOptionFields]) -> EventOption:
        """Patch one option of an event, chosen by zero-based index or by name.

        Returns:
            The updated option.

        Raises:
            NotFoundError: The event or the option does not exist.
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        event = self._mod_event(event_id)
        canonical_id = event.id
        event_option: EventOption | None
        if isinstance(option, int):
            if option < 0 or option >= len(event.options):
                raise NotFoundError(
                    f"Event '{canonical_id}' has no option {option} "
                    f"({len(event.options)} options).",
                    kind="event option",
                    id=option,
                )
            event_option = event.options[option]
        else:
            event_option = next(
                (candidate for candidate in event.options if candidate.name == option), None
            )
            if event_option is None:
                raise not_found(
                    "event option",
                    option,
                    (candidate.name for candidate in event.options if candidate.name),
                    where=f"event '{canonical_id}'",
                )
        _normalize_conditional_texts("update_event_option", kwargs, ("conditional_names",))
        _check_fields("update_event_option", event_option, kwargs)
        for key in ("trigger", "ai_chance"):
            if key in kwargs and isinstance(kwargs[key], str):
                kwargs[key] = normalize_block_body(kwargs[key])
        assert event_option is not None
        _set_fields(event_option, kwargs)
        _normalize_event_option(event_option)
        event_option.touched = True
        event.touched = True
        self._dirty.add("events")
        self._dirty_events.add(canonical_id)
        return event_option
