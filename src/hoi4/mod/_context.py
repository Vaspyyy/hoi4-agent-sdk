"""Country context reports, icon suggestions and territory checks."""

from __future__ import annotations

import copy
import dataclasses
import os
from heapq import nlargest
from pathlib import Path
from typing import Any
from collections.abc import Sequence

from .._disk_cache import NAMES_ON_DISK
from ..idea_icons import (
    IDEA_SPRITE_PREFIX,
    normalize_idea_icon,
)
from ..localisation import DEFAULT_LOCALISATION_LANGUAGE
from ..map_topology import (
    ProvinceOwnership,
    TerritoryComponent,
    find_country_territory_components,
    find_enclosed_foreign_components,
    province_ownership,
)
from ..paths import (
    require_country_tag,
)
from ..states import (
    build_state_index,
)
from ..syntax import parse
from ..types import (
    FocusTree,
    Idea,
    State,
)
from ..errors import not_found
from ._catalogs import CatalogsLayer, _idea_ids
from ._shared import MISSING, _D, _Missing
from ._states import StatesLayer


def _state_tags(text: str) -> frozenset[str]:
    """Owner and core tags of one state file, as ``read_state()`` reads them."""

    state_block = next(
        (
            item.block
            for item in parse(text).root.assignments("state")
            if item.op == "=" and item.block is not None
        ),
        None,
    )
    if state_block is None:
        return frozenset()
    history = state_block.block("history")
    if history is None:
        return frozenset()
    tags: set[str] = set()
    owner = history.scalar("owner")
    if owner:
        tags.add(owner.upper())
    for item in history.assignments("add_core_of"):
        if item.scalar:
            tags.add(item.scalar.upper())
    return frozenset(tags)


def _focus_tree_tags(text: str) -> frozenset[str]:
    """Country tags selected by ``focus_tree`` blocks of a focus file."""

    tags: set[str] = set()
    for item in parse(text).root.assignments("focus_tree"):
        if item.op != "=" or item.block is None:
            continue
        selector = item.block.block("country")
        if selector is None:
            continue
        found = [
            (entry.start, entry.scalar)
            for entry, _ in selector.walk()
            if entry.name in ("tag", "original_tag")
            and entry.scalar is not None
            and len(entry.scalar) == 3
            and entry.scalar.isalnum()
            and entry.scalar.isupper()
        ]
        if found:
            tags.add(min(found)[1])
    return frozenset(tags)

COMMON_FOCUS_ICONS: tuple[str, ...] = (
    "GFX_goal_generic_construct_civ_factory",
    "GFX_goal_generic_construct_infrastructure",
    "GFX_goal_generic_construct_mil_factory",
    "GFX_goal_generic_consumer_goods",
    "GFX_goal_generic_dangerous_deal",
    "GFX_goal_generic_demand_territory",
    "GFX_goal_generic_forceful_treaty",
    "GFX_goal_generic_intelligence_exchange",
    "GFX_goal_generic_major_war",
    "GFX_goal_generic_political_pressure",
    "GFX_goal_generic_production",
    "GFX_goal_generic_secret_weapon",
    "GFX_goal_generic_small_arms",
    "GFX_goal_generic_territory_or_war",
)


