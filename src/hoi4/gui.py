"""Source-preserving support for HOI4 ``interface/*.gui`` files."""

from __future__ import annotations

import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .patching import (
    AssignmentSpan,
    append_assignment,
    replace_assignment,
    replace_assignment_body,
    top_level_assignments,
)
from .script import pdx_string, pdx_value
from .syntax import Block, Document, Scalar, parse, require_entry, require_well_formed
from .textio import read_text

_WINDOW_BLOCK_KEYS = frozenset({"containerwindowtype", "windowtype"})

_WINDOW_META_BLOCKS = frozenset({
    "position",
    "size",
    "margin",
    "show_position",
    "hide_position",
    "background_margin",
    "pdx_tooltip_anchor",
})

_ELEMENT_META_BLOCKS = frozenset({
    "position",
    "size",
    "slotsize",
    "bordersize",
    "margin",
    "padding",
    "max_slots",
    "show_position",
    "hide_position",
    "background_margin",
    "pdx_tooltip_anchor",
})

_GUI_WINDOW_FIELDS = frozenset({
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
})

_WINDOW_SCALAR_MAP: dict[str, tuple[str, str]] = {
    "orientation": ("orientation", "str"),
    "origo": ("origo", "str"),
    "moveable": ("moveable", "bool"),
    "clipping": ("clipping", "bool"),
    "fade_time": ("fade_time", "number"),
    "fade_type": ("fade_type", "str"),
    "click_to_front": ("click_to_front", "bool"),
    "show_sound": ("show_sound", "str"),
    "hide_sound": ("hide_sound", "str"),
}

_ELEMENT_SCALAR_MAP: dict[str, tuple[str, str]] = {
    "name": ("name", "str"),
    "spritetype": ("sprite_type", "str"),
    "quadtexturesprite": ("quad_texture_sprite", "str"),
    "text": ("text", "str"),
    "font": ("font", "str"),
    "buttontext": ("button_text", "str"),
    "buttonfont": ("button_font", "str"),
    "format": ("format", "str"),
    "orientation": ("orientation", "str"),
    "origo": ("origo", "str"),
    "maxwidth": ("max_width", "dim"),
    "maxheight": ("max_height", "dim"),
    "pdx_tooltip": ("pdx_tooltip", "str"),
    "pdx_tooltip_delayed": ("pdx_tooltip_delayed", "str"),
    "clicksound": ("clicksound", "str"),
    "oversound": ("oversound", "str"),
    "shortcut": ("shortcut", "str"),
    "frame": ("frame", "int"),
    "scale": ("scale", "float"),
    "spacing": ("spacing", "number"),
    "alwaystransparent": ("alwaystransparent", "bool"),
    "centerposition": ("centerposition", "bool"),
    "fixedsize": ("fixedsize", "bool"),
    "multiline": ("multiline", "bool"),
    "vertical_alignment": ("vertical_alignment", "str"),
    "max_slots_horizontal": ("max_slots_horizontal", "int"),
    "max_slots_vertical": ("max_slots_vertical", "int"),
    "add_horizontal": ("add_horizontal", "bool"),
    "clipping": ("clipping", "bool"),
    "moveable": ("moveable", "bool"),
}

_KNOWN_CHILD_ELEMENT_KEYS = frozenset({
    "background",
    "buttontype",
    "checkboxtype",
    "containerwindowtype",
    "dropdownboxtype",
    "editboxtype",
    "extendedscrollbartype",
    "gridboxtype",
    "guibuttontype",
    "icontype",
    "instanttextboxtype",
    "listboxtype",
    "overlappingelementsboxtype",
    "positiontype",
    "scrollbartype",
    "smoothlistboxtype",
    "textboxtype",
    "windowtype",
})

GuiCoord = int | str
GuiPair = tuple[GuiCoord, GuiCoord]


@dataclass
class GuiElement:
    """One child control inside a HOI4 ``containerWindowType`` or ``windowType``.

    ``kind`` names the Clausewitz block key (for example ``"iconType"``,
    ``"buttonType"``, ``"instantTextBoxType"``, ``"gridboxType"``,
    ``"OverlappingElementsBoxType"``, ``"background"`` or a nested
    ``"containerWindowType"``). Unmodeled scalar fields stay in ``extra`` and
    unmodeled nested non-element blocks stay in ``extra_blocks``.
    """

    kind: str
    name: str = ""
    position: GuiPair | None = None
    size: GuiPair | None = None
    slotsize: GuiPair | None = None
    sprite_type: str = ""
    quad_texture_sprite: str = ""
    text: str = ""
    font: str = ""
    button_text: str = ""
    button_font: str = ""
    format: str = ""
    orientation: str = ""
    origo: str = ""
    max_width: int | str | None = None
    max_height: int | str | None = None
    pdx_tooltip: str = ""
    pdx_tooltip_delayed: str = ""
    clicksound: str = ""
    oversound: str = ""
    shortcut: str = ""
    frame: int | None = None
    scale: float | None = None
    spacing: int | float | None = None
    alwaystransparent: bool | None = None
    centerposition: bool | None = None
    fixedsize: bool | None = None
    multiline: bool | None = None
    vertical_alignment: str = ""
    border_size: GuiPair | None = None
    max_slots_horizontal: int | None = None
    max_slots_vertical: int | None = None
    add_horizontal: bool | None = None
    clipping: bool | None = None
    moveable: bool | None = None
    elements: list[GuiElement] = field(default_factory=list)
    extra: dict[str, str | int | float | bool] = field(default_factory=dict)
    extra_blocks: list[tuple[str, str]] = field(default_factory=list)
    raw_block: str = ""

    def element_names(self) -> set[str]:
        """Return this element's name (when set) and every nested descendant name."""

        names: set[str] = set()
        if self.name:
            names.add(self.name)
        for child in self.elements:
            names.update(child.element_names())
        return names

    def sprite_references(self) -> list[tuple[str, str, str]]:
        """Return static ``(element_name, field_key, sprite_name)`` references."""

        refs: list[tuple[str, str, str]] = []
        for field_key, value in (
            ("spriteType", self.sprite_type),
            ("quadTextureSprite", self.quad_texture_sprite),
        ):
            cleaned = value.strip()
            if _is_static_sprite_ref(cleaned):
                refs.append((self.name, field_key, cleaned))
        for key, raw_value in self.extra.items():
            if key.lower() in {"spritetype", "quadtexturesprite"} and isinstance(raw_value, str):
                cleaned = raw_value.strip()
                if _is_static_sprite_ref(cleaned):
                    refs.append((self.name, key, cleaned))
        for child in self.elements:
            refs.extend(child.sprite_references())
        return refs


