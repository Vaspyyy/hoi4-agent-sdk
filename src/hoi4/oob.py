"""Land, naval, and air OOB models with source-preserving serialization."""

from __future__ import annotations

import copy
import re
import textwrap
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Literal, Protocol, TypeVar

from .patching import (
    AssignmentSpan,
    assignment_spans,
    append_assignment,
    replace_assignment,
    replace_assignment_body,
    set_block,
    set_scalar,
    top_level_assignments,
)
from .script import pdx_string, pdx_value
from .syntax import as_scalar, parse, repair, require_entry, require_key
from .textio import read_text
from .types import ValidationIssue

class _SourceBlock(Protocol):
    """A model item that remembers the script block it was read from."""

    source_index: int
    raw_block: str


_T = TypeVar("_T", bound=_SourceBlock)
AssignedOOBKind = Literal["land", "naval", "air"]
OOBKind = Literal["land", "naval", "air", "mixed"]
_OOB_ASSIGNMENT_KEYS: dict[str, AssignedOOBKind] = {
    "oob": "land",
    "set_oob": "land",
    "set_naval_oob": "naval",
    "set_air_oob": "air",
}


def normalize_dlc_names(
    values: object,
    *,
    field: str = "required_dlc",
) -> tuple[str, ...]:
    """Normalize one DLC name or a sequence of DLC names into a deduplicated tuple."""

    if isinstance(values, (bytes, bytearray)):
        raise TypeError(
            f"{field} must be a sequence of DLC names, not {type(values).__name__}"
        )
    if isinstance(values, str):
        stripped = values.strip()
        return (stripped,) if stripped else ()
    if not isinstance(values, Iterable):
        raise TypeError(
            f"{field} must be a sequence of DLC names, got {type(values).__name__}"
        )
    result: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise TypeError(
                f"{field} entries must be str, got {type(value).__name__}"
            )
        stripped = value.strip()
        if stripped:
            result.append(stripped)
    return tuple(dict.fromkeys(result))


@dataclass(frozen=True)
class OOBReference:
    """One country-history OOB assignment and its date/DLC conditions."""

    name: str
    kind: AssignedOOBKind
    required_dlc: tuple[str, ...] = ()
    excluded_dlc: tuple[str, ...] = ()
    date: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "required_dlc",
            normalize_dlc_names(self.required_dlc, field="required_dlc"),
        )
        object.__setattr__(
            self,
            "excluded_dlc",
            normalize_dlc_names(self.excluded_dlc, field="excluded_dlc"),
        )


@dataclass(frozen=True)
class EquipmentVariant:
    """A country-history ``create_equipment_variant`` definition."""

    name: str
    equipment_type: str
    name_group: str = ""
    parent_version: int = 0
    allow_without_tech: bool = False
    obsolete: bool = False
    mark_older_equipment_obsolete: bool = False
    role_icon_index: int | str | None = None
    upgrades: dict[str, int] = field(default_factory=dict)
    modules: dict[str, str] = field(default_factory=dict)
    model: str = ""
    icon: str = ""
    design_team: str = ""
    required_dlc: tuple[str, ...] = ()
    excluded_dlc: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "required_dlc",
            normalize_dlc_names(self.required_dlc, field="required_dlc"),
        )
        object.__setattr__(
            self,
            "excluded_dlc",
            normalize_dlc_names(self.excluded_dlc, field="excluded_dlc"),
        )


@dataclass(frozen=True)
class Battalion:
    """One battalion or support company of a division template, at grid cell ``x``, ``y``."""

    unit_type: str
    x: int
    y: int


class _SourceItem:
    """Lets an OOB item remember how many times it was copied.

    A copy of a loaded item still names the item's source block. When both
    are passed to ``update_oob``, the one that was copied fewer times is the
    original, and the original keeps the block.
    """

    def _as_copy(self, clone: Any) -> Any:
        clone.__dict__["_copy_depth"] = getattr(self, "_copy_depth", 0) + 1
        return clone

    def __copy__(self) -> Any:
        clone = type(self).__new__(type(self))
        clone.__dict__.update(self.__dict__)
        return self._as_copy(clone)

    def __deepcopy__(self, memo: dict[int, Any]) -> Any:
        clone = type(self).__new__(type(self))
        memo[id(self)] = clone
        for key, value in self.__dict__.items():
            clone.__dict__[key] = copy.deepcopy(value, memo)
        return self._as_copy(clone)


@dataclass
class DivisionTemplate(_SourceItem):
    """A ``division_template``: its name, battalions and support companies.

    ``raw_block``, ``touched_fields`` and ``source_index`` are bookkeeping.
    """

    name: str
    battalions: list[Battalion] = field(default_factory=list)
    support: list[Battalion] = field(default_factory=list)
    division_names_group: str = ""
    priority: int | None = None
    raw_block: str = ""
    # No longer read: saving compares each item with its source block. Kept so
    # code that still adds field names here keeps working.
    touched_fields: set[str] = field(default_factory=set, repr=False, compare=False)
    source_index: int = -1


@dataclass
class DivisionUnit(_SourceItem):
    """One division at the start: its template name, the province it stands in, and its state.

    The factors are fractions from 0 to 1. ``raw_block``,
    ``touched_fields`` and ``source_index`` are bookkeeping.
    """

    division_template: str
    location: int
    name: str = ""
    name_order: int | None = None
    start_experience_factor: float | None = None
    start_equipment_factor: float | None = None
    raw_block: str = ""
    # No longer read: saving compares each item with its source block. Kept so
    # code that still adds field names here keeps working.
    touched_fields: set[str] = field(default_factory=set, repr=False, compare=False)
    source_index: int = -1


@dataclass
class ShipEquipment(_SourceItem):
    """The hull of a ship: equipment type, amount, owner and the variant name (``version_name``)."""

    equipment_type: str
    amount: int = 1
    owner: str = ""
    creator: str = ""
    version_name: str = ""
    raw_block: str = ""
    # No longer read: saving compares each item with its source block. Kept so
    # code that still adds field names here keeps working.
    touched_fields: set[str] = field(default_factory=set, repr=False, compare=False)
    source_index: int = -1


@dataclass
class Ship(_SourceItem):
    """One ship of a task force: name, ship definition (``ship``, ``submarine`` ...) and equipment."""

    name: str
    definition: str
    equipment: list[ShipEquipment] = field(default_factory=list)
    pride_of_the_fleet: bool = False
    raw_block: str = ""
    # No longer read: saving compares each item with its source block. Kept so
    # code that still adds field names here keeps working.
    touched_fields: set[str] = field(default_factory=set, repr=False, compare=False)
    source_index: int = -1


@dataclass
class TaskForce(_SourceItem):
    """A task force of a fleet, starting in province ``location``, with its ships."""

    name: str
    location: int
    ships: list[Ship] = field(default_factory=list)
    raw_block: str = ""
    # No longer read: saving compares each item with its source block. Kept so
    # code that still adds field names here keeps working.
    touched_fields: set[str] = field(default_factory=set, repr=False, compare=False)
    source_index: int = -1


@dataclass
class Fleet(_SourceItem):
    """A fleet: its home naval base province and its task forces."""

    name: str
    naval_base: int
    task_forces: list[TaskForce] = field(default_factory=list)
    raw_block: str = ""
    # No longer read: saving compares each item with its source block. Kept so
    # code that still adds field names here keeps working.
    touched_fields: set[str] = field(default_factory=set, repr=False, compare=False)
    source_index: int = -1


@dataclass
class AirWing(_SourceItem):
    """Planes of one equipment type based in state ``location`` (an air base state)."""

    location: int
    equipment_type: str
    amount: int
    owner: str = ""
    creator: str = ""
    version_name: str = ""
    raw_block: str = ""
    # No longer read: saving compares each item with its source block. Kept so
    # code that still adds field names here keeps working.
    touched_fields: set[str] = field(default_factory=set, repr=False, compare=False)
    source_index: int = -1
    source_location_index: int = -1


@dataclass
class OrderOfBattle:
    """An order of battle file (``history/units``): land, naval or air content of one country.

    ``required_dlc`` and ``excluded_dlc`` gate the country's assignment of
    it. ``path``, ``raw_text`` and ``touched_fields`` are bookkeeping.
    """

    name: str
    country_tag: str = ""
    templates: list[DivisionTemplate] = field(default_factory=list)
    divisions: list[DivisionUnit] = field(default_factory=list)
    fleets: list[Fleet] = field(default_factory=list)
    air_wings: list[AirWing] = field(default_factory=list)
    kind: OOBKind = "land"
    required_dlc: tuple[str, ...] = ()
    excluded_dlc: tuple[str, ...] = ()
    path: Path | None = None
    raw_text: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        self.required_dlc = normalize_dlc_names(
            self.required_dlc, field="required_dlc"
        )
        self.excluded_dlc = normalize_dlc_names(
            self.excluded_dlc, field="excluded_dlc"
        )