class ContextLayer(StatesLayer, CatalogsLayer):
    """Country context reports, icon suggestions and territory checks."""

    def get_country_context(
        self,
        tag: str,
        *,
        copy_states: bool = False,
        default: _D | _Missing = MISSING,
    ) -> dict[str, Any] | _D:
        """Report what the mod and the game hold for one country.

        Basics, owned and core states, matching ideas, advisors, designers,
        localisation and focus trees. ``copy_states=True`` also queues
        overrides of the country's states.

        Args:
            default: Returned instead of raising ``NotFoundError`` when no one
                defines ``tag``.

        Returns:
            A plain dict with ``tag``, ``name``, ``adjective``, ``capital``,
            ``ruling_party``, ``popularities``, ``leader``, ``states``,
            ``ideas`` (advisors and designers among them), ``localization``
            and ``focus_trees``; states, ideas and the leader as plain
            dicts. A new copy each time.

        Raises:
            NotFoundError: No one defines ``tag`` and no default was given.
            ValueError: ``tag`` is not a valid tag.
        """
        tag = require_country_tag(tag)
        if not self._is_known_country_tag(tag):
            if default is not MISSING:
                return default
            raise not_found("country", tag, self._country_tag_candidates(), plural="countries")
        states_dir = self.mod_root / "history" / "states"
        stamp = states_dir.stat().st_mtime_ns if states_dir.is_dir() else None
        if stamp != self._writable_state_directory_stamp:
            paths = {
                entry["id"]: Path(entry["path"])
                for entry in build_state_index(states_dir)
            }
            self._state_source_paths = {
                sid: path
                for sid, path in self._state_source_paths.items()
                if not path.is_relative_to(states_dir)
            }
            self._state_source_paths.update(paths)
            self._writable_state_directory_stamp = stamp
            self._reload_on_discard.add("states")
            self._country_context_cache.clear()
        if (
            not copy_states
            and not self._dirty
            and not self._reload_on_discard
            and tag in self._country_context_cache
        ):
            return copy.deepcopy(self._country_context_cache[tag])
        country = self.get_country(tag)
        context: dict[str, Any] = {
            "tag": tag,
            "name": country.name,
            "adjective": country.adjective,
            "capital": country.capital,
            "ruling_party": country.ruling_party,
            "popularities": dict(country.popularities),
            "leader": dataclasses.asdict(country.leader) if country.leader else None,
            "states": [],
            "ideas": [],
            "localization": {},
            "focus_trees": [],
        }

        for state_id in sorted(self._known_state_ids()):
            state = self._states.get(state_id)
            if state is None:
                source = self._state_source_paths.get(state_id)
                if source is not None and not source.exists():
                    source = None
                if source is None and self._base_content is not None:
                    source = self._inherited_state_paths().get(state_id)
                if source is None:
                    continue
                try:
                    tags = self._cached_result(
                        "state_tags", source, _state_tags, NAMES_ON_DISK
                    )
                except (OSError, ValueError):
                    continue
                if tag not in tags:
                    continue
                try:
                    state = self.get_state(state_id)
                except (KeyError, OSError, ValueError):
                    continue
            if (state.owner or "").upper() != tag and not any(
                core.upper() == tag for core in state.cores
            ):
                continue
            if copy_states and self._materialize_state_override(state):
                self._dirty.add("states")
                self._dirty_states.add(state.id)
            context["states"].append(dataclasses.asdict(state))

        idea_stems = {tag.lower(), f"{tag.lower()}_ideas"}
        if country.name:
            name_lower = country.name.lower()
            idea_stems.add(name_lower)
            idea_stems.add(name_lower.replace(" ", "_"))
        if country.definition_path is not None:
            definition_lower = country.definition_path.stem.lower()
            idea_stems.add(definition_lower)
            idea_stems.add(definition_lower.replace(" ", "_"))
        tag_prefix = f"{tag}_"
        default_idea_file = self._cached_idea_file.get(tag)
        default_idea_resolved = (
            default_idea_file.resolve(strict=False)
            if default_idea_file is not None
            else None
        )
        ideas_by_id: dict[str, dict[str, Any]] = {}
        if self._base_content is not None:
            inherited_idea_files: list[tuple[Path, Path]] = []
            for ideas_dir in ("common/ideas", "common/national_ideas"):
                for relative, source in self._base_content.glob(ideas_dir, "*.txt").items():
                    if not self._mod_hides_inherited(relative):
                        inherited_idea_files.append((relative, source))
            inherited_idea_files.sort(key=lambda item: -self._inherited_layer(item[1]))
            for relative, source in inherited_idea_files:
                self._inherited_relatives.setdefault(source, relative)
                if not self._inherited_file_visible(source):
                    continue
                matches_file = source.stem.lower() in idea_stems
                if not matches_file:
                    try:
                        ids = self._cached_result(
                            "idea_ids", source, _idea_ids, NAMES_ON_DISK
                        )
                    except (OSError, ValueError):
                        continue
                    if not any(idea_id.startswith(tag_prefix) for idea_id in ids):
                        continue
                models: list[Idea] = self._inherited_file_models("idea", source)
                for idea in models:
                    if not matches_file and not idea.id.startswith(tag_prefix):
                        continue
                    own_idea = self._ideas.get(idea.id)
                    if own_idea is not None:
                        ideas_by_id[idea.id] = dataclasses.asdict(own_idea)
                    else:
                        ideas_by_id.setdefault(idea.id, dataclasses.asdict(idea))
        for idea in self._ideas.values():
            matches_mod_file = idea.path is not None and (
                idea.path.stem.lower() in idea_stems
                or (
                    default_idea_resolved is not None
                    and idea.path.resolve(strict=False) == default_idea_resolved
                )
            )
            if idea.id.startswith(tag_prefix) or matches_mod_file:
                ideas_by_id[idea.id] = dataclasses.asdict(idea)
        context["ideas"] = list(ideas_by_id.values())

        focus_trees_by_id: dict[str, dict[str, Any]] = {}
        if self._base_content is not None:
            inherited_focus_files: list[tuple[Path, Path]] = []
            for relative, source in self._base_content.glob(
                "common/national_focus", "*.txt"
            ).items():
                if not self._mod_hides_inherited(relative):
                    inherited_focus_files.append((relative, source))
            inherited_focus_files.sort(key=lambda item: -self._inherited_layer(item[1]))
            for relative, source in inherited_focus_files:
                self._inherited_relatives.setdefault(source, relative)
                if not self._inherited_file_visible(source):
                    continue
                try:
                    tree_tags = self._cached_result(
                        "focus_tree_tags", source, _focus_tree_tags, NAMES_ON_DISK
                    )
                except (OSError, ValueError):
                    continue
                if tag not in tree_tags:
                    continue
                trees: list[FocusTree] = self._inherited_file_models("focus_tree", source)
                for tree in trees:
                    if (
                        tree.kind == "file"
                        or tree.country_tag != tag
                        or tree.id in self._focus_trees
                    ):
                        continue
                    focus_trees_by_id.setdefault(
                        tree.id,
                        {
                            "id": tree.id,
                            "path": str(source),
                            "focus_ids": [focus.id for focus in tree.focuses],
                        },
                    )
        for tree in self._focus_trees.values():
            if tree.kind != "file" and tree.country_tag == tag:
                focus_trees_by_id[tree.id] = {
                    "id": tree.id,
                    "path": str(tree.path) if tree.path else "",
                    "focus_ids": [focus.id for focus in tree.focuses],
                }
        context["focus_trees"] = list(focus_trees_by_id.values())

        for table in (
            self._english_game_loc(),
            self._loc_entries,
        ):
            for key, value in table.items():
                if key == tag or key.startswith(tag_prefix):
                    context["localization"][key] = value

        if not copy_states and not self._dirty and not self._reload_on_discard:
            self._country_context_cache[tag] = copy.deepcopy(context)
        return context

    def _english_game_loc(self) -> dict[str, str]:
        """The game's English localisation entries, sharing ``_game_loc_entries``."""
        if self._content_layers is not None or self.hoi4_install is None:
            return {}
        cached = self._game_loc_entries.get(DEFAULT_LOCALISATION_LANGUAGE)
        if cached is not None:
            return cached
        files = [
            (relative, path)
            for relative, path in self.content_files(
                Path("localisation") / DEFAULT_LOCALISATION_LANGUAGE
            ).items()
            if path.suffix.lower() == ".yml" and not self._in_mod_root(path)
        ]
        files.sort(
            key=lambda item: "replace" in (part.lower() for part in Path(item[0]).parts[2:-1])
        )
        cached = {}
        for _, path in files:
            try:
                cached.update(self._localisation_file_entries(path))
            except (OSError, ValueError):
                continue
        self._game_loc_entries[DEFAULT_LOCALISATION_LANGUAGE] = cached
        return cached

    def copy_country_states_to_mod(self, tag: str) -> list[State]:
        """Queue overrides of the game's state files of every state ``tag`` owns or cores.

        Nothing is written until ``save()``.

        Returns:
            The states, now backed by files in the mod.

        Raises:
            NotFoundError: No one defines ``tag``.
        """
        context = self.get_country_context(tag, copy_states=True)
        return [self.get_state(state["id"]) for state in context["states"]]

    def suggest_focus_icons(self, query: str, *, count: int = 5) -> list[str]:
        """Return up to ``count`` known sprite names that match ``query`` best, for a focus icon.

        Every ``GFX_`` sprite of the ``interface/*.gfx`` files of the mod
        (staged ones too), the base mods and the game is a candidate; with
        none, a built-in list of common focus icons. Words of ``query`` may
        be separated by spaces or underscores.
        """
        icons = sorted(self._known_focus_icons())
        if not icons:
            icons = sorted(COMMON_FOCUS_ICONS)
        return self._rank_icons(query, icons, count)

    def suggest_idea_icons(self, query: str, *, count: int = 5) -> list[str]:
        """Return up to ``count`` known idea icon names that match ``query`` best.

        The names are the ``GFX_idea_`` sprites of the mod, the base mods and
        the game, without that prefix, as ``create_idea(icon=)`` takes them.
        """
        icons = sorted(
            icon.removeprefix(IDEA_SPRITE_PREFIX)
            for icon in self._known_focus_icons()
            if icon.startswith(IDEA_SPRITE_PREFIX)
        )
        return self._rank_icons(normalize_idea_icon(query), icons, count)

    @staticmethod
    def _rank_icons(query: str, icons: Sequence[str], count: int) -> list[str]:
        needle = query.lower().replace(" ", "_")

        needle_parts = {part for part in needle.split("_") if part}

        def score(icon: str) -> tuple[float, str]:
            low = icon.lower()
            low_parts = set(low.split("_"))
            substring = 2.0 if needle and needle in low else 0.0
            token_overlap = len(needle_parts & low_parts) / max(1, len(needle_parts))
            prefix = (
                # A plain string prefix, character by character, is what is meant here.
                len(os.path.commonprefix((needle, low))) / max(1, len(needle)) if needle else 0.0  # noqa: RUF071
            )
            return (substring + token_overlap + prefix, icon)

        return [icon for _, icon in nlargest(count, (score(icon) for icon in icons))]

    # ── Complete country packages and geography ─────────────────

    def find_disconnected_states(
        self,
        tag: str,
        *,
        minimum_land_provinces: int = 2,
        allowed_state_ids: Sequence[int] = (),
    ) -> tuple[TerritoryComponent, ...]:
        """Find land of ``tag`` that has no land connection to its capital.

        Mod map files override the game's. Provinces count as connected by a
        shared border or an adjacency row.

        Args:
            minimum_land_provinces: Report only pieces with at least this
                many land provinces.
            allowed_state_ids: States that may be cut off on purpose; they
                are not reported.

        Returns:
            One component per cut-off piece of land.

        Raises:
            NotFoundError: No one defines ``tag``.
            ValueError: ``minimum_land_provinces`` is below 1, or ``tag`` is
                not a valid tag.
            RuntimeError: NumPy or Pillow (the optional ``map`` extra) is
                missing.
            FileNotFoundError: A map file the check needs is missing.
        """

        tag = self._require_known_country(tag)
        country = self.get_country(tag)
        states, ownership = self._territory_map()
        return find_country_territory_components(
            self.mod_root,
            self._base_content,
            states,
            country_tag=tag,
            capital_state_id=country.capital,
            minimum_land_provinces=minimum_land_provinces,
            allowed_state_ids=allowed_state_ids,
            ownership=ownership,
        )

    def find_enclosed_foreign_states(
        self,
        tag: str,
        *,
        minimum_land_provinces: int = 1,
        allowed_state_ids: Sequence[int] = (),
    ) -> tuple[TerritoryComponent, ...]:
        """Find foreign land that ``tag`` surrounds on every side.

        A piece that touches the sea or land without an owner does not
        count as enclosed.

        Args:
            minimum_land_provinces: Report only pieces with at least this
                many land provinces.
            allowed_state_ids: Enclaves that are wanted; they are not reported.

        Returns:
            One component per enclosed piece of foreign land.

        Raises:
            NotFoundError: No one defines ``tag``.
            ValueError: ``minimum_land_provinces`` is below 1, or ``tag`` is
                not a valid tag.
            RuntimeError: NumPy or Pillow (the optional ``map`` extra) is
                missing.
            FileNotFoundError: A map file the check needs is missing.
        """

        tag = self._require_known_country(tag)
        states, ownership = self._territory_map()
        return find_enclosed_foreign_components(
            self.mod_root,
            self._base_content,
            states,
            country_tag=tag,
            minimum_land_provinces=minimum_land_provinces,
            allowed_state_ids=allowed_state_ids,
            ownership=ownership,
        )

    def _territory_map(self) -> tuple[list[State], ProvinceOwnership]:
        """The effective states and the owner of every province of the map.

        Built once per validate() run, where the country package check asks
        for every country; outside a run, on every call. Raises like
        ``find_disconnected_states()`` when the map cannot be read.
        """

        def build() -> tuple[list[State], ProvinceOwnership]:
            states = self._effective_states()
            return states, province_ownership(self.mod_root, self._base_content, states)

        return self._run_cached("territory_map", build)