@dataclass
class GuiWindow:
    """One top-level ``containerWindowType`` (or ``windowType``) in ``interface/*.gui``.

    ``elements`` holds child controls in draw order (including ``background``
    blocks and nested ``containerWindowType`` containers). ``path``,
    ``raw_block`` and ``touched_fields`` are bookkeeping fields.
    """

    name: str
    kind: str = "containerWindowType"
    position: GuiPair | None = None
    size: GuiPair | None = None
    orientation: str = ""
    origo: str = ""
    moveable: bool | None = None
    clipping: bool | None = None
    fade_time: int | float | None = None
    fade_type: str = ""
    click_to_front: bool | None = None
    show_sound: str = ""
    hide_sound: str = ""
    elements: list[GuiElement] = field(default_factory=list)
    extra: dict[str, str | int | float | bool] = field(default_factory=dict)
    path: Path | None = None
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set)

    def element_names(self) -> set[str]:
        """Return every named child element inside this window, recursively."""

        names: set[str] = set()
        for element in self.elements:
            names.update(element.element_names())
        return names

    def sprite_references(self) -> list[tuple[str, str, str]]:
        """Return every static ``spriteType`` / ``quadTextureSprite`` used in this window."""

        refs: list[tuple[str, str, str]] = []
        for element in self.elements:
            for owner, field_key, sprite in element.sprite_references():
                refs.append((owner or self.name, field_key, sprite))
        return refs


# ── Typed element constructors ───────────────────────────────────────────────


def gui_background(
    name: str = "background",
    *,
    quad_texture_sprite: str = "",
    sprite_type: str = "",
    position: GuiPair | None = None,
    alwaystransparent: bool | None = None,
    extra: Mapping[str, str | int | float | bool] | None = None,
) -> GuiElement:
    """Build a ``background = { ... }`` element for a ``GuiWindow``."""

    return GuiElement(
        kind="background",
        name=name,
        quad_texture_sprite=quad_texture_sprite,
        sprite_type=sprite_type,
        position=position,
        alwaystransparent=alwaystransparent,
        extra=dict(extra or {}),
    )


def gui_icon(
    name: str,
    *,
    sprite_type: str = "",
    quad_texture_sprite: str = "",
    position: GuiPair | None = None,
    orientation: str = "",
    frame: int | None = None,
    scale: float | None = None,
    pdx_tooltip: str = "",
    pdx_tooltip_delayed: str = "",
    alwaystransparent: bool | None = None,
    centerposition: bool | None = None,
    extra: Mapping[str, str | int | float | bool] | None = None,
) -> GuiElement:
    """Build an ``iconType = { ... }`` element."""

    return GuiElement(
        kind="iconType",
        name=name,
        sprite_type=sprite_type,
        quad_texture_sprite=quad_texture_sprite,
        position=position,
        orientation=orientation,
        frame=frame,
        scale=scale,
        pdx_tooltip=pdx_tooltip,
        pdx_tooltip_delayed=pdx_tooltip_delayed,
        alwaystransparent=alwaystransparent,
        centerposition=centerposition,
        extra=dict(extra or {}),
    )


def gui_button(
    name: str,
    *,
    quad_texture_sprite: str = "",
    sprite_type: str = "",
    position: GuiPair | None = None,
    orientation: str = "",
    button_text: str = "",
    button_font: str = "",
    text: str = "",
    font: str = "",
    clicksound: str = "",
    oversound: str = "",
    shortcut: str = "",
    frame: int | None = None,
    scale: float | None = None,
    pdx_tooltip: str = "",
    pdx_tooltip_delayed: str = "",
    extra: Mapping[str, str | int | float | bool] | None = None,
) -> GuiElement:
    """Build a ``buttonType = { ... }`` element."""

    return GuiElement(
        kind="buttonType",
        name=name,
        quad_texture_sprite=quad_texture_sprite,
        sprite_type=sprite_type,
        position=position,
        orientation=orientation,
        button_text=button_text,
        button_font=button_font,
        text=text,
        font=font,
        clicksound=clicksound,
        oversound=oversound,
        shortcut=shortcut,
        frame=frame,
        scale=scale,
        pdx_tooltip=pdx_tooltip,
        pdx_tooltip_delayed=pdx_tooltip_delayed,
        extra=dict(extra or {}),
    )