def load_oob_file(
    path: Path,
    *,
    name: str | None = None,
    country_tag: str = "",
    kind: OOBKind | None = None,
    required_dlc: tuple[str, ...] = (),
    excluded_dlc: tuple[str, ...] = (),
    text: str | None = None,
) -> OrderOfBattle:
    """Load one OOB file; ``text`` is its content when the caller has read it."""

    if text is None:
        text = read_text(path)
    templates: list[DivisionTemplate] = []
    template_index = 0
    for span in top_level_assignments(text):
        if (
            span.key != "division_template"
            or not span.is_block
            or span.body_start is None
            or span.body_end is None
        ):
            continue
        body = text[span.body_start : span.body_end]
        templates.append(_parse_template(body, template_index))
        template_index += 1

    divisions: list[DivisionUnit] = []
    fleets: list[Fleet] = []
    division_index = 0
    fleet_index = 0
    for units in _block_spans(text, "units"):
        assert units.body_start is not None and units.body_end is not None
        units_body = text[units.body_start : units.body_end]
        for span in top_level_assignments(units_body):
            if not span.is_block or span.body_start is None or span.body_end is None:
                continue
            body = units_body[span.body_start : span.body_end]
            if span.key == "division":
                divisions.append(_parse_division(body, division_index))
                division_index += 1
            elif span.key == "fleet":
                fleets.append(_parse_fleet(body, fleet_index))
                fleet_index += 1
    air_wings = _parse_air_wings(text)
    inferred_tag = country_tag or _infer_country_tag(path.stem)
    return OrderOfBattle(
        name=name or path.stem,
        country_tag=inferred_tag,
        templates=templates,
        divisions=divisions,
        fleets=fleets,
        air_wings=air_wings,
        kind=kind or _infer_oob_kind(templates, divisions, fleets, air_wings),
        required_dlc=required_dlc,
        excluded_dlc=excluded_dlc,
        path=path,
        raw_text=text,
    )


def find_oob_references(history: str) -> tuple[OOBReference, ...]:
    """Find land, naval, and air OOB assignments in country history."""

    result: list[OOBReference] = []
    for body, span, required_dlc, excluded_dlc, date in _conditioned_assignments(
        history
    ):
        if span.is_block:
            continue
        kind = _OOB_ASSIGNMENT_KEYS.get(span.key.lower())
        if kind is not None:
            result.append(
                OOBReference(
                    name=_unquote(body[span.value_start : span.value_end]),
                    kind=kind,
                    required_dlc=required_dlc,
                    excluded_dlc=excluded_dlc,
                    date=date,
                )
            )
    return tuple(result)


def find_equipment_variants(history: str) -> tuple[EquipmentVariant, ...]:
    """Find equipment variants in country history, retaining DLC conditions."""

    result: list[EquipmentVariant] = []
    for body, span, required_dlc, excluded_dlc, _date in _conditioned_assignments(
        history
    ):
        if (
            span.key.lower() != "create_equipment_variant"
            or not span.is_block
            or span.body_start is None
            or span.body_end is None
        ):
            continue
        child = body[span.body_start : span.body_end]
        role_icon_index = _optional_int(child, "role_icon_index")
        result.append(
            EquipmentVariant(
                name=_scalar_value(child, "name"),
                equipment_type=_scalar_value(child, "type"),
                name_group=_scalar_value(child, "name_group"),
                parent_version=_optional_int(child, "parent_version") or 0,
                allow_without_tech=(
                    _optional_bool(child, "allow_without_tech") or False
                ),
                obsolete=_optional_bool(child, "obsolete") or False,
                mark_older_equipment_obsolete=(
                    _optional_bool(child, "mark_older_equipment_obsolete")
                    or False
                ),
                role_icon_index=(
                    role_icon_index
                    if role_icon_index is not None
                    else _scalar_value(child, "role_icon_index") or None
                ),
                upgrades={
                    key: int(value)
                    for key, value in _scalar_mapping(
                        _block_value(child, "upgrades")
                    ).items()
                    if value.lstrip("-").isdigit()
                },
                modules=_scalar_mapping(_block_value(child, "modules")),
                model=_scalar_value(child, "model"),
                icon=_scalar_value(child, "icon"),
                design_team=_scalar_value(child, "design_team"),
                required_dlc=required_dlc,
                excluded_dlc=excluded_dlc,
            )
        )
    return tuple(result)


def serialize_equipment_variant(variant: EquipmentVariant) -> str:
    """Serialize one variant, including optional DLC gating."""

    if not variant.name.strip():
        raise ValueError("Equipment variant name cannot be empty")
    if not variant.equipment_type.strip():
        raise ValueError("Equipment variant type cannot be empty")
    lines = [
        f"name = {pdx_string(variant.name)}",
        f"type = {pdx_value(variant.equipment_type)}",
    ]
    if variant.name_group:
        lines.append(f"name_group = {pdx_value(variant.name_group)}")
    if variant.parent_version:
        lines.append(f"parent_version = {pdx_value(variant.parent_version)}")
    if variant.allow_without_tech:
        lines.append("allow_without_tech = yes")
    if variant.obsolete:
        lines.append("obsolete = yes")
    if variant.mark_older_equipment_obsolete:
        lines.append("mark_older_equipment_obsolete = yes")
    if variant.role_icon_index is not None:
        lines.append(f"role_icon_index = {pdx_value(variant.role_icon_index)}")
    if variant.upgrades:
        body = "\n".join(
            require_entry(name, level, f"the upgrade '{name}'")
            for name, level in variant.upgrades.items()
        )
        lines.append(_wrap_block("upgrades", body, 0))
    if variant.modules:
        body = "\n".join(
            require_entry(slot, pdx_value(module), f"the module slot '{slot}'")
            for slot, module in variant.modules.items()
        )
        lines.append(_wrap_block("modules", body, 0))
    for key, value in (
        ("model", variant.model),
        ("icon", variant.icon),
        ("design_team", variant.design_team),
    ):
        if value:
            lines.append(f"{key} = {pdx_value(value)}")
    effect = _wrap_block("create_equipment_variant", "\n".join(lines), 0)
    return conditional_history_effect(
        effect,
        required_dlc=variant.required_dlc,
        excluded_dlc=variant.excluded_dlc,
    )


def serialize_oob_assignment(reference: OOBReference) -> str:
    """Serialize one country-history OOB assignment."""

    key = {
        "land": "set_oob",
        "naval": "set_naval_oob",
        "air": "set_air_oob",
    }.get(reference.kind)
    if key is None:
        raise ValueError("A mixed OOB cannot be assigned to country history")
    effect = f"{key} = {pdx_string(reference.name)}"
    effect = conditional_history_effect(
        effect,
        required_dlc=reference.required_dlc,
        excluded_dlc=reference.excluded_dlc,
    )
    if not reference.date:
        return effect
    return _wrap_block(require_key(reference.date, "an OOB date"), effect, 0)


