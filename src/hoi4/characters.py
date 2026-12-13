"""Source-preserving HOI4 character models and serializers.

Character definitions are unusually polymorphic: one character may expose
several roles, and DLC variants repeat ``instance`` blocks with independent
``allowed`` conditions.  This module retains those occurrences explicitly so
callers can edit them without flattening or discarding unmodeled source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, TypeAlias, TypedDict, cast

from .patching import (
    AssignmentSpan,
    append_assignment,
    replace_assignment,
    replace_assignment_body,
    set_block,
    set_scalar,
    top_level_assignments,
)
from .script import pdx_string
from .syntax import Block, Scalar, parse, quote, require_key
from .textio import read_text

PortraitChannel = Literal["civilian", "army", "navy"]
PORTRAIT_CHANNELS = frozenset({"civilian", "army", "navy"})
ArmyCommanderKind = Literal["corps_commander", "field_marshal"]
ROLE_KEYS = frozenset(
    {"country_leader", "advisor", "corps_commander", "field_marshal", "navy_leader"}
)


@dataclass
class CharacterPortrait:
    """One portrait of a character: the channel (``civilian``, ``army``, ``navy``) and its sprites.

    Raises ``ValueError`` when ``channel`` is not ``civilian``, ``army`` or ``navy``.
    """

    channel: PortraitChannel = "civilian"
    large: str = ""
    small: str = ""
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        if self.channel not in PORTRAIT_CHANNELS:
            raise ValueError(
                "CharacterPortrait.channel must be 'civilian', 'army', or 'navy', "
                f"got {self.channel!r}"
            )


@dataclass
class CountryLeaderRole:
    """The ``country_leader`` role: the sub-ideology the character leads with, and traits."""

    ideology: str = "liberalism"
    expire: str = "1965.1.1.1"
    traits: list[str] = field(default_factory=list)
    id: int = -1
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)
    source_occurrence: int = -1


@dataclass
class AdvisorRole:
    """The ``advisor`` role: the slot, the political power cost and the idea token.

    ``allowed``, ``visible``, ``available`` and ``ai_will_do`` are block bodies.
    """

    slot: str = "political_advisor"
    traits: list[str] = field(default_factory=list)
    cost: int = 100
    idea_token: str = ""
    ledger: str = ""
    allowed: str = ""
    visible: str = ""
    available: str = ""
    ai_will_do: str = "factor = 1"
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)
    source_occurrence: int = -1


@dataclass
class ArmyCommanderRole:
    """A ``corps_commander`` or ``field_marshal`` role with its skills and traits.

    Raises ``ValueError`` when ``kind`` is neither.
    """

    kind: ArmyCommanderKind = "corps_commander"
    skill: int = 1
    attack_skill: int = 1
    defense_skill: int = 1
    planning_skill: int = 1
    logistics_skill: int = 1
    traits: list[str] = field(default_factory=list)
    legacy_id: int = -1
    visible: str = ""
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)
    source_occurrence: int = -1

    def __post_init__(self) -> None:
        if self.kind not in {"corps_commander", "field_marshal"}:
            raise ValueError(
                "ArmyCommanderRole.kind must be 'corps_commander' or 'field_marshal'"
            )


@dataclass
class NavyLeaderRole:
    """The ``navy_leader`` role with its skills and traits."""

    skill: int = 1
    attack_skill: int = 1
    defense_skill: int = 1
    maneuvering_skill: int = 1
    coordination_skill: int = 1
    traits: list[str] = field(default_factory=list)
    legacy_id: int = -1
    visible: str = ""
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)
    source_occurrence: int = -1


CharacterRole: TypeAlias = (
    CountryLeaderRole | AdvisorRole | ArmyCommanderRole | NavyLeaderRole
)


class _ParsedScope(TypedDict):
    name: str
    portraits: list[CharacterPortrait]
    roles: list[CharacterRole]


@dataclass
class CharacterInstance:
    """One ``instance`` of a character: another name, portraits and roles, used when ``allowed`` holds."""

    allowed: str = ""
    name: str = ""
    portraits: list[CharacterPortrait] = field(default_factory=list)
    roles: list[CharacterRole] = field(default_factory=list)
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)
    source_occurrence: int = -1


@dataclass
class Character:
    """A character of ``common/characters``: name, portraits, roles and instances.

    ``name`` is a localisation key or text. ``path``, ``raw_block``,
    ``touched_fields``, ``source_index`` and ``recruitment_expected`` are
    bookkeeping.
    """

    id: str
    country_tag: str = ""
    name: str = ""
    portraits: list[CharacterPortrait] = field(default_factory=list)
    roles: list[CharacterRole] = field(default_factory=list)
    instances: list[CharacterInstance] = field(default_factory=list)
    path: Path | None = None
    raw_block: str = ""
    touched_fields: set[str] = field(default_factory=set, repr=False)
    source_index: int = -1
    # In-memory authoring intent only. ``None`` means a character loaded from
    # source whose recruitment may legitimately happen through an event.
    recruitment_expected: bool | None = field(default=None, repr=False)


def role_key(role: CharacterRole) -> str:
    if isinstance(role, CountryLeaderRole):
        return "country_leader"
    if isinstance(role, AdvisorRole):
        return "advisor"
    if isinstance(role, ArmyCommanderRole):
        return role.kind
    return "navy_leader"


def _characters_wrappers(text: str) -> list[AssignmentSpan]:
    return [
        span
        for span in top_level_assignments(text)
        if span.key == "characters"
        and span.is_block
        and span.body_start is not None
        and span.body_end is not None
    ]


def load_characters_file(
    path: Path, *, country_tag: str = "", text: str | None = None
) -> list[Character]:
    """Load every direct character definition from one source file (or its ``text``)."""

    if text is None:
        text = read_text(path)
    wrappers = _characters_wrappers(text)
    bodies = (
        [
            text[span.body_start : span.body_end]
            for span in wrappers
            if span.body_start is not None and span.body_end is not None
        ]
        if wrappers
        else [text]
    )
    result: list[Character] = []
    source_index = 0
    for body in bodies:
        for span in top_level_assignments(body):
            if not span.is_block or span.body_start is None or span.body_end is None:
                continue
            character_body = body[span.body_start : span.body_end]
            inferred_tag = country_tag or _infer_country_tag(span.key, path)
            result.append(
                _parse_character(
                    span.key,
                    character_body,
                    path=path,
                    country_tag=inferred_tag,
                    source_index=source_index,
                )
            )
            source_index += 1
    return result


def serialize_character(character: Character, indent: int = 1) -> str:
    if character.raw_block:
        body = _patch_character_body(_dedent_body(character.raw_block), character)
    else:
        body = _patch_character_body("", character, all_fields=True)
    return _wrap_block(character.id, body, indent)


def serialize_characters_file(
    characters: list[Character],
    original: str = "",
) -> str:
    """Serialize a character file while retaining untouched source bytes."""

    if not original:
        lines = ["characters = {"]
        for character in characters:
            lines.append(serialize_character(character))
            lines.append("")
        lines.append("}")
        lines.append("")
        return "\n".join(lines)

    wrappers = _characters_wrappers(original)
    if not wrappers:
        return _patch_characters_body(characters, original)

    by_source: dict[int, Character] = {}
    for character in characters:
        if character.source_index >= 0 and character.source_index not in by_source:
            by_source[character.source_index] = character

    wrapper_entries: list[tuple[AssignmentSpan, str, list[AssignmentSpan], int]] = []
    matched_ids: set[int] = set()
    offset = 0
    for wrapper in wrappers:
        assert wrapper.body_start is not None and wrapper.body_end is not None
        body = original[wrapper.body_start : wrapper.body_end]
        spans = [
            span
            for span in top_level_assignments(body)
            if span.is_block and span.body_start is not None and span.body_end is not None
        ]
        for local_index in range(len(spans)):
            matched = by_source.get(offset + local_index)
            if matched is not None:
                matched_ids.add(id(matched))
        wrapper_entries.append((wrapper, body, spans, offset))
        offset += len(spans)

    appended = [
        character for character in characters if id(character) not in matched_ids
    ]
    result = original
    last_index = len(wrapper_entries) - 1
    for idx in range(last_index, -1, -1):
        wrapper, body, spans, base_offset = wrapper_entries[idx]
        patched = _patch_characters_body(
            appended if idx == last_index else [],
            body,
            by_source=by_source,
            spans=spans,
            base_offset=base_offset,
        )
        if patched != body:
            result = replace_assignment_body(result, wrapper, patched)
    return result


def _parse_character(
    character_id: str,
    body: str,
    *,
    path: Path,
    country_tag: str,
    source_index: int,
) -> Character:
    direct = _parse_scope(body)
    instances: list[CharacterInstance] = []
    occurrence = 0
    for span in top_level_assignments(body):
        if (
            span.key != "instance"
            or not span.is_block
            or span.body_start is None
            or span.body_end is None
        ):
            continue
        instance_body = body[span.body_start : span.body_end]
        parsed = _parse_scope(instance_body)
        instances.append(
            CharacterInstance(
                allowed=_block_value(instance_body, "allowed"),
                name=parsed["name"],
                portraits=parsed["portraits"],
                roles=parsed["roles"],
                raw_block=instance_body,
                source_occurrence=occurrence,
            )
        )
        occurrence += 1
    return Character(
        id=character_id,
        country_tag=country_tag,
        name=direct["name"],
        portraits=direct["portraits"],
        roles=direct["roles"],
        instances=instances,
        path=path,
        raw_block=body,
        source_index=source_index,
    )


def _parse_scope(body: str) -> _ParsedScope:
    roles: list[CharacterRole] = []
    occurrences: dict[str, int] = {}
    for span in top_level_assignments(body):
        if (
            span.key not in ROLE_KEYS
            or not span.is_block
            or span.body_start is None
            or span.body_end is None
        ):
            continue
        role_body = body[span.body_start : span.body_end]
        occurrence = occurrences.get(span.key, 0)
        occurrences[span.key] = occurrence + 1
        roles.append(_parse_role(span.key, role_body, occurrence))
    return {
        "name": _scalar_value(body, "name"),
        "portraits": _parse_portraits(body),
        "roles": roles,
    }


def _parse_role(key: str, body: str, occurrence: int) -> CharacterRole:
    if key == "country_leader":
        return CountryLeaderRole(
            ideology=_scalar_value(body, "ideology") or "liberalism",
            expire=_scalar_value(body, "expire") or "1965.1.1.1",
            traits=_block_tokens(body, "traits"),
            id=_int_value(body, "id", -1),
            raw_block=body,
            source_occurrence=occurrence,
        )
    if key == "advisor":
        return AdvisorRole(
            slot=_scalar_value(body, "slot") or "political_advisor",
            traits=_block_tokens(body, "traits"),
            cost=_int_value(body, "cost", 100),
            idea_token=_scalar_value(body, "idea_token"),
            ledger=_scalar_value(body, "ledger"),
            allowed=_block_value(body, "allowed"),
            visible=_block_value(body, "visible"),
            available=_block_value(body, "available"),
            ai_will_do=_block_value(body, "ai_will_do") or "factor = 1",
            raw_block=body,
            source_occurrence=occurrence,
        )
    if key in {"corps_commander", "field_marshal"}:
        return ArmyCommanderRole(
            kind=cast(ArmyCommanderKind, key),
            skill=_int_value(body, "skill", 1),
            attack_skill=_int_value(body, "attack_skill", 1),
            defense_skill=_int_value(body, "defense_skill", 1),
            planning_skill=_int_value(body, "planning_skill", 1),
            logistics_skill=_int_value(body, "logistics_skill", 1),
            traits=_block_tokens(body, "traits"),
            legacy_id=_int_value(body, "legacy_id", -1),
            visible=_block_value(body, "visible"),
            raw_block=body,
            source_occurrence=occurrence,
        )
    return NavyLeaderRole(
        skill=_int_value(body, "skill", 1),
        attack_skill=_int_value(body, "attack_skill", 1),
        defense_skill=_int_value(body, "defense_skill", 1),
        maneuvering_skill=_int_value(body, "maneuvering_skill", 1),
        coordination_skill=_int_value(body, "coordination_skill", 1),
        traits=_block_tokens(body, "traits"),
        legacy_id=_int_value(body, "legacy_id", -1),
        visible=_block_value(body, "visible"),
        raw_block=body,
        source_occurrence=occurrence,
    )


def _parse_portraits(body: str) -> list[CharacterPortrait]:
    portraits_body = _block_value(body, "portraits")
    if not portraits_body:
        return []
    result: list[CharacterPortrait] = []
    for span in top_level_assignments(portraits_body):
        if (
            span.key not in {"civilian", "army", "navy"}
            or not span.is_block
            or span.body_start is None
            or span.body_end is None
        ):
            continue
        channel_body = portraits_body[span.body_start : span.body_end]
        result.append(
            CharacterPortrait(
                channel=span.key,  # type: ignore[arg-type]
                large=_scalar_value(channel_body, "large"),
                small=_scalar_value(channel_body, "small"),
                raw_block=channel_body,
            )
        )
    return result


def _patch_character_body(
    body: str,
    character: Character,
    *,
    all_fields: bool = False,
) -> str:
    fields = {"name", "portraits", "roles", "instances"} if all_fields else character.touched_fields
    if "name" in fields:
        body = set_scalar(body, "name", _string_like(body, "name", character.name))
    if "portraits" in fields:
        body = _patch_portraits(body, character.portraits)
    if "roles" in fields:
        body = _patch_roles(body, character.roles)
    if "instances" in fields:
        body = _patch_instances(body, character.instances)
    unknown = fields - {"name", "portraits", "roles", "instances"}
    if unknown:
        raise ValueError(f"Unknown character fields: {sorted(unknown)}")
    return body


def _patch_instance_body(
    body: str,
    instance: CharacterInstance,
    *,
    all_fields: bool = False,
) -> str:
    fields = {"allowed", "name", "portraits", "roles"} if all_fields else instance.touched_fields
    if "allowed" in fields:
        body = _set_optional_block(body, "allowed", instance.allowed)
    if "name" in fields:
        body = set_scalar(body, "name", _string_like(body, "name", instance.name))
    if "portraits" in fields:
        body = _patch_portraits(body, instance.portraits)
    if "roles" in fields:
        body = _patch_roles(body, instance.roles)
    unknown = fields - {"allowed", "name", "portraits", "roles"}
    if unknown:
        raise ValueError(f"Unknown character instance fields: {sorted(unknown)}")
    return body


def _serialize_character_instance(instance: CharacterInstance) -> str:
    base = _dedent_body(instance.raw_block) if instance.raw_block else ""
    return _wrap_block("instance", _patch_instance_body(base, instance, all_fields=True), 0)


def _patch_instances(body: str, instances: list[CharacterInstance]) -> str:
    source: dict[int, CharacterInstance] = {}
    for instance in instances:
        if instance.source_occurrence >= 0 and instance.source_occurrence not in source:
            source[instance.source_occurrence] = instance
    matches: list[tuple[AssignmentSpan, CharacterInstance | None]] = []
    matched_ids: set[int] = set()
    occurrence = 0
    for span in top_level_assignments(body):
        if span.key != "instance" or not span.is_block:
            continue
        matched = source.get(occurrence)
        if matched is not None:
            matched_ids.add(id(matched))
        matches.append((span, matched))
        occurrence += 1
    for raw_span, matched_instance in reversed(matches):
        span = raw_span
        if matched_instance is None:
            body = replace_assignment(body, span, None)
            continue
        if span.body_start is None or span.body_end is None:
            body = replace_assignment(
                body,
                span,
                _serialize_character_instance(matched_instance),
            )
            continue
        current = body[span.body_start : span.body_end]
        body = replace_assignment_body(
            body,
            span,
            _patch_instance_body(current, matched_instance),
        )
    for instance in instances:
        if id(instance) in matched_ids:
            continue
        body = append_assignment(body, _serialize_character_instance(instance))
    return body


def _patch_roles(body: str, roles: list[CharacterRole]) -> str:
    source: dict[tuple[str, int], CharacterRole] = {}
    for role in roles:
        key = (role_key(role), role.source_occurrence)
        if role.source_occurrence >= 0 and key not in source:
            source[key] = role
    occurrences: dict[str, int] = {}
    matches: list[tuple[AssignmentSpan, CharacterRole | None]] = []
    matched_ids: set[int] = set()
    for span in top_level_assignments(body):
        if span.key not in ROLE_KEYS or not span.is_block:
            continue
        occurrence = occurrences.get(span.key, 0)
        occurrences[span.key] = occurrence + 1
        matched = source.get((span.key, occurrence))
        if matched is not None:
            matched_ids.add(id(matched))
        matches.append((span, matched))
    for raw_span, matched_role in reversed(matches):
        span = raw_span
        if matched_role is None:
            body = replace_assignment(body, span, None)
            continue
        if span.body_start is None or span.body_end is None:
            body = replace_assignment(
                body,
                span,
                serialize_character_role(matched_role),
            )
            continue
        current = body[span.body_start : span.body_end]
        body = replace_assignment_body(
            body,
            span,
            _patch_role_body(current, matched_role),
        )
    for role in roles:
        if id(role) in matched_ids:
            continue
        body = append_assignment(body, serialize_character_role(role))
    return body


def serialize_character_role(role: CharacterRole) -> str:
    base = _dedent_body(role.raw_block) if role.raw_block else ""
    return _wrap_block(role_key(role), _patch_role_body(base, role, all_fields=True), 0)


def _patch_role_body(
    body: str,
    role: CharacterRole,
    *,
    all_fields: bool = False,
) -> str:
    if isinstance(role, CountryLeaderRole):
        fields = {"ideology", "expire", "traits", "id"} if all_fields else role.touched_fields
        if "ideology" in fields:
            body = set_scalar(body, "ideology", _quote_or_none(role.ideology))
        if "expire" in fields:
            body = set_scalar(body, "expire", _string_like(body, "expire", role.expire))
        if "traits" in fields:
            body = _set_list_block(body, "traits", role.traits)
        if "id" in fields:
            body = set_scalar(body, "id", str(role.id))
        _raise_unknown(fields, {"ideology", "expire", "traits", "id"}, "country leader")
        return body
    if isinstance(role, AdvisorRole):
        fields = (
            {
                "slot",
                "traits",
                "cost",
                "idea_token",
                "ledger",
                "allowed",
                "visible",
                "available",
                "ai_will_do",
            }
            if all_fields
            else role.touched_fields
        )
        for key in ("slot", "idea_token", "ledger"):
            if key in fields:
                body = set_scalar(body, key, _quote_or_none(str(getattr(role, key))))
        if "traits" in fields:
            body = _set_list_block(body, "traits", role.traits)
        if "cost" in fields:
            body = set_scalar(body, "cost", str(role.cost))
        for key in ("allowed", "visible", "available", "ai_will_do"):
            if key in fields:
                body = _set_optional_block(body, key, str(getattr(role, key)))
        _raise_unknown(
            fields,
            {
                "slot",
                "traits",
                "cost",
                "idea_token",
                "ledger",
                "allowed",
                "visible",
                "available",
                "ai_will_do",
            },
            "advisor",
        )
        return body
    if isinstance(role, ArmyCommanderRole):
        fields = (
            {
                "skill",
                "attack_skill",
                "defense_skill",
                "planning_skill",
                "logistics_skill",
                "traits",
                "legacy_id",
                "visible",
            }
            if all_fields
            else role.touched_fields
        )
        for key in (
            "skill",
            "attack_skill",
            "defense_skill",
            "planning_skill",
            "logistics_skill",
            "legacy_id",
        ):
            if key in fields:
                body = set_scalar(body, key, str(getattr(role, key)))
        if "traits" in fields:
            body = _set_list_block(body, "traits", role.traits)
        if "visible" in fields:
            body = _set_optional_block(body, "visible", role.visible)
        _raise_unknown(
            fields,
            {
                "skill",
                "attack_skill",
                "defense_skill",
                "planning_skill",
                "logistics_skill",
                "traits",
                "legacy_id",
                "visible",
            },
            "army commander",
        )
        return body
    fields = (
        {
            "skill",
            "attack_skill",
            "defense_skill",
            "maneuvering_skill",
            "coordination_skill",
            "traits",
            "legacy_id",
            "visible",
        }
        if all_fields
        else role.touched_fields
    )
    for key in (
        "skill",
        "attack_skill",
        "defense_skill",
        "maneuvering_skill",
        "coordination_skill",
        "legacy_id",
    ):
        if key in fields:
            body = set_scalar(body, key, str(getattr(role, key)))
    if "traits" in fields:
        body = _set_list_block(body, "traits", role.traits)
    if "visible" in fields:
        body = _set_optional_block(body, "visible", role.visible)
    _raise_unknown(
        fields,
        {
            "skill",
            "attack_skill",
            "defense_skill",
            "maneuvering_skill",
            "coordination_skill",
            "traits",
            "legacy_id",
            "visible",
        },
        "navy leader",
    )
    return body


def _patch_portraits(body: str, portraits: list[CharacterPortrait]) -> str:
    """Patch ``portraits`` channel by channel.

    A channel may repeat (``army = { large = ... } army = { small = ... }``);
    the n-th source block of a channel is matched with the n-th model
    portrait of that channel, so nothing is merged or dropped.
    """

    if not portraits:
        return set_block(body, "portraits", None)
    for portrait in portraits:
        if portrait.channel not in PORTRAIT_CHANNELS:
            raise ValueError(
                "CharacterPortrait.channel must be 'civilian', 'army', or 'navy', "
                f"got {portrait.channel!r}"
            )
    wrapper = next(
        (
            span
            for span in top_level_assignments(body)
            if span.key == "portraits" and span.is_block and span.tag is None
        ),
        None,
    )
    existing = (
        body[wrapper.body_start : wrapper.body_end]
        if wrapper is not None and wrapper.body_start is not None and wrapper.body_end is not None
        else ""
    )
    wanted: dict[str, list[CharacterPortrait]] = {}
    for portrait in portraits:
        wanted.setdefault(portrait.channel, []).append(portrait)
    seen: dict[str, int] = {}
    pairs: list[tuple[AssignmentSpan, CharacterPortrait | None]] = []
    for span in top_level_assignments(existing):
        if (
            span.key not in {"civilian", "army", "navy"}
            or not span.is_block
            or span.body_start is None
            or span.body_end is None
        ):
            continue
        occurrence = seen.get(span.key, 0)
        seen[span.key] = occurrence + 1
        candidates = wanted.get(span.key, [])
        pairs.append((span, candidates[occurrence] if occurrence < len(candidates) else None))
    patched = existing
    for span, model in reversed(pairs):
        if model is None:
            patched = replace_assignment(patched, span, None)
            continue
        assert span.body_start is not None
        assert span.body_end is not None
        channel_body = patched[span.body_start : span.body_end]
        channel_body = set_scalar(channel_body, "large", _quote_or_none(model.large))
        channel_body = set_scalar(channel_body, "small", _quote_or_none(model.small))
        patched = replace_assignment_body(patched, span, channel_body)
    for channel, candidates in wanted.items():
        for portrait in candidates[seen.get(channel, 0) :]:
            channel_body = ""
            channel_body = set_scalar(channel_body, "large", _quote_or_none(portrait.large))
            channel_body = set_scalar(channel_body, "small", _quote_or_none(portrait.small))
            patched = append_assignment(
                patched,
                _wrap_block(require_key(portrait.channel, "a portrait channel"), channel_body, 0),
            )
    if wrapper is None:
        return set_block(body, "portraits", patched or None)
    return replace_assignment_body(body, wrapper, patched)


def _patch_characters_body(
    characters: list[Character],
    body: str,
    *,
    by_source: dict[int, Character] | None = None,
    spans: list[AssignmentSpan] | None = None,
    base_offset: int = 0,
) -> str:
    if spans is None:
        spans = [
            span
            for span in top_level_assignments(body)
            if span.is_block and span.body_start is not None and span.body_end is not None
        ]
    if by_source is None:
        by_source = {}
        for character in characters:
            if character.source_index >= 0 and character.source_index not in by_source:
                by_source[character.source_index] = character
        matched_ids: set[int] = set()
        for local_index in range(len(spans)):
            matched = by_source.get(base_offset + local_index)
            if matched is not None:
                matched_ids.add(id(matched))
        appended = [
            character for character in characters if id(character) not in matched_ids
        ]
    else:
        appended = characters
    for local_index, span in reversed(list(enumerate(spans))):
        matched_character = by_source.get(base_offset + local_index)
        if matched_character is None:
            body = replace_assignment(body, span, None)
            continue
        assert span.body_start is not None
        assert span.body_end is not None
        current = body[span.body_start : span.body_end]
        patched = _patch_character_body(current, matched_character)
        if span.key != matched_character.id:
            body = replace_assignment(
                body, span, serialize_character(matched_character, indent=0)
            )
        else:
            body = replace_assignment_body(body, span, patched)
    for character in appended:
        body = append_assignment(body, serialize_character(character, indent=0))
    return body


def _scalar_value(body: str, key: str) -> str:
    return parse(body).root.scalar(key) or ""


def _quote_or_none(value: str) -> str | None:
    """Spell plain model text as one scalar; an empty text removes the statement."""

    return quote(value) if value else None


def _string_like(body: str, key: str, value: str) -> str | None:
    """Spell a string value the way the source spells ``key``.

    A bare source value (``name = BEL_florine``, a localisation key) stays
    bare when the new value needs no quotes; otherwise the value is quoted.
    ``None`` for an empty value removes the statement.
    """

    if not value:
        return None
    for assignment in parse(body).root.assignments(key):
        if assignment.op == "=" and type(assignment.value) is Scalar:
            if not assignment.value.quoted:
                return quote(value)
            break
    return pdx_string(value)


def _int_value(body: str, key: str, default: int) -> int:
    """Read an integer field; ``150.000`` is the integer 150 the game reads."""

    value = _scalar_value(body, key)
    try:
        return int(value)
    except ValueError:
        pass
    try:
        number = Decimal(value)
    except InvalidOperation:
        return default
    return int(number) if number == number.to_integral_value() else default


def _block_value(body: str, key: str) -> str:
    block = _direct_block(parse(body).root, key)
    return block.body if block is not None else ""


def _direct_block(root: Block, key: str) -> Block | None:
    for assignment in root.assignments(key):
        if assignment.op == "=" and type(assignment.value) is Block:
            return assignment.value
    return None


def _block_tokens(body: str, key: str) -> list[str]:
    """Return the bare values of a list block such as ``traits = { a b }``.

    Comments are never values: ``traits = { # desert fox\\n armor_officer }``
    holds one trait.
    """

    block = _direct_block(parse(body).root, key)
    if block is None:
        return []
    return [item.value for item in block.items if type(item) is Scalar]


def _has_block(body: str, key: str) -> bool:
    return _direct_block(parse(body).root, key) is not None


def _set_list_block(body: str, key: str, values: list[str]) -> str:
    """Write a list block; an empty list keeps an existing (empty) block."""

    if values:
        return set_block(body, key, " ".join(quote(value) for value in values))
    return set_block(body, key, "" if _has_block(body, key) else None)


def _set_optional_block(body: str, key: str, value: str) -> str:
    """Write a script block; an empty value keeps an existing block such as ``allowed = {}``."""

    if value.strip():
        return set_block(body, key, value)
    return set_block(body, key, "" if _has_block(body, key) else None)


def _unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return text


def _wrap_block(key: str, body: str, indent: int) -> str:
    prefix = "\t" * indent
    inner = _indent(_dedent_body(body), indent + 1)
    if inner:
        return f"{prefix}{key} = {{\n{inner}\n{prefix}}}"
    return f"{prefix}{key} = {{\n{prefix}}}"


def _dedent_body(body: str) -> str:
    """Strip outer blank lines and common leading indentation from a raw block body."""

    lines = body.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""

    def common_prefix(items: list[str]) -> str:
        indents = [
            line[: len(line) - len(line.lstrip(" \t"))]
            for line in items
            if line.strip()
        ]
        if not indents:
            return ""
        prefix = indents[0]
        for indent in indents[1:]:
            limit = min(len(prefix), len(indent))
            pos = 0
            while pos < limit and prefix[pos] == indent[pos]:
                pos += 1
            prefix = prefix[:pos]
        return prefix

    common = common_prefix(lines)
    if common:
        return "\n".join(
            line[len(common) :] if line.startswith(common) else line.lstrip(" \t")
            for line in lines
        )
    if len(lines) > 1 and lines[0][:1] in {" ", "\t"}:
        rest_prefix = common_prefix(lines[1:])
        first = lines[0].lstrip(" \t")
        rest = (
            [
                line[len(rest_prefix) :] if line.startswith(rest_prefix) else line.lstrip(" \t")
                for line in lines[1:]
            ]
            if rest_prefix
            else lines[1:]
        )
        return "\n".join([first, *rest])
    return "\n".join(lines)


def _indent(text: str, level: int) -> str:
    prefix = "\t" * level
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(
        prefix + line.rstrip() if line.strip() else "" for line in lines
    )


def _infer_country_tag(character_id: str, path: Path) -> str:
    prefix = character_id.split("_", 1)[0]
    if len(prefix) == 3 and prefix.isalnum() and prefix.upper() == prefix:
        return prefix
    stem_prefix = path.stem.split("_", 1)[0]
    return (
        stem_prefix
        if len(stem_prefix) == 3
        and stem_prefix.isalnum()
        and stem_prefix.upper() == stem_prefix
        else ""
    )


def _raise_unknown(fields: set[str], known: set[str], label: str) -> None:
    unknown = fields - known
    if unknown:
        raise ValueError(f"Unknown {label} fields: {sorted(unknown)}")