def gui_text(
    name: str,
    *,
    text: str = "",
    font: str = "hoi_18mbs",
    position: GuiPair | None = None,
    format: str = "",
    max_width: int | str | None = None,
    max_height: int | str | None = None,
    orientation: str = "",
    fixedsize: bool | None = None,
    multiline: bool | None = None,
    vertical_alignment: str = "",
    border_size: GuiPair | None = None,
    pdx_tooltip: str = "",
    pdx_tooltip_delayed: str = "",
    alwaystransparent: bool | None = None,
    extra: Mapping[str, str | int | float | bool] | None = None,
) -> GuiElement:
    """Build an ``instantTextBoxType = { ... }`` element."""

    return GuiElement(
        kind="instantTextBoxType",
        name=name,
        text=text,
        font=font,
        position=position,
        format=format,
        max_width=max_width,
        max_height=max_height,
        orientation=orientation,
        fixedsize=fixedsize,
        multiline=multiline,
        vertical_alignment=vertical_alignment,
        border_size=border_size,
        pdx_tooltip=pdx_tooltip,
        pdx_tooltip_delayed=pdx_tooltip_delayed,
        alwaystransparent=alwaystransparent,
        extra=dict(extra or {}),
    )


def gui_gridbox(
    name: str,
    *,
    position: GuiPair | None = None,
    size: GuiPair | None = None,
    slotsize: GuiPair | None = None,
    format: str = "",
    max_slots_horizontal: int | None = None,
    max_slots_vertical: int | None = None,
    add_horizontal: bool | None = None,
    orientation: str = "",
    extra: Mapping[str, str | int | float | bool] | None = None,
) -> GuiElement:
    """Build a ``gridboxType = { ... }`` element."""

    return GuiElement(
        kind="gridboxType",
        name=name,
        position=position,
        size=size,
        slotsize=slotsize,
        format=format,
        max_slots_horizontal=max_slots_horizontal,
        max_slots_vertical=max_slots_vertical,
        add_horizontal=add_horizontal,
        orientation=orientation,
        extra=dict(extra or {}),
    )


def gui_overlapping_box(
    name: str,
    *,
    position: GuiPair | None = None,
    size: GuiPair | None = None,
    spacing: int | float | None = None,
    format: str = "",
    orientation: str = "",
    extra: Mapping[str, str | int | float | bool] | None = None,
) -> GuiElement:
    """Build an ``OverlappingElementsBoxType = { ... }`` element."""

    return GuiElement(
        kind="OverlappingElementsBoxType",
        name=name,
        position=position,
        size=size,
        spacing=spacing,
        format=format,
        orientation=orientation,
        extra=dict(extra or {}),
    )


def gui_container(
    name: str,
    *,
    position: GuiPair | None = None,
    size: GuiPair | None = None,
    orientation: str = "",
    origo: str = "",
    clipping: bool | None = None,
    moveable: bool | None = None,
    elements: Sequence[GuiElement] | None = None,
    extra: Mapping[str, str | int | float | bool] | None = None,
) -> GuiElement:
    """Build a nested ``containerWindowType = { ... }`` element."""

    return GuiElement(
        kind="containerWindowType",
        name=name,
        position=position,
        size=size,
        orientation=orientation,
        origo=origo,
        clipping=clipping,
        moveable=moveable,
        elements=list(elements or ()),
        extra=dict(extra or {}),
    )


# ── Loading ──────────────────────────────────────────────────────────────────


def load_gui_windows_text(
    text: str,
    path: Path | None = None,
    *,
    document: Document | None = None,
) -> list[GuiWindow]:
    """Read every top-level ``containerWindowType`` / ``windowType`` in ``guiTypes``."""

    parsed = document if document is not None else parse(text)
    windows: list[GuiWindow] = []
    for container in parsed.root.blocks("guiTypes", fold=True):
        for item in container.assignments():
            if item.op != "=" or type(item.value) is not Block:
                continue
            if item.name.lower() not in _WINDOW_BLOCK_KEYS:
                continue
            window = _parse_gui_window(item.name, item.value, path)
            if window is not None:
                windows.append(window)
    return windows


def load_gui_windows_file(path: Path) -> list[GuiWindow]:
    """Read every top-level GUI window from a ``.gui`` file on disk."""

    return load_gui_windows_text(read_text(path), path)


def gui_windows_in_text(text: str) -> dict[str, frozenset[str]]:
    """Map each top-level window name in ``text`` to its recursive child element names."""

    parsed = parse(text)
    result: dict[str, frozenset[str]] = {}
    for container in parsed.root.blocks("guiTypes", fold=True):
        for item in container.assignments():
            if item.op != "=" or type(item.value) is not Block:
                continue
            if item.name.lower() not in _WINDOW_BLOCK_KEYS:
                continue
            name = item.value.scalar("name", fold=True)
            if not name:
                continue
            names = _collect_block_element_names(item.value)
            existing = result.get(name)
            result[name] = names if existing is None else existing | names
    return result


def gui_window_names_in_text(text: str) -> list[str]:
    """Return top-level ``containerWindowType`` / ``windowType`` names in file order."""

    return list(gui_windows_in_text(text))


def _collect_block_element_names(block: Block) -> frozenset[str]:
    names: set[str] = set()
    for item in block.assignments():
        if item.op != "=" or type(item.value) is not Block:
            continue
        if item.name.lower() in _WINDOW_META_BLOCKS:
            continue
        child_name = item.value.scalar("name", fold=True)
        if child_name:
            names.add(child_name)
        names.update(_collect_block_element_names(item.value))
    return frozenset(names)