def remove_oob_reference(
    history: str,
    reference: OOBReference,
) -> tuple[str, bool]:
    """Remove one exact OOB assignment without re-rendering surrounding history."""

    changed = False

    def scalar_matches(
        fragment: str,
        span: AssignmentSpan,
        required_dlc: tuple[str, ...],
        excluded_dlc: tuple[str, ...],
        date: str,
    ) -> bool:
        kind = _OOB_ASSIGNMENT_KEYS.get(span.key.lower())
        return bool(
            kind == reference.kind
            and not span.is_block
            and _unquote(fragment[span.value_start : span.value_end])
            == reference.name
            and frozenset(required_dlc) == frozenset(reference.required_dlc)
            and frozenset(excluded_dlc) == frozenset(reference.excluded_dlc)
            and date == reference.date
        )

    def rewrite_if(
        fragment: str,
        required_dlc: tuple[str, ...],
        excluded_dlc: tuple[str, ...],
        date: str,
    ) -> tuple[str, tuple[tuple[str, ...], tuple[str, ...]] | None]:
        nonlocal changed
        found_required, found_excluded = _dlc_conditions(
            _limit_block_value(fragment) or ""
        )
        positive_required = _merge_unique(required_dlc, found_required)
        positive_excluded = _merge_unique(excluded_dlc, found_excluded)
        branch_state: tuple[tuple[str, ...], tuple[str, ...]] | None = (
            _merge_unique(required_dlc, found_excluded),
            _merge_unique(excluded_dlc, found_required),
        )
        edits: list[tuple[AssignmentSpan, str | None]] = []
        for span in top_level_assignments(fragment):
            key = span.key.lower()
            if key == "limit":
                continue
            if not span.is_block:
                if scalar_matches(
                    fragment,
                    span,
                    positive_required,
                    positive_excluded,
                    date,
                ):
                    edits.append((span, None))
                continue
            if span.body_start is None or span.body_end is None:
                continue
            child = fragment[span.body_start : span.body_end]
            if key == "else_if":
                if branch_state is None:
                    continue
                updated, branch_state = rewrite_if(
                    child,
                    branch_state[0],
                    branch_state[1],
                    date,
                )
            elif key == "else":
                if branch_state is None:
                    continue
                if _limit_block_value(child) is not None:
                    updated, branch_state = rewrite_if(
                        child,
                        branch_state[0],
                        branch_state[1],
                        date,
                    )
                else:
                    updated = rewrite(
                        child,
                        branch_state[0],
                        branch_state[1],
                        date,
                    )
                    branch_state = None
            elif key == "if":
                updated, _ = rewrite_if(
                    child,
                    positive_required,
                    positive_excluded,
                    date,
                )
            else:
                updated = rewrite(
                    child,
                    positive_required,
                    positive_excluded,
                    span.key if _DATE_KEY_RE.fullmatch(span.key) else date,
                )
            if updated != child:
                edits.append((span, updated))
        result = fragment
        for span, updated_body in reversed(edits):
            if updated_body is None:
                result = replace_assignment(result, span, None)
                changed = True
            else:
                result = replace_assignment_body(result, span, updated_body)
        return result, branch_state

    def rewrite(
        fragment: str,
        required_dlc: tuple[str, ...],
        excluded_dlc: tuple[str, ...],
        date: str,
    ) -> str:
        nonlocal changed
        pending_else: tuple[tuple[str, ...], tuple[str, ...]] | None = None
        edits: list[tuple[AssignmentSpan, str | None]] = []
        for span in top_level_assignments(fragment):
            if not span.is_block:
                pending_else = None
                if scalar_matches(
                    fragment,
                    span,
                    required_dlc,
                    excluded_dlc,
                    date,
                ):
                    edits.append((span, None))
                continue
            if span.body_start is None or span.body_end is None:
                pending_else = None
                continue
            child = fragment[span.body_start : span.body_end]
            key = span.key.lower()
            if key == "if":
                updated, pending_else = rewrite_if(
                    child, required_dlc, excluded_dlc, date
                )
            elif key == "else_if" and pending_else is not None:
                updated, pending_else = rewrite_if(
                    child, pending_else[0], pending_else[1], date
                )
            elif key == "else" and pending_else is not None:
                if _limit_block_value(child) is not None:
                    updated, pending_else = rewrite_if(
                        child, pending_else[0], pending_else[1], date
                    )
                else:
                    updated = rewrite(
                        child, pending_else[0], pending_else[1], date
                    )
                    pending_else = None
            else:
                pending_else = None
                updated = rewrite(
                    child,
                    required_dlc,
                    excluded_dlc,
                    span.key if _DATE_KEY_RE.fullmatch(span.key) else date,
                )
            if updated != child:
                edits.append((span, updated))
        result = fragment
        for span, updated_body in reversed(edits):
            if updated_body is None:
                result = replace_assignment(result, span, None)
                changed = True
            else:
                result = replace_assignment_body(result, span, updated_body)
        return result

    return rewrite(history, (), (), ""), changed


def conditional_history_effect(
    effect: str,
    *,
    required_dlc: Sequence[str] = (),
    excluded_dlc: Sequence[str] = (),
) -> str:
    """Wrap a history effect in an explicit DLC condition when requested."""

    required = normalize_dlc_names(required_dlc, field="required_dlc")
    excluded = normalize_dlc_names(excluded_dlc, field="excluded_dlc")
    if set(required) & set(excluded):
        overlap = sorted(set(required) & set(excluded))
        raise ValueError(f"DLC cannot be both required and excluded: {overlap}")
    if not required and not excluded:
        return effect
    conditions = [f"has_dlc = {pdx_string(name)}" for name in required]
    conditions.extend(
        f"NOT = {{ has_dlc = {pdx_string(name)} }}" for name in excluded
    )
    return _wrap_block(
        "if",
        _wrap_block("limit", "\n".join(conditions), 0) + "\n" + effect,
        0,
    )


def serialize_oob(oob: OrderOfBattle) -> str:
    text = oob.raw_text
    if not text:
        parts = [serialize_division_template(template) for template in oob.templates]
        if oob.divisions:
            unit_parts = [
                serialize_division_unit(division, indent=1)
                for division in oob.divisions
            ]
        else:
            unit_parts = []
        unit_parts.extend(serialize_fleet(fleet, indent=1) for fleet in oob.fleets)
        if unit_parts:
            units_body = "\n\n".join(unit_parts)
            parts.append(f"units = {{\n{units_body}\n}}")
        if oob.air_wings:
            parts.append(_serialize_air_wings(oob.air_wings))
        if not parts:
            # An order of battle without content is still a file: a country
            # that is assigned it must find it.
            return "units = {\n}\n"
        return "\n\n".join(parts) + "\n"
    if not oob.touched_fields:
        return text
    if "templates" in oob.touched_fields:
        text = _patch_templates(text, oob.templates)
    if "divisions" in oob.touched_fields:
        text = _patch_divisions(text, oob.divisions)
    if "fleets" in oob.touched_fields:
        text = _patch_fleets(text, oob.fleets)
    if "air_wings" in oob.touched_fields:
        text = _patch_air_wings(text, oob.air_wings)
    unknown = oob.touched_fields - {
        "templates",
        "divisions",
        "fleets",
        "air_wings",
    }
    if unknown:
        raise ValueError(f"Unknown OOB fields: {sorted(unknown)}")
    return text


def serialize_division_template(
    template: DivisionTemplate,
    *,
    indent: int = 0,
) -> str:
    body = _patch_template_body(template.raw_block, template)
    if not template.raw_block:
        body = _patch_template_body("", template, all_fields=True)
    return _wrap_block("division_template", body, indent)


def serialize_division_unit(
    division: DivisionUnit,
    *,
    indent: int = 0,
) -> str:
    body = _patch_division_body(division.raw_block, division)
    if not division.raw_block:
        body = _patch_division_body("", division, all_fields=True)
    return _wrap_block("division", body, indent)


def serialize_ship_equipment(
    equipment: ShipEquipment,
    *,
    indent: int = 0,
) -> str:
    body = _patch_ship_equipment_body(
        equipment.raw_block,
        equipment,
        all_fields=not equipment.raw_block,
    )
    return _wrap_block(require_key(equipment.equipment_type, "a ship equipment type"), body, indent)


def serialize_ship(ship: Ship, *, indent: int = 0) -> str:
    body = _patch_ship_body(
        ship.raw_block,
        ship,
        all_fields=not ship.raw_block,
    )
    return _wrap_block("ship", body, indent)


def serialize_task_force(task_force: TaskForce, *, indent: int = 0) -> str:
    body = _patch_task_force_body(
        task_force.raw_block,
        task_force,
        all_fields=not task_force.raw_block,
    )
    return _wrap_block("task_force", body, indent)


def serialize_fleet(fleet: Fleet, *, indent: int = 0) -> str:
    body = _patch_fleet_body(
        fleet.raw_block,
        fleet,
        all_fields=not fleet.raw_block,
    )
    return _wrap_block("fleet", body, indent)


