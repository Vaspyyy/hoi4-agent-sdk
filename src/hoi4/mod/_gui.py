"""GUI window authoring (``interface/*.gui``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Unpack

from ..errors import AlreadyExistsError
from ..fields import EnsureGuiWindowFields, GuiWindowFields
from ..gui import GuiElement, GuiPair, GuiWindow, normalize_gui_pair
from ..paths import require_script_id, safe_file_stem
from ._core import CoreLayer
from ._shared import (
    MISSING,
    _D,
    _Missing,
    _check_field_names,
    _check_fields,
    _check_model_lists,
    _create_arguments,
    _set_fields,
)

_VALID_WINDOW_KINDS = frozenset({"containerWindowType", "windowType"})


class GuiLayer(CoreLayer):
    """GUI window authoring (``interface/*.gui``)."""

    # ── GUI Windows ──────────────────────────────────────────────

    def list_gui_windows(self, *, include_vanilla: bool = False) -> list[str]:
        """Return the sorted names of the mod's GUI windows (or all visible ones)."""
        return self._listed("gui_window", self._gui_windows, include_vanilla=include_vanilla)

    def get_gui_window(
        self,
        window_name: str,
        *,
        include_vanilla: bool = True,
        default: _D | _Missing = MISSING,
    ) -> GuiWindow | _D:
        """Return the GUI window ``window_name``.

        Args:
            default: Returned instead of raising ``NotFoundError`` when it
                does not exist. Without it, a missing name raises.

        Raises:
            NotFoundError: No GUI window has this name.
        """
        return self._lookup(
            "gui_window",
            self._gui_windows,
            window_name,
            include_vanilla=include_vanilla,
            default=default,
        )

    def _gui_output_path(self, path: str | Path) -> Path:
        target = self._output_path(path)
        if target.suffix.lower() != ".gui":
            raise ValueError(f"GUI window path must use the .gui extension: {path!r}")
        if not target.is_relative_to(self.mod_root / "interface"):
            raise ValueError(f"GUI window path must live under interface/: {path!r}")
        return target

    def create_gui_window(
        self,
        name: str,
        *,
        kind: str = "containerWindowType",
        position: GuiPair | None = None,
        size: GuiPair | None = None,
        orientation: str = "",
        origo: str = "",
        moveable: bool | None = None,
        clipping: bool | None = None,
        fade_time: int | float | None = None,
        fade_type: str = "",
        click_to_front: bool | None = None,
        show_sound: str = "",
        hide_sound: str = "",
        elements: Sequence[GuiElement] | None = None,
        extra: Mapping[str, str | int | float | bool] | None = None,
        path: str | Path | None = None,
        overwrite: bool = False,
    ) -> GuiWindow:
        """Create a GUI ``containerWindowType`` in ``interface/<name>.gui``; staged until ``save()``.

        Args:
            name: The window's ``name`` identifier.
            kind: ``"containerWindowType"`` (default) or ``"windowType"``.
            position: Optional ``(x, y)`` pair; coordinates may be ints or strings
                such as ``"@VAR"``.
            size: Optional ``(width, height)`` pair; coordinates may be ints or
                strings such as ``"100%"``.
            orientation: Optional HOI4 orientation (for example ``"UPPER_LEFT"``
                or ``"CENTER"``).
            origo: Optional HOI4 origo (for example ``"center"``).
            moveable: Optional ``moveable = yes/no`` flag.
            clipping: Optional ``clipping = yes/no`` flag.
            fade_time: Optional ``fade_time`` duration.
            fade_type: Optional ``fade_type`` easing name.
            click_to_front: Optional ``click_to_front = yes/no`` flag.
            show_sound: Optional sound played when the window opens.
            hide_sound: Optional sound played when the window closes.
            elements: Child ``GuiElement`` controls in draw order (including
                ``background``, ``iconType``, ``buttonType``, ``instantTextBoxType``,
                ``gridboxType``, ``OverlappingElementsBoxType``, or nested containers).
            extra: Optional extra window-level scalar properties.
            path: Output ``.gui`` path under ``interface/``. Defaults to
                ``interface/<name>.gui``.
            overwrite: Replace an existing window with this name.

        Returns:
            The new ``GuiWindow``.

        Raises:
            AlreadyExistsError: A window with this name exists and ``overwrite`` is false.
            TypeError: ``elements`` contains a non-``GuiElement`` item or a
                non-nullable string field received ``None``.
            ValueError: The name, kind, coordinates, or ``path`` are invalid.
        """
        window_name = require_script_id(name, label="GUI window name")
        if kind not in _VALID_WINDOW_KINDS:
            raise ValueError(
                f"GUI window kind must be one of {sorted(_VALID_WINDOW_KINDS)}, got {kind!r}"
            )
        checked: dict[str, Any] = {
            "kind": kind,
            "orientation": orientation,
            "origo": origo,
            "fade_type": fade_type,
            "show_sound": show_sound,
            "hide_sound": hide_sound,
            "elements": list(elements) if elements is not None else [],
        }
        _check_model_lists("create_gui_window", GuiWindow, checked)
        normalized_position = (
            normalize_gui_pair(position, label="position") if position is not None else None
        )
        normalized_size = (
            normalize_gui_pair(size, label="size") if size is not None else None
        )
        existing = self._gui_windows.get(window_name)
        if existing is not None and not overwrite:
            raise AlreadyExistsError(f"GUI window '{window_name}' already exists")
        if path is not None:
            target = self._gui_output_path(path)
        elif existing is not None and existing.path is not None:
            target = existing.path
        else:
            target = self.mod_root / "interface" / f"{safe_file_stem(window_name)}.gui"
        self._note_target(target)
        if existing is not None and existing.path is not None:
            self._dirty_gui_files.add(existing.path)
        window = GuiWindow(
            name=window_name,
            kind=kind,
            position=normalized_position,
            size=normalized_size,
            orientation=orientation,
            origo=origo,
            moveable=moveable,
            clipping=clipping,
            fade_time=fade_time,
            fade_type=fade_type,
            click_to_front=click_to_front,
            show_sound=show_sound,
            hide_sound=hide_sound,
            elements=checked["elements"],
            extra=dict(extra or {}),
            path=target,
            touched_fields={
                "kind",
                "position",
                "size",
                "orientation",
                "origo",
                "moveable",
                "clipping",
                "fade_time",
                "fade_type",
                "click_to_front",
                "show_sound",
                "hide_sound",
                "elements",
                "extra",
            },
        )
        self._gui_windows[window_name] = window
        self._gui_window_sources[window_name] = target
        self._dirty_gui_windows.add(window_name)
        self._dirty_gui_files.add(target)
        self._dirty.add("gui")
        return window

    def update_gui_window(
        self,
        window_name: str,
        **fields: Unpack[GuiWindowFields],
    ) -> GuiWindow:
        """Patch fields of an existing mod GUI window in place.

        Returns:
            The updated ``GuiWindow``.

        Raises:
            NotFoundError: No GUI window has this name.
            ReadOnlyError: The window belongs to the game or a base mod; call
                ``load_inherited_content()`` first.
            TypeError: A field name is unknown or a value has the wrong type;
                nothing changed.
            ValueError: ``name`` is passed, or ``kind``/``position``/``size``/``path``
                is invalid.
        """
        kwargs: dict[str, Any] = dict(fields)
        window = self._mod_definition("gui_window", self._gui_windows, window_name)
        forbidden = {"name", "raw_block", "touched_fields"} & set(kwargs)
        if forbidden:
            raise ValueError(f"Immutable/internal GUI window fields: {sorted(forbidden)}")
        _check_fields("update_gui_window", window, kwargs, allow_path=True)
        if "kind" in kwargs and kwargs["kind"] not in _VALID_WINDOW_KINDS:
            raise ValueError(
                f"GUI window kind must be one of {sorted(_VALID_WINDOW_KINDS)}, got {kwargs['kind']!r}"
            )
        if "position" in kwargs and kwargs["position"] is not None:
            kwargs["position"] = normalize_gui_pair(kwargs["position"], label="position")
        if "size" in kwargs and kwargs["size"] is not None:
            kwargs["size"] = normalize_gui_pair(kwargs["size"], label="size")
        if "extra" in kwargs:
            if not isinstance(kwargs["extra"], Mapping):
                raise TypeError(
                    f"update_gui_window(): extra must be a mapping, got {type(kwargs['extra']).__name__}"
                )
            kwargs["extra"] = dict(kwargs["extra"])
        old_path = window.path
        if "path" in kwargs:
            kwargs["path"] = self._gui_output_path(kwargs["path"])
        touched_fields = set(kwargs) - {"path"}
        _set_fields(window, kwargs, allow_path=True, method="update_gui_window")
        window.touched_fields.update(touched_fields)
        if old_path is not None:
            self._dirty_gui_files.add(old_path)
        if window.path is not None:
            self._dirty_gui_files.add(window.path)
            self._gui_window_sources[window_name] = window.path
        self._dirty_gui_windows.add(window_name)
        self._dirty.add("gui")
        return window

    def ensure_gui_window(
        self,
        name: str,
        **fields: Unpack[EnsureGuiWindowFields],
    ) -> GuiWindow:
        """Create a GUI window if missing, otherwise update the existing mod window.

        Returns:
            The created or updated ``GuiWindow``.

        Raises:
            ReadOnlyError: Only the game or a base mod defines ``name``.
            TypeError: A field name is unknown or a value has the wrong type;
                nothing changed.
            ValueError: The name, kind, coordinates, or ``path`` are invalid.
        """
        kwargs: dict[str, Any] = dict(fields)
        existing = self.get_gui_window(name, include_vanilla=False, default=None)
        if existing is None:
            self._refuse_inherited("gui_window", name)
            _check_field_names(
                "ensure_gui_window",
                kwargs,
                _create_arguments(self.create_gui_window, skip={"name"}),
            )
            _check_model_lists("ensure_gui_window", GuiWindow, kwargs)
            return self.create_gui_window(name, **kwargs)
        forbidden = {"name", "raw_block", "touched_fields"} & set(kwargs)
        if forbidden:
            raise ValueError(f"Immutable/internal GUI window fields: {sorted(forbidden)}")
        _check_fields("ensure_gui_window", existing, kwargs, allow_path=True)
        return self.update_gui_window(name, **kwargs)

    def delete_gui_window(self, window_name: str) -> None:
        """Stage the deletion of a GUI window, keeping the rest of its file.

        Raises:
            NotFoundError: No GUI window has this name.
            ReadOnlyError: Only the game or a base mod defines ``window_name``.
        """
        window = self._mod_definition("gui_window", self._gui_windows, window_name)
        del self._gui_windows[window_name]
        self._gui_window_sources.pop(window_name, None)
        if window.path is not None:
            self._dirty_gui_files.add(window.path)
        self._dirty_gui_windows.add(window_name)
        self._dirty.add("gui")