def _parse_gui_window(
    kind: str,
    block: Block,
    path: Path | None,
) -> GuiWindow | None:
    name = (block.scalar("name", fold=True) or "").strip()
    if not name:
        return None
    position: GuiPair | None = None
    size: GuiPair | None = None
    orientation = ""
    origo = ""
    moveable: bool | None = None
    clipping: bool | None = None
    fade_time: int | float | None = None
    fade_type = ""
    click_to_front: bool | None = None
    show_sound = ""
    hide_sound = ""
    elements: list[GuiElement] = []
    extra: dict[str, str | int | float | bool] = {}

    for item in block.assignments():
        if item.op != "=":
            continue
        key_lower = item.name.lower()
        value = item.value
        if type(value) is Block:
            if key_lower == "position":
                position = _parse_pair(value, "x", "y")
            elif key_lower == "size":
                size = _parse_size_pair(value)
            elif key_lower in _WINDOW_META_BLOCKS:
                continue
            else:
                elements.append(_parse_gui_element(item.name, value))
            continue
        if type(value) is not Scalar:
            continue
        if key_lower == "name":
            continue
        mapped = _WINDOW_SCALAR_MAP.get(key_lower)
        if mapped is None:
            extra[item.name] = _coerce_generic_scalar(value.value)
            continue
        attr_name, kind_tag = mapped
        coerced = _coerce_typed_scalar(value.value, kind_tag)
        if coerced is _UNCOERCED:
            extra[item.name] = _coerce_generic_scalar(value.value)
        elif attr_name == "orientation":
            orientation = str(coerced)
        elif attr_name == "origo":
            origo = str(coerced)
        elif attr_name == "moveable":
            moveable = bool(coerced)
        elif attr_name == "clipping":
            clipping = bool(coerced)
        elif attr_name == "fade_time":
            fade_time = coerced if isinstance(coerced, (int, float)) else None
        elif attr_name == "fade_type":
            fade_type = str(coerced)
        elif attr_name == "click_to_front":
            click_to_front = bool(coerced)
        elif attr_name == "show_sound":
            show_sound = str(coerced)
        elif attr_name == "hide_sound":
            hide_sound = str(coerced)

    return GuiWindow(
        name=name,
        kind=kind,
        position=position,
        size=size,
        orientation=orientation,
        origo=origo,
        moveable=moveable,
        clipping=clipping,
        fade_time=fade_time,
        fade_type=fade_type,
        click_to_front=click_to_front,
        show_sound=show_sound,
        hide_sound=hide_sound,
        elements=elements,
        extra=extra,
        path=path,
        raw_block=block.body,
    )


def _parse_gui_element(kind: str, block: Block) -> GuiElement:
    element = GuiElement(kind=kind, raw_block=block.body)
    for item in block.assignments():
        if item.op != "=":
            continue
        key_lower = item.name.lower()
        value = item.value
        if type(value) is Block:
            if key_lower == "position":
                element.position = _parse_pair(value, "x", "y")
            elif key_lower == "size":
                element.size = _parse_size_pair(value)
            elif key_lower == "slotsize":
                element.slotsize = _parse_size_pair(value)
            elif key_lower == "bordersize":
                element.border_size = _parse_pair(value, "x", "y")
            elif _is_child_element_key(key_lower):
                element.elements.append(_parse_gui_element(item.name, value))
            else:
                element.extra_blocks.append((item.name, value.body.strip()))
            continue
        if type(value) is not Scalar:
            continue
        mapped = _ELEMENT_SCALAR_MAP.get(key_lower)
        if mapped is None:
            element.extra[item.name] = _coerce_generic_scalar(value.value)
            continue
        attr_name, kind_tag = mapped
        coerced = _coerce_typed_scalar(value.value, kind_tag)
        if coerced is _UNCOERCED:
            element.extra[item.name] = _coerce_generic_scalar(value.value)
        else:
            setattr(element, attr_name, coerced)
    return element


def _is_child_element_key(key_lower: str) -> bool:
    if key_lower in _ELEMENT_META_BLOCKS:
        return False
    return key_lower in _KNOWN_CHILD_ELEMENT_KEYS or key_lower.endswith("type")


# ── Serialization & source-preserving patching ───────────────────────────────