def validate_oob(
    oob: OrderOfBattle,
    *,
    known_templates: set[str] | None = None,
) -> list[ValidationIssue]:
    """Check one OOB file on its own.

    ``known_templates`` names division templates defined outside this file
    that the loading country already has: templates of OOB files it loaded
    before, and templates that script creates. Without it, a division must
    use a template of this file.
    """

    errors: list[ValidationIssue] = []
    inferred_kind = _infer_oob_kind(
        oob.templates,
        oob.divisions,
        oob.fleets,
        oob.air_wings,
    )
    if oob.kind == "mixed" or inferred_kind == "mixed":
        errors.append(
            _issue(
                oob,
                (
                    "mixes land, naval, or air content in one file. Split it "
                    "into separately assigned land, naval, and air OOBs"
                ),
                "mixed_oob_kinds",
                severity="warning",
            )
        )
    elif inferred_kind != oob.kind and not (
        inferred_kind == "land" and not any(
            (oob.templates, oob.divisions, oob.fleets, oob.air_wings)
        )
    ):
        errors.append(
            _issue(
                oob,
                f"is declared as {oob.kind} but contains {inferred_kind} content",
                "oob_kind_mismatch",
            )
        )
    template_names: set[str] = set()
    for template in oob.templates:
        if not template.name:
            errors.append(
                _issue(oob, "Division template has no name", "oob_template_name")
            )
        elif template.name in template_names:
            errors.append(
                _issue(
                    oob,
                    f"Duplicate division template name '{template.name}'",
                    "duplicate_oob_template",
                )
            )
        template_names.add(template.name)
        for label, battalions in (
            ("regiments", template.battalions),
            ("support", template.support),
        ):
            positions: set[tuple[int, int]] = set()
            for battalion in battalions:
                if not battalion.unit_type:
                    errors.append(
                        _issue(
                            oob,
                            f"Template '{template.name}' contains an empty {label} unit type",
                            "invalid_oob_battalion",
                        )
                    )
                position = (battalion.x, battalion.y)
                if position in positions:
                    # The game loads such a template; one battalion takes
                    # the slot of the other, which is rarely intended.
                    errors.append(
                        _issue(
                            oob,
                            (
                                f"Template '{template.name}' repeats {label} grid "
                                f"position {position}"
                            ),
                            "duplicate_oob_grid_position",
                            severity="warning",
                        )
                    )
                positions.add(position)
                if not (0 <= battalion.x <= 4 and 0 <= battalion.y <= 4):
                    errors.append(
                        _issue(
                            oob,
                            (
                                f"Template '{template.name}' uses out-of-range "
                                f"{label} position {position}"
                            ),
                            "invalid_oob_grid_position",
                        )
                    )
    usable_templates = template_names | (known_templates or set())
    for division in oob.divisions:
        if division.division_template not in usable_templates:
            errors.append(
                _issue(
                    oob,
                    (
                        f"Division '{division.name or '<ordered name>'}' references "
                        f"unknown template '{division.division_template}'"
                    ),
                    "unknown_oob_template",
                )
            )
        if division.location <= 0:
            errors.append(
                _issue(
                    oob,
                    f"Division '{division.name or '<ordered name>'}' has invalid location",
                    "invalid_oob_location",
                )
            )
        for field_name in (
            "start_experience_factor",
            "start_equipment_factor",
        ):
            value = getattr(division, field_name)
            if value is not None and not 0 <= value <= 1:
                errors.append(
                    _issue(
                        oob,
                        (
                            f"Division '{division.name or '<ordered name>'}' "
                            f"{field_name} must be between 0 and 1"
                        ),
                        "invalid_oob_factor",
                    )
                )
    fleet_names: set[str] = set()
    ship_names: set[str] = set()
    for fleet in oob.fleets:
        task_force_names: set[str] = set()
        if not fleet.name:
            errors.append(_issue(oob, "Fleet has no name", "oob_fleet_name"))
        elif fleet.name in fleet_names:
            errors.append(
                _issue(
                    oob,
                    f"Duplicate fleet name '{fleet.name}'",
                    "duplicate_oob_fleet",
                )
            )
        fleet_names.add(fleet.name)
        if fleet.naval_base <= 0:
            errors.append(
                _issue(
                    oob,
                    f"Fleet '{fleet.name or '<unnamed>'}' has invalid naval base",
                    "invalid_oob_naval_base",
                )
            )
        for task_force in fleet.task_forces:
            if not task_force.name:
                errors.append(
                    _issue(
                        oob,
                        f"Fleet '{fleet.name}' has an unnamed task force",
                        "oob_task_force_name",
                    )
                )
            elif task_force.name in task_force_names:
                errors.append(
                    _issue(
                        oob,
                        (
                            f"Fleet '{fleet.name}' repeats task force "
                            f"'{task_force.name}'"
                        ),
                        "duplicate_oob_task_force",
                    )
                )
            task_force_names.add(task_force.name)
            if task_force.location <= 0:
                errors.append(
                    _issue(
                        oob,
                        f"Task force '{task_force.name}' has invalid location",
                        "invalid_oob_naval_location",
                    )
                )
            for ship in task_force.ships:
                # ``ordered_name = N`` takes the Nth name of the country's
                # ship-name list instead of a written name.
                if not ship.name and (
                    not ship.raw_block
                    or parse(ship.raw_block).root.scalar("ordered_name") is None
                ):
                    errors.append(
                        _issue(
                            oob,
                            "Ship has neither name nor ordered_name",
                            "oob_ship_name",
                            severity="warning",
                        )
                    )
                elif ship.name and ship.name in ship_names:
                    # The game creates both ships; two equal names are
                    # usually a copy mistake.
                    errors.append(
                        _issue(
                            oob,
                            f"Duplicate ship name '{ship.name}'",
                            "duplicate_oob_ship",
                            severity="warning",
                        )
                    )
                ship_names.add(ship.name)
                if not ship.definition:
                    errors.append(
                        _issue(
                            oob,
                            f"Ship '{ship.name}' has no definition",
                            "invalid_oob_ship_definition",
                        )
                    )
                if not ship.equipment:
                    errors.append(
                        _issue(
                            oob,
                            f"Ship '{ship.name}' has no equipment",
                            "missing_oob_ship_equipment",
                        )
                    )
                equipment_types: set[str] = set()
                for equipment in ship.equipment:
                    if not equipment.equipment_type or equipment.amount <= 0:
                        errors.append(
                            _issue(
                                oob,
                                f"Ship '{ship.name}' has invalid equipment",
                                "invalid_oob_ship_equipment",
                            )
                        )
                    if equipment.equipment_type in equipment_types:
                        errors.append(
                            _issue(
                                oob,
                                (
                                    f"Ship '{ship.name}' repeats equipment type "
                                    f"'{equipment.equipment_type}'"
                                ),
                                "duplicate_oob_ship_equipment",
                            )
                        )
                    equipment_types.add(equipment.equipment_type)
    # Two equal wings at one air base are two wings in the game, so a
    # repeated entry is not a mistake.
    for wing in oob.air_wings:
        if wing.location <= 0:
            errors.append(
                _issue(oob, "Air wing has invalid location", "invalid_oob_air_location")
            )
        if not wing.equipment_type or wing.amount <= 0:
            errors.append(
                _issue(oob, "Air wing has invalid equipment", "invalid_oob_air_equipment")
            )
    return errors


def _parse_template(body: str, source_index: int) -> DivisionTemplate:
    return DivisionTemplate(
        name=_scalar_value(body, "name"),
        battalions=_parse_battalions(_block_value(body, "regiments")),
        support=_parse_battalions(_block_value(body, "support")),
        division_names_group=_scalar_value(body, "division_names_group"),
        priority=_optional_int(body, "priority"),
        raw_block=body,
        source_index=source_index,
    )


def _parse_division(body: str, source_index: int) -> DivisionUnit:
    name_order: int | None = None
    division_name = _block_value(body, "division_name")
    if division_name:
        name_order = _optional_int(division_name, "name_order")
    return DivisionUnit(
        name=_scalar_value(body, "name"),
        name_order=name_order,
        location=_optional_int(body, "location") or 0,
        division_template=_scalar_value(body, "division_template"),
        start_experience_factor=_optional_float(body, "start_experience_factor"),
        start_equipment_factor=_optional_float(body, "start_equipment_factor"),
        raw_block=body,
        source_index=source_index,
    )


def _parse_fleet(body: str, source_index: int) -> Fleet:
    task_forces: list[TaskForce] = []
    for span in top_level_assignments(body):
        if (
            span.key == "task_force"
            and span.is_block
            and span.body_start is not None
            and span.body_end is not None
        ):
            task_forces.append(
                _parse_task_force(
                    body[span.body_start : span.body_end],
                    len(task_forces),
                )
            )
    return Fleet(
        name=_scalar_value(body, "name"),
        naval_base=_optional_int(body, "naval_base") or 0,
        task_forces=task_forces,
        raw_block=body,
        source_index=source_index,
    )


def _parse_task_force(body: str, source_index: int) -> TaskForce:
    ships: list[Ship] = []
    for span in top_level_assignments(body):
        if (
            span.key == "ship"
            and span.is_block
            and span.body_start is not None
            and span.body_end is not None
        ):
            ships.append(
                _parse_ship(body[span.body_start : span.body_end], len(ships))
            )
    return TaskForce(
        name=_scalar_value(body, "name"),
        location=_optional_int(body, "location") or 0,
        ships=ships,
        raw_block=body,
        source_index=source_index,
    )


def _parse_ship(body: str, source_index: int) -> Ship:
    equipment: list[ShipEquipment] = []
    equipment_body = _block_value(body, "equipment")
    for span in top_level_assignments(equipment_body):
        if not span.is_block or span.body_start is None or span.body_end is None:
            continue
        child = equipment_body[span.body_start : span.body_end]
        values = _parse_equipment_fields(child)
        equipment.append(
            ShipEquipment(
                equipment_type=span.key,
                amount=values.amount,
                owner=values.owner,
                creator=values.creator,
                version_name=values.version_name,
                raw_block=child,
                source_index=len(equipment),
            )
        )
    return Ship(
        name=_scalar_value(body, "name"),
        definition=_scalar_value(body, "definition"),
        equipment=equipment,
        pride_of_the_fleet=_optional_bool(body, "pride_of_the_fleet") or False,
        raw_block=body,
        source_index=source_index,
    )


# Blocks of an air base that are not a wing: the ace assigned to the wing above.
_AIR_BASE_BLOCKS = frozenset({"ace"})


