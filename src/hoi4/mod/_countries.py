"""Country lookup, tags, politics helpers and country overrides."""

from __future__ import annotations

import re
from pathlib import Path
from collections.abc import Iterable, Sequence

from ..countries import (
    patch_country_technologies,
    read_country,
    serialize_country_files,
)
from ..oob import (
    OOBReference,
    find_oob_references,
)
from ..patching import (
    move_assignment_before,
    top_level_assignments,
)
from ..paths import (
    require_country_tag,
)
from ..politics import LEADER_IDEOLOGIES_BY_PARTY, RULING_PARTIES
from ..script import (
    pdx_string,
)
from ..syntax import repair
from ..types import (
    Country,
)
from ..errors import not_found
from ._core import CoreLayer
from ._shared import MISSING, _D, _Missing


def _normalize_name_token(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


class CountriesLayer(CoreLayer):
    """Country lookup, tags, politics helpers and country overrides."""

    # ── Countries ────────────────────────────────────────────────

    def list_countries(self, *, include_vanilla: bool = False) -> list[str]:
        """Return mod tags, or all known tags when requested."""
        return sorted(set(self._countries) | (self._vanilla_tags if include_vanilla else set()))

    def is_country_tag_available(self, tag: str) -> bool:
        """Whether no one (the mod, a base mod or the game) defines ``tag`` yet."""
        tag = tag.upper()
        return tag not in self._countries and tag not in self._vanilla_tags

    def country_tag_conflicts(self, tag: str) -> list[str]:
        """Describe who already defines ``tag``, one line each; empty when it is free.

        The lines read ``"mod: ABC (Name)"`` and ``"vanilla: ABC (Name)"``;
        ``vanilla`` covers the game and the base mods.
        """
        tag = tag.upper()
        conflicts: list[str] = []
        if tag in self._countries:
            country = self._countries[tag]
            label = country.name or tag
            conflicts.append(f"mod: {tag} ({label})")
        if tag in self._vanilla_tags:
            country = read_country(
                self.mod_root,
                tag,
                self._base_content,
                _tag_mappings=self._country_tag_mappings,
                _color_sources=self._country_color_sources,
            )
            label = country.name or tag
            conflicts.append(f"vanilla: {tag} ({label})")
        return conflicts

    def suggest_tags(self, name: str, *, count: int = 5) -> list[str]:
        """Suggest ``count`` free three-letter country tags built from the letters of ``name``.

        The first ones come from ``name`` itself (its first letters, its
        consonants and similar); the rest start with its first letter. No
        suggestion is defined by the mod, a base mod or the game.
        """
        taken = set(self._countries) | self._vanilla_tags
        token = _normalize_name_token(name)
        candidates: list[str] = []

        def add(candidate: str) -> None:
            candidate = _normalize_name_token(candidate)[:3]
            if len(candidate) == 3 and candidate not in candidates and candidate not in taken:
                candidates.append(candidate)

        if len(token) >= 3:
            add(token[:3])
            consonants = "".join(ch for ch in token if ch not in "AEIOU")
            if len(consonants) >= 3:
                add(consonants[:3])
            add(token[0] + token[1] + token[-1])
            add(token[0] + token[-2:])
            for i in range(1, len(token) - 1):
                add(token[0] + token[i] + token[-1])
            for i in range(len(token) - 2):
                add(token[i : i + 3])

        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        prefix = token[:1] or "X"
        for second in alphabet:
            for third in alphabet:
                add(prefix + second + third)
                if len(candidates) >= count:
                    return candidates[:count]
        for first in alphabet:
            for second in alphabet:
                for third in alphabet:
                    add(first + second + third)
                    if len(candidates) >= count:
                        return candidates[:count]
        return candidates[:count]

    def get_country(self, tag: str, *, include_vanilla: bool = True, default: _D | _Missing = MISSING) -> Country | _D:
        """Return the country ``tag`` of the mod, a base mod or the game.

        A country of the game or a base mod is read on first use. A tag that
        no one defines is never invented.

        Args:
            default: Returned instead of raising ``NotFoundError`` when no one
                defines ``tag``.

        Raises:
            NotFoundError: No one defines ``tag`` and no default was given.
            ValueError: ``tag`` is not a valid tag.
        """
        if tag is None:
            raise TypeError("Country tag cannot be None")
        tag = require_country_tag(tag)
        if tag in self._countries:
            return self._countries[tag]
        if not include_vanilla or not self._is_known_country_tag(tag):
            if default is not MISSING:
                return default
            known = self._country_tag_candidates() if include_vanilla else set(self._countries)
            raise not_found("country", tag, known, plural="countries")
        country = self._inherited_copy("country", tag, lambda: read_country(
            self.mod_root, tag, self._base_content,
            _tag_mappings=self._country_tag_mappings,
            _color_sources=self._country_color_sources,
        ))
        assert country is not None
        return country

    def set_country_name_pool(
        self,
        tag: str,
        *,
        male_names: Sequence[str],
        surnames: Sequence[str],
        female_names: Sequence[str] = (),
        callsigns: Sequence[str] = (),
    ) -> None:
        """Define random character and ace names for one country tag.

        Raises:
            NotFoundError: A game install is configured and no one defines ``tag``.
            ValueError: ``tag`` is invalid, or a required list is empty.
        """

        tag = self._require_country_reference(tag)

        def values(
            items: Sequence[str], *, required: bool, label: str, field_name: str
        ) -> str:
            if isinstance(items, str):
                entries: Iterable[object] = (items,)
            elif isinstance(items, (bytes, bytearray)) or not isinstance(items, Iterable):
                raise TypeError(
                    f"set_country_name_pool(): {field_name} must be a sequence of strings, "
                    f"got {type(items).__name__}"
                )
            else:
                entries = items
            cleaned: list[str] = []
            for item in entries:
                if not isinstance(item, str):
                    raise TypeError(
                        f"set_country_name_pool(): {field_name} entries must be strings, "
                        f"got {type(item).__name__}"
                    )
                stripped = item.strip()
                if stripped:
                    cleaned.append(stripped)
            normalized = tuple(dict.fromkeys(cleaned))
            if required and not normalized:
                raise ValueError(
                    f"Country name pool requires at least one {label}"
                )
            return " ".join(pdx_string(item) for item in normalized)

        male = values(male_names, required=True, label="male name", field_name="male_names")
        family = values(surnames, required=True, label="surname", field_name="surnames")
        female = values(
            female_names, required=False, label="female name", field_name="female_names"
        )
        call = values(callsigns, required=False, label="callsign", field_name="callsigns")
        sections = [f"male = {{\n\tnames = {{ {male} }}\n}}"]
        if female:
            sections.append(f"female = {{\n\tnames = {{ {female} }}\n}}")
        sections.append(f"surnames = {{ {family} }}")
        if call:
            sections.append(f"callsigns = {{ {call} }}")
        # save() patches the generated names file: note it as it is now.
        self._note_target(self.mod_root / "common" / "names" / "00_generated_names.txt")
        self._country_name_pool_updates[tag] = "\n".join(sections)
        self._dirty.add("country_names")
        self._scan_cache.pop("country_name_pools", None)

    @staticmethod
    def _country_oob_references(country: Country) -> tuple[OOBReference, ...]:
        references = list(find_oob_references(country.raw_history))
        if country.oob and not any(
            reference.kind == "land" and reference.name == country.oob
            for reference in references
        ):
            references.append(OOBReference(country.oob, "land"))
        return tuple(references)

    def _materialize_country_history(self, country: Country) -> None:
        if country.raw_history:
            return
        files = serialize_country_files(self.mod_root, country)
        history_path = next(
            path for path in files if path.parent.name == "countries"
            and path.parent.parent.name == "history"
        )
        country.history_path = history_path
        country.raw_history = files[history_path]

    @staticmethod
    def _synchronize_pending_country_technologies(country: Country) -> None:
        """Place pending model technologies before every equipment variant."""

        if not ({"*", "technologies"} & country.touched_fields):
            return
        history = patch_country_technologies(
            country.raw_history,
            country.technologies,
        )
        if not country.technologies:
            country.raw_history = history
            return

        def contains_variant(fragment: str) -> bool:
            for span in top_level_assignments(fragment):
                if span.key == "create_equipment_variant":
                    return True
                if (
                    span.is_block
                    and span.body_start is not None
                    and span.body_end is not None
                    and contains_variant(fragment[span.body_start : span.body_end])
                ):
                    return True
            return False

        while True:
            spans = top_level_assignments(history)
            variant_container = next(
                (
                    span
                    for span in spans
                    if span.key != "set_technology"
                    and span.is_block
                    and span.body_start is not None
                    and span.body_end is not None
                    and contains_variant(history[span.start : span.end])
                ),
                None,
            )
            if variant_container is None:
                break
            late_technology = next(
                (
                    span
                    for span in spans
                    if span.key == "set_technology"
                    and span.start > variant_container.start
                ),
                None,
            )
            if late_technology is None:
                break
            history = move_assignment_before(
                history,
                late_technology,
                variant_container,
            )

        country.raw_history = history

    def _materialize_country_override(self, country: Country) -> None:
        """Retarget vanilla-backed country files into equivalent mod paths."""

        self._countries[country.tag] = country

        path_fields = (
            ("definition_path", "raw_definition", Path("common/countries") / f"{country.tag}.txt"),
            (
                "history_path",
                "raw_history",
                Path("history/countries")
                / f"{country.tag} - {country.name or country.tag}.txt",
            ),
            (
                "character_path",
                "raw_character",
                Path("common/characters") / f"{country.tag}_characters.txt",
            ),
        )
        for field_name, raw_field, fallback in path_fields:
            source = getattr(country, field_name)
            if source is None or source.resolve(strict=False).is_relative_to(self.mod_root):
                continue
            # The game tolerates a missing closing brace in its own files
            # (Norway's history); the mod's copy is edited and written well formed.
            setattr(country, raw_field, repair(getattr(country, raw_field)))
            relative = fallback
            if self._base_content is not None:
                relative = self._base_content.relative(source.resolve(strict=False)) or fallback
            target = self._output_path(relative)
            setattr(country, field_name, target)
            if target.exists():
                self._original_files.setdefault(target, self._read_noted_text(target))

    def available_ruling_parties(self, *, include_vanilla: bool = True) -> tuple[str, ...]:
        """Return ideology groups available to this mod, including custom groups."""

        parties = set(RULING_PARTIES) | set(self._ideologies)
        if include_vanilla:
            parties.update(self._vanilla_ideologies)
        return tuple(sorted(parties))

    def available_leader_ideologies(
        self, ruling_party: str, *, include_vanilla: bool = True
    ) -> tuple[str, ...]:
        """Return subtype IDs for a vanilla or custom ideology group."""

        ideology = self._ideologies.get(ruling_party)
        if ideology is None and include_vanilla:
            ideology = self._vanilla_ideologies.get(ruling_party)
        if ideology is not None:
            return tuple(subtype.name for subtype in ideology.types)
        return LEADER_IDEOLOGIES_BY_PARTY.get(ruling_party, ())

    def _default_leader_ideology_for_party(self, ruling_party: str) -> str:
        available = self.available_leader_ideologies(ruling_party)
        if available:
            return available[0]
        # An unknown party falls back to the first democratic subtype;
        # validate() reports the unknown party.
        return LEADER_IDEOLOGIES_BY_PARTY["democratic"][0]

    def _country_tag_candidates(self) -> set[str]:
        """Every tag the mod, a base mod or the game defines."""
        tags = set(self._countries) | set(self._vanilla_tags)
        for mapping in self._country_tag_mappings.values():
            tags.update(mapping)
        return tags

    def _require_known_country(self, tag: str) -> str:
        """Return the normalized tag, or raise ``NotFoundError`` if no one defines it."""
        tag = require_country_tag(tag)
        if not self._is_known_country_tag(tag):
            raise not_found("country", tag, self._country_tag_candidates(), plural="countries")
        return tag

    def _require_country_reference(self, tag: str) -> str:
        """Return the normalized tag of a country that a new object refers to.

        Raises ``NotFoundError`` when the SDK knows no one defines it: the
        mod, a base mod and the configured game do not. Without a configured
        game install (or one without a country tag list) the tag may be the
        game's, so it is accepted and ``validate()`` checks it.
        """
        tag = require_country_tag(tag)
        if (
            self.hoi4_install is not None
            and self._vanilla_tags
            and not self._is_known_country_tag(tag)
        ):
            raise not_found(
                "country",
                tag,
                self._country_tag_candidates(),
                plural="countries",
                hint="Create it with create_country() first.",
            )
        return tag

    def _is_known_country_tag(self, tag: str) -> bool:
        return (
            tag in self._countries
            or tag in self._vanilla_tags
            or any(
                tag in mapping
                for mapping in self._country_tag_mappings.values()
            )
        )