def serialize_gui_element(element: GuiElement) -> str:
    """Render one ``GuiElement`` as a Clausewitz GUI block without a trailing newline."""

    if not element.kind or not element.kind.replace("_", "").isalnum():
        raise ValueError(f"Invalid GUI element kind: {element.kind!r}")
    lines: list[str] = []
    if element.name:
        lines.append(f"name = {pdx_string(element.name)}")
    if element.sprite_type:
        lines.append(f"spriteType = {pdx_string(element.sprite_type)}")
    if element.quad_texture_sprite:
        lines.append(f"quadTextureSprite = {pdx_string(element.quad_texture_sprite)}")
    if element.position is not None:
        lines.append(_render_xy_block("position", element.position))
    if element.size is not None:
        if element.kind.lower() in {"containerwindowtype", "windowtype", "gridboxtype"}:
            lines.append(_render_wh_block("size", element.size))
        else:
            lines.append(_render_xy_block("size", element.size))
    if element.slotsize is not None:
        lines.append(_render_wh_block("slotsize", element.slotsize))
    if element.border_size is not None:
        lines.append(_render_xy_block("borderSize", element.border_size))
    if element.orientation:
        lines.append(f"Orientation = {pdx_string(element.orientation)}")
    if element.origo:
        lines.append(f"origo = {_render_gui_token(element.origo)}")
    if element.font:
        lines.append(f"font = {pdx_string(element.font)}")
    if element.text:
        lines.append(f"text = {pdx_string(element.text)}")
    if element.button_text:
        lines.append(f"buttonText = {pdx_string(element.button_text)}")
    if element.button_font:
        lines.append(f"buttonFont = {pdx_string(element.button_font)}")
    if element.format:
        lines.append(f"format = {_render_format_value(element.format)}")
    if element.max_width is not None:
        lines.append(f"maxWidth = {_render_coord(element.max_width)}")
    if element.max_height is not None:
        lines.append(f"maxHeight = {_render_coord(element.max_height)}")
    if element.fixedsize is not None:
        lines.append(f"fixedsize = {pdx_value(element.fixedsize)}")
    if element.multiline is not None:
        lines.append(f"multiline = {pdx_value(element.multiline)}")
    if element.vertical_alignment:
        lines.append(f"vertical_alignment = {_render_gui_token(element.vertical_alignment)}")
    if element.spacing is not None:
        lines.append(f"spacing = {pdx_value(element.spacing)}")
    if element.max_slots_horizontal is not None:
        lines.append(f"max_slots_horizontal = {int(element.max_slots_horizontal)}")
    if element.max_slots_vertical is not None:
        lines.append(f"max_slots_vertical = {int(element.max_slots_vertical)}")
    if element.add_horizontal is not None:
        lines.append(f"add_horizontal = {pdx_value(element.add_horizontal)}")
    if element.frame is not None:
        lines.append(f"frame = {int(element.frame)}")
    if element.scale is not None:
        lines.append(f"scale = {pdx_value(element.scale)}")
    if element.clicksound:
        lines.append(f"clicksound = {_render_gui_token(element.clicksound)}")
    if element.oversound:
        lines.append(f"oversound = {_render_gui_token(element.oversound)}")
    if element.shortcut:
        lines.append(f"shortcut = {pdx_string(element.shortcut)}")
    if element.pdx_tooltip:
        lines.append(f"pdx_tooltip = {pdx_string(element.pdx_tooltip)}")
    if element.pdx_tooltip_delayed:
        lines.append(f"pdx_tooltip_delayed = {pdx_string(element.pdx_tooltip_delayed)}")
    if element.alwaystransparent is not None:
        lines.append(f"alwaystransparent = {pdx_value(element.alwaystransparent)}")
    if element.centerposition is not None:
        lines.append(f"centerposition = {pdx_value(element.centerposition)}")
    if element.clipping is not None:
        lines.append(f"clipping = {pdx_value(element.clipping)}")
    if element.moveable is not None:
        lines.append(f"moveable = {pdx_value(element.moveable)}")
    for key, value in element.extra.items():
        lines.append(require_entry(key, _render_extra_scalar(value), f"the GUI field '{key}'"))
    for block_key, block_body in element.extra_blocks:
        lines.append(_wrap_block(block_key, block_body))
    for child in element.elements:
        lines.append(serialize_gui_element(child))
    return _wrap_block(element.kind, "\n".join(lines))


def serialize_gui_window(window: GuiWindow) -> str:
    """Render one ``GuiWindow`` as a Clausewitz GUI block without a trailing newline."""

    kind = window.kind or "containerWindowType"
    if kind.lower() not in _WINDOW_BLOCK_KEYS:
        raise ValueError(
            f"GUI window kind must be 'containerWindowType' or 'windowType', got {kind!r}"
        )
    if window.raw_block:
        patched = (
            _patch_gui_window_body(window.raw_block, window, "\n")
            if window.touched_fields
            else window.raw_block
        )
        return _wrap_block(kind, patched)
    lines: list[str] = [f"name = {pdx_string(window.name)}"]
    if window.position is not None:
        lines.append(_render_xy_block("position", window.position))
    if window.size is not None:
        lines.append(_render_wh_block("size", window.size))
    if window.orientation:
        lines.append(f"Orientation = {pdx_string(window.orientation)}")
    if window.origo:
        lines.append(f"origo = {_render_gui_token(window.origo)}")
    if window.moveable is not None:
        lines.append(f"moveable = {pdx_value(window.moveable)}")
    if window.clipping is not None:
        lines.append(f"clipping = {pdx_value(window.clipping)}")
    if window.fade_time is not None:
        lines.append(f"fade_time = {pdx_value(window.fade_time)}")
    if window.fade_type:
        lines.append(f"fade_type = {_render_gui_token(window.fade_type)}")
    if window.click_to_front is not None:
        lines.append(f"click_to_front = {pdx_value(window.click_to_front)}")
    if window.show_sound:
        lines.append(f"show_sound = {_render_gui_token(window.show_sound)}")
    if window.hide_sound:
        lines.append(f"hide_sound = {_render_gui_token(window.hide_sound)}")
    for key, value in window.extra.items():
        lines.append(require_entry(key, _render_extra_scalar(value), f"the GUI field '{key}'"))
    if window.elements:
        if lines:
            lines.append("")
        for index, element in enumerate(window.elements):
            if index > 0:
                lines.append("")
            lines.append(serialize_gui_element(element))
    return _wrap_block(kind, "\n".join(lines))