def _air_wing_spans(location_body: str) -> list[AssignmentSpan]:
    """The wing blocks (``equipment_type = { ... }``) of one air base."""

    return [
        span
        for span in top_level_assignments(location_body)
        if span.is_block
        and span.body_start is not None
        and span.body_end is not None
        and span.key not in _AIR_BASE_BLOCKS
    ]


def _parse_air_wings(text: str) -> list[AirWing]:
    result: list[AirWing] = []
    location_index = 0
    for outer in _block_spans(text, "air_wings"):
        assert outer.body_start is not None and outer.body_end is not None
        body = text[outer.body_start : outer.body_end]
        for location_span in top_level_assignments(body):
            if (
                not location_span.key.isdigit()
                or not location_span.is_block
                or location_span.body_start is None
                or location_span.body_end is None
            ):
                continue
            location = int(location_span.key)
            location_body = body[location_span.body_start : location_span.body_end]
            for equipment_span in _air_wing_spans(location_body):
                assert (
                    equipment_span.body_start is not None
                    and equipment_span.body_end is not None
                )
                equipment_body = location_body[
                    equipment_span.body_start : equipment_span.body_end
                ]
                values = _parse_equipment_fields(equipment_body)
                result.append(
                    AirWing(
                        location=location,
                        equipment_type=equipment_span.key,
                        amount=values.amount,
                        owner=values.owner,
                        creator=values.creator,
                        version_name=values.version_name,
                        raw_block=equipment_body,
                        source_index=len(result),
                        source_location_index=location_index,
                    )
                )
            location_index += 1
    return result


def _parse_equipment_fields(body: str) -> ShipEquipment:
    """Read the fields a ship equipment entry and an air wing share."""

    return ShipEquipment(
        equipment_type="",
        amount=_optional_int(body, "amount") or 0,
        owner=_scalar_value(body, "owner"),
        creator=_scalar_value(body, "creator"),
        version_name=_scalar_value(body, "version_name"),
    )


def _parse_battalions(body: str) -> list[Battalion]:
    result: list[Battalion] = []
    for span in top_level_assignments(body):
        if not span.is_block or span.body_start is None or span.body_end is None:
            continue
        child = body[span.body_start : span.body_end]
        x = _optional_int(child, "x")
        y = _optional_int(child, "y")
        if x is None or y is None:
            continue
        result.append(Battalion(span.key, x, y))
    return result


def _set_scalar(body: str, key: str, value: str | None) -> str:
    """``patching.set_scalar`` that keeps a block written on one line on one line."""

    if value is not None and "\n" not in body and not assignment_spans(body, key):
        content = body.rstrip()
        return f"{content} {key} = {as_scalar(value)}" + (body[len(content):] or " ")
    return set_scalar(body, key, value)


def _set_block(body: str, key: str, value: str | None) -> str:
    """``patching.set_block`` that keeps a block written on one line on one line."""

    if value is not None and "\n" not in body and not assignment_spans(body, key):
        inner = value.strip()
        if not parse(inner).comments:
            compact = " ".join(line.strip() for line in inner.splitlines() if line.strip())
            content = body.rstrip()
            rendered = f"{key} = {{ {compact} }}" if compact else f"{key} = {{ }}"
            return f"{content} {rendered}" + (body[len(content):] or " ")
    return set_block(body, key, value)


_TEMPLATE_FIELDS = ("name", "battalions", "support", "division_names_group", "priority")
_DIVISION_FIELDS = (
    "name",
    "name_order",
    "location",
    "division_template",
    "start_experience_factor",
    "start_equipment_factor",
)
_EQUIPMENT_FIELDS = ("amount", "owner", "creator", "version_name")


def _changed_fields(
    item: object,
    baseline: object,
    names: tuple[str, ...],
    all_fields: bool,
) -> set[str]:
    """The fields of ``item`` whose value differs from ``baseline``.

    ``baseline`` is the same kind of item read back from the source body, so a
    field the caller left alone, or one the model cannot represent (it reads
    back as the default on both sides), is never rewritten.
    """

    if all_fields:
        return set(names)
    return {name for name in names if getattr(item, name) != getattr(baseline, name)}


def _patch_battalion_block(
    body: str,
    key: str,
    battalions: list[Battalion],
) -> str:
    """Patch a ``regiments`` or ``support`` block without dropping unmodeled fields."""

    span = _block_span(body, key)
    if span is None or span.body_start is None or span.body_end is None:
        return _set_block(body, key, _serialize_battalions(battalions) or None)
    current = body[span.body_start : span.body_end]
    existing: list[tuple[AssignmentSpan, Battalion]] = []
    for child_span in top_level_assignments(current):
        if (
            not child_span.is_block
            or child_span.body_start is None
            or child_span.body_end is None
        ):
            continue
        child_body = current[child_span.body_start : child_span.body_end]
        x = _optional_int(child_body, "x")
        y = _optional_int(child_body, "y")
        if x is None or y is None:
            continue
        existing.append((child_span, Battalion(child_span.key, x, y)))

    assigned_existing: dict[int, Battalion] = {}
    matched_desired: set[int] = set()
    # 1. Exact matches keep their source block byte-for-byte.
    for d_idx, battalion in enumerate(battalions):
        for e_idx, (_, old) in enumerate(existing):
            if e_idx not in assigned_existing and old == battalion:
                assigned_existing[e_idx] = battalion
                matched_desired.add(d_idx)
                break
    # 2. Same grid cell (unit type changed) keeps the cell's unmodeled fields.
    for d_idx, battalion in enumerate(battalions):
        if d_idx in matched_desired:
            continue
        for e_idx, (_, old) in enumerate(existing):
            if e_idx not in assigned_existing and (old.x, old.y) == (
                battalion.x,
                battalion.y,
            ):
                assigned_existing[e_idx] = battalion
                matched_desired.add(d_idx)
                break
    # 3. Same unit type (grid cell moved) keeps the battalion's unmodeled fields.
    for d_idx, battalion in enumerate(battalions):
        if d_idx in matched_desired:
            continue
        for e_idx, (_, old) in enumerate(existing):
            if e_idx not in assigned_existing and old.unit_type == battalion.unit_type:
                assigned_existing[e_idx] = battalion
                matched_desired.add(d_idx)
                break

    for e_idx in reversed(range(len(existing))):
        child_span, old_battalion = existing[e_idx]
        target = assigned_existing.get(e_idx)
        if target is None:
            current = replace_assignment(current, child_span, None)
            continue
        if target == old_battalion:
            continue
        assert child_span.body_start is not None and child_span.body_end is not None
        child_body = current[child_span.body_start : child_span.body_end]
        if target.x != old_battalion.x:
            child_body = _set_scalar(child_body, "x", str(target.x))
        if target.y != old_battalion.y:
            child_body = _set_scalar(child_body, "y", str(target.y))
        current = replace_assignment_body(current, child_span, child_body)
        if target.unit_type != old_battalion.unit_type:
            new_key = require_key(target.unit_type, "a battalion type")
            key_end = next(
                item.key.end
                for item in parse(current).root.assignments()
                if item.start == child_span.start
            )
            current = current[: child_span.start] + new_key + current[key_end:]

    for d_idx, battalion in enumerate(battalions):
        if d_idx in matched_desired:
            continue
        rendered = (
            f"{require_key(battalion.unit_type, 'a battalion type')} = "
            f"{{ x = {battalion.x} y = {battalion.y} }}"
        )
        if "\n" not in current:
            content = current.rstrip()
            current = (f"{content} {rendered}" if content else f" {rendered}") + (
                current[len(content) :] or " "
            )
        else:
            current = append_assignment(current, rendered)

    if not battalions:
        doc = parse(current)
        if not doc.root.items and not doc.comments:
            return _set_block(body, key, None)
    return replace_assignment_body(body, span, current)


def _patch_template_body(
    body: str,
    template: DivisionTemplate,
    *,
    all_fields: bool = False,
) -> str:
    fields = _changed_fields(
        template, _parse_template(body, -1), _TEMPLATE_FIELDS, all_fields
    )
    if "name" in fields:
        body = _set_scalar(body, "name", pdx_string(template.name))
    if "division_names_group" in fields:
        body = _set_scalar(
            body,
            "division_names_group",
            pdx_value(template.division_names_group) if template.division_names_group else None,
        )
    if "battalions" in fields:
        body = _patch_battalion_block(body, "regiments", template.battalions)
    if "support" in fields:
        body = _patch_battalion_block(body, "support", template.support)
    if "priority" in fields:
        body = _set_scalar(
            body,
            "priority",
            str(template.priority) if template.priority is not None else None,
        )
    return body