def serialize_gui_file(
    windows: list[GuiWindow],
    original: str = "",
) -> str:
    """Serialize ``windows`` into a ``.gui`` file, patching ``original`` losslessly."""

    if not original:
        if not windows:
            return ""
        body = "\n\n".join(serialize_gui_window(window) for window in windows)
        return _wrap_block("guiTypes", body) + "\n"

    newline = "\r\n" if "\r\n" in original else "\n"
    remaining = list(windows)
    text = original
    containers = _gui_containers(original)

    # Patch or remove existing windows in reverse document order.
    for container in reversed(containers):
        assert container.body_start is not None and container.body_end is not None
        body = text[container.body_start : container.body_end]
        updated_body = body
        for span in sorted(
            top_level_assignments(body),
            key=lambda item: item.start,
            reverse=True,
        ):
            if (
                not span.is_block
                or span.body_start is None
                or span.body_end is None
                or span.key.lower() not in _WINDOW_BLOCK_KEYS
            ):
                continue
            current_body = body[span.body_start : span.body_end]
            win_name = _block_name_scalar(current_body)
            if win_name is None:
                continue
            match_index = next(
                (idx for idx, item in enumerate(remaining) if item.name == win_name),
                None,
            )
            if match_index is None:
                updated_body = replace_assignment(updated_body, span, None)
                continue
            window = remaining.pop(match_index)
            target_kind = window.kind or span.key
            kind_changed = target_kind.lower() != span.key.lower()
            if window.raw_block and not window.touched_fields and not kind_changed:
                continue
            patched = (
                _patch_gui_window_body(current_body, window, newline)
                if (window.touched_fields or not window.raw_block)
                else current_body
            )
            if kind_changed:
                if target_kind.lower() not in _WINDOW_BLOCK_KEYS:
                    raise ValueError(
                        "GUI window kind must be 'containerWindowType' or 'windowType', "
                        f"got {target_kind!r}"
                    )
                if updated_body[span.start : span.start + len(span.key)] == span.key:
                    updated_body = (
                        updated_body[: span.start]
                        + target_kind
                        + updated_body[span.start + len(span.key) : span.body_start]
                        + patched
                        + updated_body[span.body_end :]
                    )
                else:
                    rendered = _wrap_block(target_kind, patched)
                    if newline != "\n":
                        rendered = rendered.replace("\n", newline)
                    updated_body = replace_assignment(updated_body, span, rendered)
            else:
                updated_body = replace_assignment_body(updated_body, span, patched)
        if updated_body != body:
            text = replace_assignment_body(text, container, updated_body)

    if remaining:
        live_containers = _gui_containers(text)
        if live_containers:
            container = live_containers[-1]
            assert container.body_start is not None and container.body_end is not None
            body = text[container.body_start : container.body_end]
            updated_body = body
            for window in remaining:
                rendered = serialize_gui_window(window)
                if newline != "\n":
                    rendered = rendered.replace("\n", newline)
                if updated_body.strip():
                    updated_body = append_assignment(updated_body, rendered)
                else:
                    indented = newline.join(
                        "\t" + line if line else "" for line in rendered.splitlines()
                    )
                    updated_body = newline + indented + newline
            text = replace_assignment_body(text, container, updated_body)
        else:
            block = _wrap_block(
                "guiTypes",
                "\n\n".join(serialize_gui_window(window) for window in remaining),
            )
            text = append_assignment(text, block)
            if not text.endswith("\n"):
                text += newline

    if not windows and _is_empty_gui_document(text):
        return ""
    return text


def _patch_gui_window_body(body: str, window: GuiWindow, newline: str) -> str:
    touched = window.touched_fields or (
        _GUI_WINDOW_FIELDS if not window.raw_block else frozenset()
    )
    unknown = set(touched) - _GUI_WINDOW_FIELDS
    if unknown:
        raise ValueError(f"Unknown GUI window fields: {sorted(unknown)}")

    patched = body
    if "position" in touched:
        patched = _set_gui_block(
            patched,
            "position",
            _render_xy_inner(window.position) if window.position is not None else None,
        )
    if "size" in touched:
        patched = _set_gui_block(
            patched,
            "size",
            _render_wh_inner(window.size) if window.size is not None else None,
        )
    if "orientation" in touched:
        patched = _set_gui_scalar(
            patched,
            "Orientation",
            pdx_string(window.orientation) if window.orientation else None,
        )
    if "origo" in touched:
        patched = _set_gui_scalar(
            patched,
            "origo",
            _render_gui_token(window.origo) if window.origo else None,
        )
    if "moveable" in touched:
        patched = _set_gui_scalar(
            patched,
            "moveable",
            pdx_value(window.moveable) if window.moveable is not None else None,
        )
    if "clipping" in touched:
        patched = _set_gui_scalar(
            patched,
            "clipping",
            pdx_value(window.clipping) if window.clipping is not None else None,
        )
    if "fade_time" in touched:
        patched = _set_gui_scalar(
            patched,
            "fade_time",
            pdx_value(window.fade_time) if window.fade_time is not None else None,
        )
    if "fade_type" in touched:
        patched = _set_gui_scalar(
            patched,
            "fade_type",
            _render_gui_token(window.fade_type) if window.fade_type else None,
        )
    if "click_to_front" in touched:
        patched = _set_gui_scalar(
            patched,
            "click_to_front",
            pdx_value(window.click_to_front) if window.click_to_front is not None else None,
        )
    if "show_sound" in touched:
        patched = _set_gui_scalar(
            patched,
            "show_sound",
            _render_gui_token(window.show_sound) if window.show_sound else None,
        )
    if "hide_sound" in touched:
        patched = _set_gui_scalar(
            patched,
            "hide_sound",
            _render_gui_token(window.hide_sound) if window.hide_sound else None,
        )
    if "extra" in touched:
        patched = _patch_window_extra_scalars(patched, window.extra)
    if "elements" in touched:
        patched = _patch_window_elements(patched, window.elements, newline)
    return patched


def _set_gui_scalar(body: str, canonical_key: str, rendered_value: str | None) -> str:
    """Case-insensitively update, insert, or delete one scalar inside a GUI block body."""

    key_lower = canonical_key.lower()
    matches = [
        span
        for span in top_level_assignments(body)
        if not span.is_block and span.key.lower() == key_lower
    ]
    if rendered_value is None:
        updated = body
        for span in reversed(matches):
            updated = replace_assignment(updated, span, None)
        return updated
    if matches:
        first = matches[0]
        updated = body
        for duplicate in reversed(matches[1:]):
            updated = replace_assignment(updated, duplicate, None)
        return replace_assignment(updated, first, f"{first.key} = {rendered_value}")
    return append_assignment(body, f"{canonical_key} = {rendered_value}")


def _set_gui_block(body: str, canonical_key: str, inner_one_line: str | None) -> str:
    """Case-insensitively update, insert, or delete an inline ``{ ... }`` block."""

    key_lower = canonical_key.lower()
    matches = [
        span
        for span in top_level_assignments(body)
        if span.is_block and span.key.lower() == key_lower
    ]
    if inner_one_line is None:
        updated = body
        for span in reversed(matches):
            updated = replace_assignment(updated, span, None)
        return updated
    if matches:
        first = matches[0]
        updated = body
        for duplicate in reversed(matches[1:]):
            updated = replace_assignment(updated, duplicate, None)
        return replace_assignment(updated, first, f"{first.key} = {{ {inner_one_line} }}")
    return append_assignment(body, f"{canonical_key} = {{ {inner_one_line} }}")


def _patch_window_extra_scalars(
    body: str,
    values: Mapping[str, str | int | float | bool],
) -> str:
    reserved = {"name", *_WINDOW_SCALAR_MAP}
    target_lower = {key.lower(): (key, value) for key, value in values.items()}
    updated = body
    seen: set[str] = set()
    for span in reversed(top_level_assignments(body)):
        if span.is_block:
            continue
        low = span.key.lower()
        if low in reserved:
            continue
        if low in target_lower:
            _, val = target_lower[low]
            rendered = require_entry(
                span.key, _render_extra_scalar(val), f"the GUI field '{span.key}'"
            )
            updated = replace_assignment(updated, span, rendered)
            seen.add(low)
        else:
            updated = replace_assignment(updated, span, None)
    for key, val in values.items():
        if key.lower() in seen or key.lower() in reserved:
            continue
        rendered = require_entry(key, _render_extra_scalar(val), f"the GUI field '{key}'")
        updated = append_assignment(updated, rendered)
    return updated


def _element_fields(element: GuiElement) -> dict[str, list[str]]:
    """Canonical statements for comparing modeled fields, excluding descendants."""
    text = serialize_gui_element(replace(element, elements=[]))
    block = top_level_assignments(text)[0]
    body = text[block.body_start:block.body_end]
    fields: dict[str, list[str]] = {}
    for span in top_level_assignments(body):
        fields.setdefault(span.key.lower(), []).append(body[span.start:span.end])
    return fields


def _patch_element_body(element: GuiElement, newline: str) -> str:
    """Change only edited fields, retaining comments and partial/unmodeled values."""
    body = element.raw_block
    old = _parse_gui_element(element.kind, parse(body).root)
    if old.elements != element.elements:
        body = _patch_window_elements(body, element.elements, newline, nested=True)
    before, after = _element_fields(old), _element_fields(element)
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    positions: dict[str, list[AssignmentSpan]] = {}
    for span in top_level_assignments(body):
        key = span.key.lower()
        if key in changed:
            positions.setdefault(key, []).append(span)
    edits: list[tuple[AssignmentSpan, str | None]] = []
    for key, spans in positions.items():
        replacements = after.get(key, [])
        for i, span in enumerate(spans):
            value = replacements[i].replace("\n", newline) if i < len(replacements) else None
            edits.append((span, value))
    for span, value in sorted(edits, key=lambda pair: pair[0].start, reverse=True):
        body = replace_assignment(body, span, value)
    for key, statements in after.items():
        if key in changed:
            for statement in statements[len(positions.get(key, ())):]:
                body = append_assignment(body, statement.replace("\n", newline))
    return body


def _patch_window_elements(
    body: str,
    elements: Sequence[GuiElement],
    newline: str,
    *,
    nested: bool = False,
) -> str:
    slots = [
        span for span in top_level_assignments(body)
        if span.is_block and (
            _is_child_element_key(span.key.lower()) if nested
            else span.key.lower() not in _WINDOW_META_BLOCKS
        )
    ]
    # Match by original bytes, not the optional (and possibly renamed) element name.
    sources = {
        (span.key, body[span.body_start:span.body_end]): span for span in slots
    }
    rendered: list[str] = []
    for element in elements:
        source = sources.get((element.kind, element.raw_block))
        if source is None or not element.raw_block:
            rendered.append(serialize_gui_element(element).replace("\n", newline))
        else:
            rendered.append(
                body[source.start:source.body_start]
                + _patch_element_body(element, newline)
                + body[source.body_end:source.end]
            )

    updated = body
    for index in reversed(range(len(slots))):
        span = slots[index]
        if index >= len(rendered):
            updated = replace_assignment(updated, span, None)
        elif rendered[index] != body[span.start:span.end]:
            updated = replace_assignment(updated, span, rendered[index])
    for statement in rendered[len(slots):]:
        updated = append_assignment(updated, statement)
    return updated


# ── Helpers ──────────────────────────────────────────────────────────────────