def _patch_division_body(
    body: str,
    division: DivisionUnit,
    *,
    all_fields: bool = False,
) -> str:
    fields = _changed_fields(
        division, _parse_division(body, -1), _DIVISION_FIELDS, all_fields
    )
    if "name" in fields:
        body = _set_scalar(body, "name", pdx_string(division.name) if division.name else None)
    if "name_order" in fields:
        span = _block_span(body, "division_name")
        if division.name_order is None:
            if (
                span is not None
                and span.body_start is not None
                and span.body_end is not None
            ):
                current = body[span.body_start : span.body_end]
                current = _set_scalar(current, "name_order", None)
                current = _set_scalar(current, "is_name_ordered", None)
                doc = parse(current)
                if doc.root.items or doc.comments:
                    body = replace_assignment_body(body, span, current)
                else:
                    body = _set_block(body, "division_name", None)
            else:
                body = _set_block(body, "division_name", None)
        elif (
            span is not None
            and span.body_start is not None
            and span.body_end is not None
        ):
            current = body[span.body_start : span.body_end]
            current = _set_scalar(current, "is_name_ordered", "yes")
            current = _set_scalar(current, "name_order", str(division.name_order))
            body = replace_assignment_body(body, span, current)
        else:
            current = _set_scalar("", "is_name_ordered", "yes")
            current = _set_scalar(current, "name_order", str(division.name_order))
            body = _set_block(body, "division_name", current)
    if "location" in fields:
        body = _set_scalar(body, "location", str(division.location))
    if "division_template" in fields:
        body = _set_scalar(
            body,
            "division_template",
            pdx_string(division.division_template),
        )
    for field_name in ("start_experience_factor", "start_equipment_factor"):
        if field_name in fields:
            value = getattr(division, field_name)
            body = _set_scalar(
                body,
                field_name,
                pdx_value(value) if value is not None else None,
            )
    return body


def _patch_equipment_fields(
    body: str,
    item: ShipEquipment | AirWing,
    *,
    all_fields: bool = False,
) -> str:
    """Patch ``amount``, ``owner``, ``creator`` and ``version_name`` of a ship
    equipment entry or an air wing."""

    fields = _changed_fields(
        item, _parse_equipment_fields(body), _EQUIPMENT_FIELDS, all_fields
    )
    if "amount" in fields:
        body = _set_scalar(body, "amount", str(item.amount))
    for field_name in ("owner", "creator"):
        if field_name in fields:
            value = getattr(item, field_name)
            body = _set_scalar(body, field_name, pdx_value(value) if value else None)
    if "version_name" in fields:
        body = _set_scalar(
            body,
            "version_name",
            pdx_string(item.version_name) if item.version_name else None,
        )
    return body


def _patch_ship_equipment_body(
    body: str,
    equipment: ShipEquipment,
    *,
    all_fields: bool = False,
) -> str:
    return _patch_equipment_fields(body, equipment, all_fields=all_fields)


def _patch_ship_body(
    body: str,
    ship: Ship,
    *,
    all_fields: bool = False,
) -> str:
    fields = _changed_fields(
        ship,
        _parse_ship(body, -1),
        ("name", "definition", "pride_of_the_fleet"),
        all_fields,
    )
    if "name" in fields:
        # Ships may be named by ``ordered_name`` instead; an empty name stays out.
        body = _set_scalar(body, "name", pdx_string(ship.name) if ship.name else None)
    if "definition" in fields:
        body = _set_scalar(body, "definition", pdx_value(ship.definition))
    if "pride_of_the_fleet" in fields:
        body = _set_scalar(
            body,
            "pride_of_the_fleet",
            "yes" if ship.pride_of_the_fleet else None,
        )
    current = _block_value(body, "equipment")
    patched = _patch_repeated_blocks(
        current,
        ship.equipment,
        key=lambda item: item.equipment_type,
        render=lambda item: serialize_ship_equipment(item),
        patch=lambda child, item: _patch_ship_equipment_body(child, item),
        existing_keys={
            span.key
            for span in top_level_assignments(current)
            if span.is_block
        },
    )
    if all_fields or patched != current:
        body = _set_block(body, "equipment", patched or None)
    return body


def _patch_task_force_body(
    body: str,
    task_force: TaskForce,
    *,
    all_fields: bool = False,
) -> str:
    fields = _changed_fields(
        task_force, _parse_task_force(body, -1), ("name", "location"), all_fields
    )
    if "name" in fields:
        body = _set_scalar(body, "name", pdx_string(task_force.name))
    if "location" in fields:
        body = _set_scalar(body, "location", str(task_force.location))
    return _patch_repeated_blocks(
        body,
        task_force.ships,
        key=lambda _item: "ship",
        render=lambda item: serialize_ship(item),
        patch=lambda child, item: _patch_ship_body(child, item),
        existing_keys={"ship"},
    )


def _patch_fleet_body(
    body: str,
    fleet: Fleet,
    *,
    all_fields: bool = False,
) -> str:
    fields = _changed_fields(
        fleet, _parse_fleet(body, -1), ("name", "naval_base"), all_fields
    )
    if "name" in fields:
        body = _set_scalar(body, "name", pdx_string(fleet.name))
    if "naval_base" in fields:
        body = _set_scalar(body, "naval_base", str(fleet.naval_base))
    return _patch_repeated_blocks(
        body,
        fleet.task_forces,
        key=lambda _item: "task_force",
        render=lambda item: serialize_task_force(item),
        patch=lambda child, item: _patch_task_force_body(child, item),
        existing_keys={"task_force"},
    )


def _patch_air_wing_body(
    body: str,
    wing: AirWing,
    *,
    all_fields: bool = False,
) -> str:
    return _patch_equipment_fields(body, wing, all_fields=all_fields)


def _matches_span_body(item: _SourceBlock, span_body: str) -> bool:
    """Whether ``item`` originated from ``span_body`` (or has no source snapshot)."""

    if not item.raw_block or item.raw_block == span_body:
        return True
    return repair(item.raw_block) == span_body


def _source_owners(
    items: Sequence[_T],
    patch: Callable[[str, _T], str],
    span_bodies: Sequence[str],
) -> tuple[dict[int, _T], list[_T]]:
    """Which item owns each source block, and which items are new.

    When several items name the same block (a loaded item and copies of it),
    the block belongs to the original: the item that was copied the fewest
    times, and among equals the one that changes the fewest lines of the
    block. Items whose ``source_index`` falls outside ``span_bodies`` or whose
    recorded source block belongs to another container are treated as new
    items so they are written instead of dropped.
    """

    named: dict[int, list[_T]] = {}
    for item in items:
        index: int = item.source_index
        if 0 <= index < len(span_bodies) and _matches_span_body(
            item, span_bodies[index]
        ):
            named.setdefault(index, []).append(item)
    owners: dict[int, _T] = {}
    for index, group in named.items():
        owner = group[0]
        if len(group) > 1:
            owner = min(
                group,
                key=lambda item: (
                    getattr(item, "_copy_depth", 0),
                    _changed_lines(span_bodies[index], patch, item),
                ),
            )
        owners[index] = owner
    owned = {id(owner) for owner in owners.values()}
    return owners, [item for item in items if id(item) not in owned]


def _changed_lines(raw: str, patch: Callable[[str, _T], str], item: _T) -> int:
    """How many lines of its source block ``item`` would change."""

    patched = patch(raw, item)
    if patched == raw:
        return 0
    before, after = raw.split("\n"), patched.split("\n")
    same = sum(
        block.size
        for block in SequenceMatcher(None, before, after, autojunk=False).get_matching_blocks()
    )
    return max(len(before), len(after)) - same


def _patch_templates(
    text: str,
    templates: list[DivisionTemplate],
) -> str:
    spans = [
        span
        for span in top_level_assignments(text)
        if span.key == "division_template"
        and span.is_block
        and span.body_start is not None
        and span.body_end is not None
    ]
    span_bodies = [
        text[span.body_start : span.body_end]
        for span in spans
        if span.body_start is not None and span.body_end is not None
    ]
    source, new_templates = _source_owners(templates, _patch_template_body, span_bodies)
    for source_index, span in reversed(list(enumerate(spans))):
        template = source.get(source_index)
        if template is None:
            text = replace_assignment(text, span, None)
            continue
        assert span.body_start is not None
        assert span.body_end is not None
        body = text[span.body_start : span.body_end]
        text = replace_assignment_body(
            text,
            span,
            _patch_template_body(body, template),
        )
    for template in new_templates:
        text = append_assignment(text, serialize_division_template(template))
    return text