class _UncoercedType:
    pass


_UNCOERCED = _UncoercedType()


def _is_static_sprite_ref(value: str) -> bool:
    if not value:
        return False
    return not ("[" in value or "]" in value or "@" in value)


def _gui_containers(text: str) -> list[AssignmentSpan]:
    return [
        span
        for span in top_level_assignments(text)
        if span.is_block
        and span.key.lower() == "guitypes"
        and span.body_start is not None
        and span.body_end is not None
    ]


def _block_name_scalar(body: str) -> str | None:
    for span in top_level_assignments(body):
        if not span.is_block and span.key.lower() == "name":
            return body[span.value_start : span.value_end].strip().strip('"')
    return None


def _is_empty_gui_document(text: str) -> bool:
    doc = parse(text)
    if doc.comments:
        return False
    for item in doc.root.items:
        if (
            getattr(item, "op", None) == "="
            and getattr(item, "name", "").lower() == "guitypes"
            and type(getattr(item, "value", None)) is Block
        ):
            if item.value.items:  # type: ignore[union-attr]
                return False
            continue
        return False
    return True


def _parse_pair(block: Block, first_key: str, second_key: str) -> GuiPair | None:
    first = block.scalar(first_key, fold=True)
    second = block.scalar(second_key, fold=True)
    if first is None or second is None:
        return None
    return (_coerce_coord(first), _coerce_coord(second))


def _parse_size_pair(block: Block) -> GuiPair | None:
    width = block.scalar("width", fold=True)
    height = block.scalar("height", fold=True)
    if width is not None and height is not None:
        return (_coerce_coord(width), _coerce_coord(height))
    return _parse_pair(block, "x", "y")


def _coerce_coord(raw: str) -> GuiCoord:
    text = raw.strip()
    try:
        return int(text)
    except ValueError:
        return text


def _coerce_generic_scalar(raw: str) -> str | int | float | bool:
    text = raw.strip()
    low = text.lower()
    if low == "yes":
        return True
    if low == "no":
        return False
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return text


def _coerce_typed_scalar(raw: str, kind_tag: str) -> object:
    text = raw.strip()
    if kind_tag == "str":
        return text
    if kind_tag == "dim":
        return _coerce_coord(text)
    if kind_tag == "bool":
        low = text.lower()
        if low in {"yes", "true", "1"}:
            return True
        if low in {"no", "false", "0"}:
            return False
        return _UNCOERCED
    if kind_tag == "int":
        try:
            return int(text)
        except ValueError:
            return _UNCOERCED
    if kind_tag == "float":
        try:
            return float(text)
        except ValueError:
            return _UNCOERCED
    if kind_tag == "number":
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return _UNCOERCED
    return _UNCOERCED


def normalize_gui_pair(value: object, *, label: str = "GUI pair") -> GuiPair:
    """Validate and normalize a 2-element ``(x, y)`` or ``(width, height)`` GUI pair.

    Raises:
        ValueError: ``value`` is not a 2-item sequence of valid coordinates.
    """

    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 2:
        raise ValueError(f"{label} must be a 2-tuple of ints or strings, got {value!r}")
    first, second = value[0], value[1]
    if isinstance(first, bool) or isinstance(second, bool):
        raise ValueError(f"{label} coordinates cannot be booleans: {value!r}")
    if not isinstance(first, (int, str)) or not isinstance(second, (int, str)):
        raise ValueError(f"{label} coordinates must be ints or strings, got {value!r}")
    _render_coord(first)
    _render_coord(second)
    return (first, second)


def _render_coord(value: GuiCoord) -> str:
    if isinstance(value, bool):
        raise ValueError(f"GUI coordinate cannot be bool: {value!r}")
    if isinstance(value, int):
        return str(value)
    text = str(value).strip()
    if not text:
        raise ValueError("GUI coordinate cannot be empty")
    return text


def _render_xy_inner(pair: GuiPair) -> str:
    x, y = pair
    return f"x = {_render_coord(x)} y = {_render_coord(y)}"


def _render_wh_inner(pair: GuiPair) -> str:
    width, height = pair
    return f"width = {_render_coord(width)} height = {_render_coord(height)}"


def _render_xy_block(key: str, pair: GuiPair) -> str:
    return f"{key} = {{ {_render_xy_inner(pair)} }}"


def _render_wh_block(key: str, pair: GuiPair) -> str:
    return f"{key} = {{ {_render_wh_inner(pair)} }}"


def _render_gui_token(value: str) -> str:
    cleaned = value.strip()
    if cleaned and all(ch.isalnum() or ch in "_-." for ch in cleaned):
        return cleaned
    return pdx_string(cleaned)


def _render_format_value(value: str) -> str:
    cleaned = value.strip()
    if cleaned.lower() in {"left", "center", "centre", "right"}:
        return cleaned.lower()
    return pdx_string(cleaned)


def _render_extra_scalar(value: object) -> str:
    if isinstance(value, bool):
        return pdx_value(value)
    if isinstance(value, (int, float)):
        return pdx_value(value)
    return _render_gui_token(str(value))


def _wrap_block(key: str, body: str) -> str:
    clean = textwrap.dedent(body).strip("\r\n")
    if "\n" not in clean and "\r" not in clean:
        clean = clean.strip()
    require_well_formed(clean, f"the body of '{key}'")
    if not clean.strip():
        return f"{key} = {{ }}"
    inner = "\n".join(f"\t{line}" if line else "" for line in clean.splitlines())
    return f"{key} = {{\n{inner}\n}}"