def _patch_units_collection(
    text: str,
    items: list[_T],
    *,
    entry_key: str,
    render: Callable[[_T], str],
    patch: Callable[[str, _T], str],
) -> str:
    """Patch ``division`` or ``fleet`` blocks across every top-level ``units`` block."""

    units_spans = _block_spans(text, "units")
    if not units_spans:
        units_body = "\n\n".join(render(item) for item in items)
        return set_block(text, "units", units_body or None)

    block_entries: list[list[tuple[int, AssignmentSpan]]] = []
    span_bodies: list[str] = []
    last_with_entries: int | None = None
    for block_index, units in enumerate(units_spans):
        assert units.body_start is not None and units.body_end is not None
        units_body = text[units.body_start : units.body_end]
        entries: list[tuple[int, AssignmentSpan]] = []
        for span in top_level_assignments(units_body):
            if (
                span.key == entry_key
                and span.is_block
                and span.body_start is not None
                and span.body_end is not None
            ):
                entries.append((len(span_bodies), span))
                span_bodies.append(units_body[span.body_start : span.body_end])
        if entries:
            last_with_entries = block_index
        block_entries.append(entries)

    source, new_items = _source_owners(items, patch, span_bodies)
    append_block_index = (
        last_with_entries if last_with_entries is not None else len(units_spans) - 1
    )

    for block_index in reversed(range(len(units_spans))):
        units = units_spans[block_index]
        assert units.body_start is not None and units.body_end is not None
        units_body = text[units.body_start : units.body_end]
        for source_index, span in reversed(block_entries[block_index]):
            item = source.get(source_index)
            if item is None:
                units_body = replace_assignment(units_body, span, None)
                continue
            assert span.body_start is not None and span.body_end is not None
            body = units_body[span.body_start : span.body_end]
            units_body = replace_assignment_body(
                units_body,
                span,
                patch(body, item),
            )
        if block_index == append_block_index:
            for item in new_items:
                units_body = append_assignment(units_body, render(item))
        text = replace_assignment_body(text, units, units_body)
    return text


def _patch_divisions(
    text: str,
    divisions: list[DivisionUnit],
) -> str:
    return _patch_units_collection(
        text,
        divisions,
        entry_key="division",
        render=serialize_division_unit,
        patch=_patch_division_body,
    )


def _patch_fleets(text: str, fleets: list[Fleet]) -> str:
    return _patch_units_collection(
        text,
        fleets,
        entry_key="fleet",
        render=serialize_fleet,
        patch=_patch_fleet_body,
    )


def _serialize_air_wings(air_wings: list[AirWing]) -> str:
    grouped: dict[int, list[AirWing]] = {}
    for wing in air_wings:
        grouped.setdefault(wing.location, []).append(wing)
    locations: list[str] = []
    for location, wings in grouped.items():
        children = "\n\n".join(
            _wrap_block(
                require_key(wing.equipment_type, "an air wing equipment type"),
                _patch_air_wing_body(
                    wing.raw_block,
                    wing,
                    all_fields=not wing.raw_block,
                ),
                1,
            )
            for wing in wings
        )
        locations.append(_wrap_block(str(location), children, 0))
    return _wrap_block("air_wings", "\n\n".join(locations), 0)


def _patch_air_wings(text: str, air_wings: list[AirWing]) -> str:
    outer_spans = _block_spans(text, "air_wings")
    if not outer_spans:
        return append_assignment(text, _serialize_air_wings(air_wings)) if air_wings else text

    outer_locations: list[list[tuple[int, AssignmentSpan, list[AssignmentSpan]]]] = []
    span_bodies: list[str] = []
    first_location: dict[int, tuple[int, int]] = {}
    global_location_index = 0
    for outer_index, outer in enumerate(outer_spans):
        assert outer.body_start is not None and outer.body_end is not None
        outer_body = text[outer.body_start : outer.body_end]
        locations_in_outer: list[tuple[int, AssignmentSpan, list[AssignmentSpan]]] = []
        for location_span in top_level_assignments(outer_body):
            if (
                not location_span.key.isdigit()
                or not location_span.is_block
                or location_span.body_start is None
                or location_span.body_end is None
            ):
                continue
            location_body = outer_body[location_span.body_start : location_span.body_end]
            wing_spans = _air_wing_spans(location_body)
            for child in wing_spans:
                assert child.body_start is not None and child.body_end is not None
                span_bodies.append(location_body[child.body_start : child.body_end])
            local_index = len(locations_in_outer)
            first_location.setdefault(int(location_span.key), (outer_index, local_index))
            locations_in_outer.append((global_location_index, location_span, wing_spans))
            global_location_index += 1
        outer_locations.append(locations_in_outer)

    source, _ = _source_owners(air_wings, _patch_air_wing_body, span_bodies)
    # Indices are global across all air_wings blocks and location occurrences.
    children_by_outer: list[list[list[tuple[AssignmentSpan, AirWing | None]]]] = []
    source_index = 0
    retained: set[int] = set()
    for locations_in_outer in outer_locations:
        children_by_location: list[list[tuple[AssignmentSpan, AirWing | None]]] = []
        for location_index, location_span, wing_spans in locations_in_outer:
            children: list[tuple[AssignmentSpan, AirWing | None]] = []
            for child in wing_spans:
                wing = source.get(source_index)
                if wing is not None and (
                    wing.source_location_index == location_index
                    and wing.location == int(location_span.key)
                    and _matches_span_body(wing, span_bodies[source_index])
                ):
                    retained.add(id(wing))
                else:
                    wing = None
                children.append((child, wing))
                source_index += 1
            children_by_location.append(children)
        children_by_outer.append(children_by_location)

    # New and relocated wings are appended to the first matching location;
    # existing occurrences never move just because the supplied list is reordered.
    pending: dict[int, list[AirWing]] = {}
    for wing in air_wings:
        if id(wing) not in retained:
            pending.setdefault(wing.location, []).append(wing)

    # Pre-build pending new-location blocks so any invalid key raises before editing.
    pending_existing: dict[int, list[AirWing]] = {
        loc: pending.pop(loc)
        for loc in list(pending)
        if loc in first_location
    }

    for outer_index in reversed(range(len(outer_spans))):
        outer = outer_spans[outer_index]
        assert outer.body_start is not None and outer.body_end is not None
        outer_body = text[outer.body_start : outer.body_end]
        locations_in_outer = outer_locations[outer_index]
        for local_index in reversed(range(len(locations_in_outer))):
            _, location, _ = locations_in_outer[local_index]
            assert location.body_start is not None and location.body_end is not None
            location_body = outer_body[location.body_start : location.body_end]
            for child, wing in reversed(children_by_outer[outer_index][local_index]):
                if wing is None:
                    # Delete only the assignment, leaving adjacent comments intact.
                    location_body = location_body[: child.start] + location_body[child.end :]
                    continue
                assert child.body_start is not None and child.body_end is not None
                location_body = replace_assignment_body(
                    location_body,
                    child,
                    _patch_air_wing_body(
                        location_body[child.body_start : child.body_end], wing
                    ),
                )
                if child.key != wing.equipment_type:
                    new_key = require_key(
                        wing.equipment_type, "an air wing equipment type"
                    )
                    key_end = next(
                        item.key.end
                        for item in parse(location_body).root.assignments()
                        if item.start == child.start
                    )
                    location_body = (
                        location_body[: child.start] + new_key + location_body[key_end:]
                    )
            if first_location[int(location.key)] == (outer_index, local_index):
                for wing in pending_existing.pop(int(location.key), []):
                    location_body = append_assignment(
                        location_body,
                        _wrap_block(
                            require_key(
                                wing.equipment_type, "an air wing equipment type"
                            ),
                            _patch_air_wing_body(
                                wing.raw_block, wing, all_fields=not wing.raw_block
                            ),
                            0,
                        ),
                    )
            # Keep empty wrappers: they can still contain comments and unknown fields.
            outer_body = replace_assignment_body(outer_body, location, location_body)
        if outer_index == len(outer_spans) - 1:
            for location_id, wings in pending.items():
                rendered_children = "\n\n".join(
                    _wrap_block(
                        require_key(
                            wing.equipment_type, "an air wing equipment type"
                        ),
                        _patch_air_wing_body(
                            wing.raw_block, wing, all_fields=not wing.raw_block
                        ),
                        1,
                    )
                    for wing in wings
                )
                outer_body = append_assignment(
                    outer_body, _wrap_block(str(location_id), rendered_children, 0)
                )
        text = replace_assignment_body(text, outer, outer_body)
    return text


def _patch_repeated_blocks(
    body: str,
    items: list[_T],
    *,
    key: Callable[[_T], str],
    render: Callable[[_T], str],
    patch: Callable[[str, _T], str],
    existing_keys: set[str] | None = None,
) -> str:
    item_keys = {key(item) for item in items}
    spans = [
        span
        for span in top_level_assignments(body)
        if span.is_block
        and span.body_start is not None
        and span.body_end is not None
        and span.key in (existing_keys if existing_keys is not None else item_keys)
    ]
    span_bodies = [
        body[span.body_start : span.body_end]
        for span in spans
        if span.body_start is not None and span.body_end is not None
    ]
    source, new_items = _source_owners(items, patch, span_bodies)
    for source_index, span in reversed(list(enumerate(spans))):
        item = source.get(source_index)
        if item is None:
            body = replace_assignment(body, span, None)
            continue
        if span.key != key(item):
            body = replace_assignment(body, span, render(item))
            continue
        assert span.body_start is not None
        assert span.body_end is not None
        child = body[span.body_start : span.body_end]
        body = replace_assignment_body(body, span, patch(child, item))
    for item in new_items:
        body = append_assignment(body, render(item))
    return body


def _serialize_battalions(battalions: list[Battalion]) -> str:
    return "\n".join(
        f"{require_key(battalion.unit_type, 'a battalion type')} = {{ x = {battalion.x} y = {battalion.y} }}"
        for battalion in battalions
    )


def _block_spans(body: str, key: str) -> list[AssignmentSpan]:
    return [
        span
        for span in top_level_assignments(body)
        if span.key == key
        and span.is_block
        and span.body_start is not None
        and span.body_end is not None
    ]


def _block_span(body: str, key: str) -> AssignmentSpan | None:
    spans = _block_spans(body, key)
    return spans[0] if spans else None


def _block_value(body: str, key: str) -> str:
    span = _block_span(body, key)
    if span is None or span.body_start is None or span.body_end is None:
        return ""
    return body[span.body_start : span.body_end]


def _scalar_value(body: str, key: str) -> str:
    for span in top_level_assignments(body):
        if span.key == key and not span.is_block:
            return _unquote(body[span.value_start : span.value_end])
    return ""


def _optional_int(body: str, key: str) -> int | None:
    value = _scalar_value(body, key)
    try:
        return int(value)
    except ValueError:
        return None


def _optional_float(body: str, key: str) -> float | None:
    value = _scalar_value(body, key)
    try:
        return float(value)
    except ValueError:
        return None


def _optional_bool(body: str, key: str) -> bool | None:
    value = _scalar_value(body, key).lower()
    if value in {"yes", "true", "1"}:
        return True
    if value in {"no", "false", "0"}:
        return False
    return None


def _unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return text


def _scalar_mapping(body: str) -> dict[str, str]:
    return {
        span.key: _unquote(body[span.value_start : span.value_end])
        for span in top_level_assignments(body)
        if not span.is_block
    }


def _dlc_conditions(body: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    required: list[str] = []
    excluded: list[str] = []

    def walk(fragment: str, negated: bool = False) -> None:
        for span in top_level_assignments(fragment):
            if not span.is_block:
                if span.key.lower() == "has_dlc":
                    value = _unquote(fragment[span.value_start : span.value_end])
                    (excluded if negated else required).append(value)
                continue
            if span.body_start is None or span.body_end is None:
                continue
            walk(
                fragment[span.body_start : span.body_end],
                negated ^ (span.key.upper() == "NOT"),
            )

    walk(body)
    return _merge_unique((), required), _merge_unique((), excluded)


def _limit_block_value(body: str) -> str | None:
    for span in top_level_assignments(body):
        if (
            span.key.lower() == "limit"
            and span.is_block
            and span.body_start is not None
            and span.body_end is not None
        ):
            return body[span.body_start : span.body_end]
    return None


def _conditioned_conditional_block(
    child: str,
    required_dlc: tuple[str, ...],
    excluded_dlc: tuple[str, ...],
    date: str,
) -> tuple[
    list[tuple[str, AssignmentSpan, tuple[str, ...], tuple[str, ...], str]],
    tuple[tuple[str, ...], tuple[str, ...]] | None,
]:
    found_required, found_excluded = _dlc_conditions(
        _limit_block_value(child) or ""
    )
    positive_required = _merge_unique(required_dlc, found_required)
    positive_excluded = _merge_unique(excluded_dlc, found_excluded)
    negative_required = _merge_unique(required_dlc, found_excluded)
    negative_excluded = _merge_unique(excluded_dlc, found_required)

    positive = child
    branch_bodies: list[tuple[str, str]] = []
    ignored = [
        item
        for item in top_level_assignments(child)
        if item.key.lower() in {"limit", "else", "else_if"}
    ]
    for item in ignored:
        key = item.key.lower()
        if (
            key in {"else", "else_if"}
            and item.is_block
            and item.body_start is not None
            and item.body_end is not None
        ):
            branch_bodies.append((key, child[item.body_start : item.body_end]))
    for item in reversed(ignored):
        positive = replace_assignment(positive, item, None)

    result = _conditioned_assignments(
        positive,
        positive_required,
        positive_excluded,
        date,
    )
    branch_state: tuple[tuple[str, ...], tuple[str, ...]] | None = (
        negative_required,
        negative_excluded,
    )
    for key, branch_body in branch_bodies:
        if branch_state is None:
            break
        branch_required, branch_excluded = branch_state
        if key == "else_if" or _limit_block_value(branch_body) is not None:
            nested, branch_state = _conditioned_conditional_block(
                branch_body,
                branch_required,
                branch_excluded,
                date,
            )
            result.extend(nested)
        else:
            result.extend(
                _conditioned_assignments(
                    branch_body,
                    branch_required,
                    branch_excluded,
                    date,
                )
            )
            branch_state = None
    return result, branch_state


def _conditioned_assignments(
    body: str,
    required_dlc: tuple[str, ...] = (),
    excluded_dlc: tuple[str, ...] = (),
    date: str = "",
) -> list[
    tuple[str, AssignmentSpan, tuple[str, ...], tuple[str, ...], str]
]:
    """Flatten assignments while retaining simple ``IF``/``ELSE`` DLC gates."""

    result: list[
        tuple[str, AssignmentSpan, tuple[str, ...], tuple[str, ...], str]
    ] = []
    pending_else: tuple[tuple[str, ...], tuple[str, ...]] | None = None
    for span in top_level_assignments(body):
        if not span.is_block or span.body_start is None or span.body_end is None:
            pending_else = None
            result.append((body, span, required_dlc, excluded_dlc, date))
            continue
        child = body[span.body_start : span.body_end]
        key = span.key.lower()
        if key == "if":
            nested, pending_else = _conditioned_conditional_block(
                child,
                required_dlc,
                excluded_dlc,
                date,
            )
            result.extend(nested)
            continue
        if key == "else_if" and pending_else is not None:
            nested, pending_else = _conditioned_conditional_block(
                child,
                pending_else[0],
                pending_else[1],
                date,
            )
            result.extend(nested)
            continue
        if key == "else" and pending_else is not None:
            if _limit_block_value(child) is not None:
                nested, pending_else = _conditioned_conditional_block(
                    child,
                    pending_else[0],
                    pending_else[1],
                    date,
                )
                result.extend(nested)
            else:
                result.extend(
                    _conditioned_assignments(
                        child,
                        pending_else[0],
                        pending_else[1],
                        date,
                    )
                )
                pending_else = None
            continue
        pending_else = None
        result.append((body, span, required_dlc, excluded_dlc, date))
        result.extend(
            _conditioned_assignments(
                child,
                required_dlc,
                excluded_dlc,
                span.key if _DATE_KEY_RE.fullmatch(span.key) else date,
            )
        )
    return result


_DATE_KEY_RE = re.compile(r"\d{1,4}\.\d{1,2}\.\d{1,2}(?:\.\d{1,2})?")


def _merge_unique(
    first: Sequence[str],
    second: Sequence[str],
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            (
                *normalize_dlc_names(first),
                *normalize_dlc_names(second),
            )
        )
    )


def _infer_oob_kind(
    templates: list[DivisionTemplate],
    divisions: list[DivisionUnit],
    fleets: list[Fleet],
    air_wings: list[AirWing],
) -> OOBKind:
    populated: set[AssignedOOBKind] = set()
    if templates or divisions:
        populated.add("land")
    if fleets:
        populated.add("naval")
    if air_wings:
        populated.add("air")
    if len(populated) > 1:
        return "mixed"
    if populated:
        return next(iter(populated))
    return "land"


def _wrap_block(key: str, body: str, indent: int) -> str:
    prefix = "\t" * indent
    inner_prefix = "\t" * (indent + 1)
    lines = textwrap.dedent(body).strip().splitlines()
    later = [line for line in lines[1:] if line.strip()]
    if later:
        # A body cut out of a file: its first line lost the indentation that
        # the other lines still carry.
        margin = min(len(line) - len(line.lstrip(" \t")) for line in later)
        lines = [lines[0], *(line[margin:] if line.strip() else line for line in lines[1:])]
    inner = "\n".join(inner_prefix + line.rstrip() for line in lines)
    if inner:
        return f"{prefix}{key} = {{\n{inner}\n{prefix}}}"
    return f"{prefix}{key} = {{\n{prefix}}}"


def _infer_country_tag(name: str) -> str:
    prefix = name.split("_", 1)[0]
    return (
        prefix
        if len(prefix) == 3
        and prefix.isalnum()
        and prefix.upper() == prefix
        else ""
    )


def _issue(
    oob: OrderOfBattle,
    message: str,
    code: str,
    *,
    severity: str = "error",
) -> ValidationIssue:
    return ValidationIssue(
        message=f"OOB '{oob.name}': {message}",
        severity=severity,
        code=code,
        country_tag=oob.country_tag or None,
        file_path=str(oob.path) if oob.path is not None else None,
    )
