"""Creating, updating and deleting countries."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Unpack

from pathlib import Path

from ..fields import CountryFields
from ..characters import (
    Character,
    CharacterPortrait,
    CountryLeaderRole,
)
from ..countries import (
    _country_localisation_suffixes,
    country_color_tags,
    country_file_paths,
    country_history_target,
    has_start_politics,
    legacy_leader_details,
    legacy_leader_is_conditional,
    remove_legacy_leader,
    serialize_country_colors_file,
)
from ..paths import (
    require_country_tag,
    require_script_id,
    safe_file_stem,
)
from ..script import pdx_value
from ..syntax import require_entry
from ..types import (
    Country,
    Leader,
)
from ..errors import AlreadyExistsError, ReadOnlyError, not_found
from ._characters import CharactersLayer
from ._shared import (
    _check_field_names,
    _check_fields,
    _nullable_fields,
    _set_fields,
    _settable_fields,
)


class _InvalidCountryValueError(TypeError, ValueError):
    """Wrong value type for a numeric country mapping (both TypeError and ValueError)."""


def _check_country_values(method: str, values: Mapping[str, Any], *, allow_none: bool) -> None:
    """Refuse a colour, a list or a mapping of the wrong shape before anything changes.

    These values are only read when the country's files are written. A wrong
    shape used to raise in the middle of the call or later in ``preview()``,
    with the country already changed.
    """
    for name, singular in (("popularities", "popularity"), ("technologies", "technology")):
        if name not in values or (values[name] is None and allow_none):
            continue
        value = values[name]
        if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
            raise TypeError(
                f"{method}(): {name} must be a dict of names to numbers, "
                f"got {type(value).__name__}"
            )
        for key, entry_value in value.items():
            if isinstance(entry_value, bool) or not isinstance(entry_value, int):
                raise _InvalidCountryValueError(
                    f"{method}(): {name} must be a dict of names to whole numbers (int), "
                    f"got {type(entry_value).__name__} for {key!r}"
                )
            require_entry(key, pdx_value(entry_value), f"the {singular} '{key}'")
    if "ideas" in values and not (values["ideas"] is None and allow_none):
        value = values["ideas"]
        if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
            raise TypeError(f"{method}(): ideas must be a list of idea ids, got {value!r}")
    for name in ("color", "color_ui"):
        if name not in values or (values[name] is None and (allow_none or name == "color_ui")):
            continue
        value = values[name]
        if (
            not isinstance(value, (tuple, list))
            or len(value) != 3
            or not all(
                isinstance(part, int) and not isinstance(part, bool) and 0 <= part <= 255
                for part in value
            )
        ):
            raise ValueError(
                f"{method}(): {name} must be three whole numbers from 0 to 255 "
                f"(red, green, blue), got {value!r}"
            )


class CountryAuthoringLayer(CharactersLayer):
    """Creating, updating and deleting countries."""

    def create_country(
        self,
        tag: str,
        name: str,
        *,
        adjective: str = "",
        color: tuple[int, int, int] | None = None,
        capital: int = 1,
        research_slots: int | None = None,
        ruling_party: str = "democratic",
        elections_allowed: bool = True,
        popularities: dict[str, int] | None = None,
        leader_name: str = "Leader",
        leader_ideology: str | None = None,
        ideas: list[str] | None = None,
        stability: str | int | float | None = None,
        war_support: str | int | float | None = None,
        technologies: dict[str, int] | None = None,
        oob: str = "",
        overwrite: bool = False,
        overwrite_vanilla: bool = False,
    ) -> Country:
        """Create a country with its tag, history, colours and leader; staged until ``save()``.

        The leader becomes a character ``<TAG>_leader_1`` with a country
        leader role and a portrait sprite ``GFX_portrait_<TAG>_leader_1``.
        The name and adjective go into the English localisation.

        Args:
            adjective: Defaults to ``name``.
            color: The map colour as ``(red, green, blue)``, each 0 to 255.
                Without it a new tag is grey ``(128, 128, 128)`` and a tag of
                the game or a base mod keeps its colour.
            capital: The id of the capital state.
            ruling_party: The ideology group in power, such as ``"democratic"``.
            popularities: Party popularity in percent, by ideology group.
            leader_ideology: The leader's sub-ideology. Defaults to the first
                one the ruling party has.
            ideas: Ideas (national spirits, laws) the country starts with.
            technologies: Technologies the country starts with, by id, with
                the value HOI4 writes (normally ``1``).
            oob: The name of the starting order of battle file.
            overwrite: Replace a country of this tag that the mod defines, or
                tag files on disk that no tag file registers.
            overwrite_vanilla: Allow a tag that the game or a base mod uses.
                The new country takes the place of their files (the same
                definition and history file names) and starts from nothing:
                their history (technology per DLC, doctrines, old leader
                blocks) is not carried over, only the colour and the
                graphical culture are. To change such a country and
                keep the rest, use ``update_country()``.

        Returns:
            The new country.

        Raises:
            TypeError: ``ideas``, ``popularities`` or ``technologies`` is not a list or a dict as described; nothing changed.
            AlreadyExistsError: The mod defines ``tag`` or the character
                ``<TAG>_leader_1`` and ``overwrite`` is false, or the game or
                a base mod defines ``tag`` and ``overwrite_vanilla`` is false.
                Nothing is staged then.
            FileExistsError: Files of ``tag`` are on disk although no tag
                file registers it, and ``overwrite`` is false.
            ValueError: ``tag`` is not a valid tag.
        """
        tag = require_country_tag(tag)
        for field_name, text_value in (
            ("name", name),
            ("adjective", adjective),
            ("ruling_party", ruling_party),
            ("leader_name", leader_name),
            ("oob", oob),
        ):
            if not isinstance(text_value, str):
                raise TypeError(
                    f"create_country(): {field_name} must be a string, "
                    f"got {type(text_value).__name__}"
                )
        if leader_ideology is not None and not isinstance(leader_ideology, str):
            raise TypeError(
                "create_country(): leader_ideology must be a string or None, "
                f"got {type(leader_ideology).__name__}"
            )
        if isinstance(capital, bool) or not isinstance(capital, int):
            raise TypeError(
                f"create_country(): capital must be an int, got {type(capital).__name__}"
            )
        if research_slots is not None and (
            isinstance(research_slots, bool) or not isinstance(research_slots, int)
        ):
            raise TypeError(
                "create_country(): research_slots must be an int or None, "
                f"got {type(research_slots).__name__}"
            )
        if not isinstance(elections_allowed, bool):
            raise TypeError(
                "create_country(): elections_allowed must be a bool, "
                f"got {type(elections_allowed).__name__}"
            )
        _check_country_values(
            "create_country",
            {"color": color, "popularities": popularities, "ideas": ideas,
             "technologies": technologies},
            allow_none=True,
        )
        existing = self._countries.get(tag)
        deleted = self._deleted_countries.get(tag)
        if existing is not None and not overwrite:
            raise AlreadyExistsError(
                f"Country tag '{tag}' already exists in the mod. "
                "Use overwrite=True only when intentionally replacing that mod country."
            )
        if existing is None and not overwrite:
            deleted_paths = (
                {
                    path.resolve(strict=False)
                    for path in country_file_paths(self.mod_root, deleted)
                }
                if deleted is not None
                else set()
            )
            orphan_candidates = [
                self.mod_root / "common" / "countries" / f"{tag}.txt",
                self.mod_root / "common" / "characters" / f"{tag}_characters.txt",
                self.mod_root / "common" / "characters" / f"{tag}.txt",
            ]
            history_dir = self.mod_root / "history" / "countries"
            if history_dir.is_dir():
                orphan_candidates.extend(sorted(history_dir.glob(f"{tag}*.txt")))
            conflicts = [
                path
                for path in orphan_candidates
                if path.exists() and path.resolve(strict=False) not in deleted_paths
            ]
            if conflicts:
                displayed = ", ".join(self._display_path(path) for path in conflicts)
                raise FileExistsError(
                    f"Country tag '{tag}' is not registered, but country files already "
                    f"exist and would be overwritten: {displayed}. Pass overwrite=True "
                    "only if replacing those orphaned files is intentional."
                )
        if tag in self._vanilla_tags and not overwrite_vanilla:
            raise AlreadyExistsError(
                f"Country tag '{tag}' is already used by vanilla HOI4. "
                "Choose an unused tag or pass overwrite_vanilla=True intentionally."
            )
        inherited_cultures: tuple[str, str] | None = None
        inherited_color_ui: tuple[int, int, int] | None = None
        if existing is None and overwrite_vanilla and tag in self._vanilla_tags:
            # The game finds the country through the files its tag file and
            # history folder name: the new country takes their places, or it
            # would sit in files the game never reads (or reads twice).
            existing = self.get_country(tag)
            if color is None:
                color = existing.color
                inherited_color_ui = existing.color_ui
            inherited_cultures = (existing.graphical_culture, existing.graphical_culture_2d)
        if color is None:
            color = (128, 128, 128)
        leader_id = f"{tag}_leader_1"
        if not overwrite and leader_id in self._characters:
            # Checked here, not only in create_character() below, so a call
            # that raises leaves nothing staged.
            raise AlreadyExistsError(
                f"Character '{leader_id}' already exists. "
                "Use overwrite=True only for deliberate replacement.",
                kind="character",
                id=leader_id,
            )
        if leader_ideology is None:
            leader_ideology = self._default_leader_ideology_for_party(ruling_party)

        def preserved_mod_path(path: Path | None) -> Path | None:
            if path is None:
                return None
            resolved = path.resolve(strict=False)
            if resolved.is_relative_to(self.mod_root):
                return resolved
            relative = (
                self._base_content.relative(resolved) if self._base_content is not None else None
            )
            return self._output_path(relative) if relative is not None else None

        source_country = existing if existing is not None else deleted
        leader = Leader(
            name=leader_name,
            character_id=leader_id,
            ideology=leader_ideology,
            portrait_slug="leader_1",
        )
        country = Country(
            tag=tag,
            name=name,
            adjective=adjective or name,
            color=color,
            capital=capital,
            research_slots=research_slots,
            ruling_party=ruling_party,
            elections_allowed=elections_allowed,
            popularities=popularities or {},
            leader=leader,
            ideas=ideas or [],
            stability=stability,
            war_support=war_support,
            technologies=dict(technologies or {}),
            oob=oob,
            recruited_characters=[leader.character_id],
            definition_path=(
                preserved_mod_path(source_country.definition_path)
                if source_country is not None
                else None
            ),
            history_path=(
                preserved_mod_path(source_country.history_path)
                if source_country is not None
                else None
            ),
            # The leader's character goes to the mod's own character file of
            # the tag: a file of the game holds its whole roster, and a file
            # of that name in the mod would replace all of it.
            character_path=(
                source_country.character_path.resolve(strict=False)
                if source_country is not None
                and source_country.character_path is not None
                and source_country.character_path.resolve(strict=False).is_relative_to(
                    self.mod_root
                )
                else self._output_path(self._default_character_file(tag))
            ),
            touched_fields={"*"},
        )
        if inherited_cultures is not None:
            # How the country's units and cities look is not politics: it
            # stays what the game gives the tag.
            country.graphical_culture, country.graphical_culture_2d = inherited_cultures
            country.color_ui = inherited_color_ui
        snapshot = self._snapshot()
        try:
            self._deleted_countries.pop(tag, None)
            self._countries[tag] = country
            self._note_country_files(country)
            self._created_country_tags.add(tag)
            self._dirty.add("countries")
            self._dirty_countries.add(tag)
            self._sync_country_loc(country)
            leader_character = Character(
                id=leader.character_id,
                country_tag=tag,
                name=leader.name,
                portraits=[
                    CharacterPortrait(
                        channel="civilian",
                        large=f"GFX_portrait_{tag}_{leader.portrait_slug}",
                    )
                ],
                roles=[CountryLeaderRole(ideology=leader.ideology)],
            )
            self.create_character(
                tag,
                leader_character,
                recruit=False,
                overwrite=overwrite or deleted is not None,
                path=country.character_path,
            )

            ideas_dir = self.mod_root / "common" / "ideas"
            if ideas_dir.exists():
                name_lower = safe_file_stem(name.lower(), fallback=tag.lower())
                candidates = [
                    name_lower,
                    tag.lower(),
                ]
                for stem in candidates:
                    p = ideas_dir / f"{stem}.txt"
                    if p.exists():
                        self._cached_idea_file[tag] = p
                        break
        except Exception:
            self._restore(snapshot)
            raise

        return country

    def _has_color_table_entry(self, tag: str) -> bool:
        """Whether a save writes this tag's colours to ``common/countries/colors.txt``.

        The same test as the save uses: a tag of the game or a base mod, or one
        the mod's own table already lists.
        """
        if tag in self._vanilla_tags:
            return True
        table = self._read_current_text(self.mod_root / "common" / "countries" / "colors.txt")
        return tag in country_color_tags(table)

    def update_country(self, tag: str, **fields: Unpack[CountryFields]) -> Country:
        """Patch modeled country fields; ``leader_<field>`` sets the leader's fields.

        A country of the game or a base mod is copied into the mod first.

        Returns:
            The updated country.

        Raises:
            NotFoundError: No one defines ``tag``.
            TypeError: A field name is unknown; nothing changed.
            ValueError: ``tag`` is not a valid tag, or ``color_ui`` is set for
                a country that is not in the colour table (a country the
                mod adds: the game uses its map colour).
        """
        kwargs: dict[str, Any] = dict(fields)
        tag = require_country_tag(tag)
        country = self._countries.get(tag)
        if country is None and tag in self._vanilla_tags:
            country = self.get_country(tag)
        if country is None:
            raise not_found("country", tag, self._country_tag_candidates(), plural="countries")
        leader_kwargs = {}
        other_kwargs = {}
        for key, value in kwargs.items():
            if key.startswith("leader_"):
                if key == "leader_character_id":
                    raise ValueError("Leader character IDs are immutable")
                leader_kwargs[key.removeprefix("leader_")] = value
            else:
                other_kwargs[key] = value
        leader_fields = {
            f"leader_{name}"
            for name in _settable_fields(
                country.leader or Leader(name="Leader"), exclude={"character_id"}
            )
        }
        _check_fields("update_country", country, other_kwargs, extra=leader_fields)
        _check_field_names(
            "update_country",
            {f"leader_{key}": value for key, value in leader_kwargs.items()},
            leader_fields,
        )
        custom_leader_id = ""
        if "leader" in other_kwargs:
            leader_arg = other_kwargs.pop("leader")
            if leader_kwargs:
                raise ValueError(
                    "update_country(): pass either leader= or leader_* fields, not both"
                )
            if leader_arg is None:
                raise ValueError(
                    "update_country(): leader cannot be cleared with None; "
                    "use delete_character() or remove_character_role() instead."
                )
            if not isinstance(leader_arg, Leader):
                raise TypeError(
                    "update_country(): leader must be a Leader object, "
                    f"got {type(leader_arg).__name__}"
                )
            for attr in ("name", "character_id", "ideology", "portrait_slug"):
                attr_val = getattr(leader_arg, attr)
                if not isinstance(attr_val, str):
                    raise TypeError(
                        f"update_country(): leader.{attr} must be a string, "
                        f"got {type(attr_val).__name__}"
                    )
            if leader_arg.character_id:
                if country.leader is not None and country.leader.character_id:
                    if leader_arg.character_id != country.leader.character_id:
                        raise ValueError("Leader character IDs are immutable")
                else:
                    custom_leader_id = require_script_id(
                        leader_arg.character_id, label="character ID"
                    )
                    if self.get_character(custom_leader_id, default=None) is not None:
                        raise AlreadyExistsError(
                            f"Character '{custom_leader_id}' already exists. "
                            "Use overwrite=True only for deliberate replacement.",
                            kind="character",
                            id=custom_leader_id,
                        )
            leader_kwargs["name"] = leader_arg.name
            if (
                country.leader is None
                or not country.leader.character_id
                or leader_arg.ideology != country.leader.ideology
            ):
                leader_kwargs["ideology"] = leader_arg.ideology
            if leader_arg.portrait_slug and (
                country.leader is None
                or leader_arg.portrait_slug != country.leader.portrait_slug
            ):
                leader_kwargs["portrait_slug"] = leader_arg.portrait_slug
        _check_country_values("update_country", other_kwargs, allow_none=False)
        leader_can_be_none = _nullable_fields(Leader) or frozenset()
        for key, value in leader_kwargs.items():
            if value is None and key not in leader_can_be_none:
                raise TypeError(
                    f"update_country(): leader_{key} cannot be None. Pass an empty value "
                    "of the field's own type to clear it."
                )
        if other_kwargs.get("color_ui") is not None and not self._has_color_table_entry(tag):
            raise ValueError(
                f"update_country(): color_ui of '{tag}' cannot be set: a save would not "
                "write it. A UI colour is written for a country of the game's colour "
                "table and for one the mod's saved common/countries/colors.txt lists. "
                "A country the mod adds takes its map colour from its own file, which "
                "has no color_ui."
            )
        frequency = other_kwargs.get("election_frequency")
        if frequency is not None and (isinstance(frequency, bool) or not isinstance(frequency, int)):
            raise TypeError(
                "update_country(): election_frequency is a number of months (an int) or "
                f"None, not {type(frequency).__name__}."
            )
        if "last_election" in other_kwargs and not isinstance(other_kwargs["last_election"], str):
            raise TypeError(
                'update_country(): last_election is a date string such as "1935.4.7", not '
                f"{type(other_kwargs['last_election']).__name__}."
            )
        if (
            {"last_election", "election_frequency"} & set(other_kwargs)
            and "ruling_party" not in other_kwargs
            and (
                not has_start_politics(country.raw_history)
                if country.raw_history
                # No history file at all (a dynamic tag of the game): a new
                # country of this session has politics in the file it gets.
                else tag not in self._created_country_tags
            )
        ):
            raise ValueError(
                f"update_country(): '{tag}' has no set_politics block at the start date "
                "to put the election in. Pass ruling_party (and elections_allowed) in "
                "the same call to create one."
            )
        snapshot = self._snapshot()
        try:
            self._materialize_country_override(country)
            if other_kwargs:
                _set_fields(country, other_kwargs)
                if "color" in other_kwargs and "color_ui" not in other_kwargs:
                    # A new map colour without its own UI colour: the UI follows it.
                    country.color_ui = None
            legacy: dict[str, Any] = {}
            recruit_leader = True
            if leader_kwargs:
                if country.leader is None:
                    if custom_leader_id:
                        leader_id = custom_leader_id
                        slug = leader_kwargs.get("portrait_slug") or leader_id.removeprefix(
                            f"{tag}_"
                        )
                    else:
                        slug = self._free_leader_slug(tag)
                        leader_id = f"{tag}_{slug}"
                    country.leader = Leader(
                        name="Leader", character_id=leader_id, portrait_slug=slug
                    )
                elif not country.leader.character_id:
                    # An old-style ``create_country_leader`` block becomes a
                    # character under an id no one uses yet. A block at the top
                    # of the history goes and the country recruits the
                    # character; a block under a condition is replaced by the
                    # recruitment in the same place.
                    self._materialize_country_history(country)
                    if custom_leader_id:
                        leader_id = custom_leader_id
                        slug = leader_kwargs.get("portrait_slug") or leader_id.removeprefix(
                            f"{tag}_"
                        )
                    else:
                        slug = self._free_leader_slug(tag)
                        leader_id = f"{tag}_{slug}"
                    old_name = country.leader.name
                    legacy = legacy_leader_details(country.raw_history, old_name)
                    recruit_leader = not legacy_leader_is_conditional(
                        country.raw_history, old_name
                    )
                    country.raw_history = remove_legacy_leader(
                        country.raw_history, old_name, recruit=leader_id
                    )
                    country.leader.character_id = leader_id
                    country.leader.portrait_slug = slug
                _set_fields(country.leader, leader_kwargs, method="update_country")
                leader_id = country.leader.character_id
                if leader_id and self.get_character(leader_id, default=None) is None:
                    # No one defines the leader's character yet (an old-style
                    # block, or a country without a leader): the character
                    # itself is created, so a save writes it whoever writes the
                    # character file, and the country recruits it.
                    if recruit_leader:
                        if leader_id not in country.recruited_characters:
                            country.recruited_characters.append(leader_id)
                        country.touched_fields.add("recruited_characters")
                    if not country.leader.portrait_slug:
                        country.leader.portrait_slug = leader_id.removeprefix(f"{tag}_")
                    created_leader = self.create_character(
                        tag,
                        Character(
                            id=country.leader.character_id,
                            country_tag=tag,
                            name=country.leader.name,
                            # An old-style block keeps its picture, traits and
                            # expiry; a portrait slug passed in this call wins.
                            portraits=[
                                CharacterPortrait(
                                    channel="civilian",
                                    large=(
                                        legacy["picture"]
                                        if "picture" in legacy
                                        and "portrait_slug" not in leader_kwargs
                                        else f"GFX_portrait_{tag}_{country.leader.portrait_slug}"
                                    ),
                                )
                            ],
                            roles=[
                                CountryLeaderRole(
                                    ideology=country.leader.ideology,
                                    traits=list(legacy.get("traits", [])),
                                    **(
                                        {"expire": legacy["expire"]}
                                        if "expire" in legacy
                                        else {}
                                    ),
                                )
                            ],
                        ),
                        recruit=False,
                    )
                    if country.character_path is None:
                        country.character_path = created_leader.path
            country.touched_fields.update(other_kwargs)
            country.touched_fields.update(f"leader_{key}" for key in leader_kwargs)
            if "technologies" in other_kwargs:
                self._materialize_country_history(country)
                self._synchronize_pending_country_technologies(country)
            if {"name", "adjective", "popularities", "ruling_party"} & set(other_kwargs):
                self._sync_country_loc(
                    country,
                    names="name" in other_kwargs,
                    adjective=bool({"name", "adjective"} & set(other_kwargs)),
                    leader=False,
                )
            if leader_kwargs and country.leader is not None and country.leader.character_id:
                leader_id = country.leader.character_id
                loc_target = (
                    self.mod_root
                    / "localisation"
                    / "english"
                    / f"{country.tag}_country_l_english.yml"
                )
                current_name = self.get_loc(leader_id, default=None)
                if "name" in leader_kwargs and current_name != country.leader.name:
                    self.set_loc(
                        leader_id,
                        country.leader.name,
                        path=None if leader_id in self._loc_sources else loc_target,
                    )
                elif current_name is None:
                    self.set_loc(leader_id, country.leader.name, path=loc_target)
                desc_key = f"{leader_id}_desc"
                if self.get_loc(desc_key, default=None) is None:
                    self.set_loc(
                        desc_key, f"{country.leader.name} (leader)", path=loc_target
                    )
            if leader_kwargs and country.leader is not None:
                self._sync_leader_character_model(
                    country,
                    name="name" in leader_kwargs,
                    ideology="ideology" in leader_kwargs,
                    portrait="portrait_slug" in leader_kwargs,
                )
            self._note_country_files(country)
            self._dirty.add("countries")
            self._dirty_countries.add(tag)
        except Exception:
            self._restore(snapshot)
            raise
        return country

    def _note_country_files(self, country: Country) -> None:
        """Note the files a save will write for ``country``, as they are now.

        They may be on disk although nothing has read them: files of a tag
        that no tag file registers, or the history file that a new name
        moves to (``TAG - Name.txt``). The save replaces them.
        """

        targets = country_file_paths(self.mod_root, country)
        # Both names the history file can get. Which one the save takes
        # depends on whether the file overrides an inherited one, and that
        # is asked again when the save renders: it can have changed by then.
        targets.extend(
            country_history_target(self.mod_root, country, keep_history_path=keep)
            for keep in (False, True)
        )
        for target in targets:
            self._note_target(target)

    def _free_leader_slug(self, tag: str) -> str:
        """``leader_1``, or the first ``leader_<n>`` no character of ``tag`` uses."""

        number = 1
        while self.get_character(f"{tag}_leader_{number}", default=None) is not None:
            number += 1
        return f"leader_{number}"

    def _sync_leader_character_model(
        self,
        country: Country,
        *,
        name: bool = True,
        ideology: bool = True,
        portrait: bool = True,
    ) -> None:
        leader = country.leader
        if leader is None or not leader.character_id:
            return
        character = self.get_character(leader.character_id, default=None)
        if character is None:
            return
        portrait_slug = (
            leader.portrait_slug
            or leader.character_id.removeprefix(country.tag + "_")
        )
        large = f"GFX_portrait_{country.tag}_{portrait_slug}"
        civilian = next(
            (
                item
                for item in character.portraits
                if item.channel == "civilian" and item.large
            ),
            None,
        ) or next(
            (item for item in character.portraits if item.channel == "civilian"),
            None,
        )
        roles = [
            role
            for role in character.roles
            if isinstance(role, CountryLeaderRole)
        ]
        target_role: CountryLeaderRole | None = roles[0] if len(roles) == 1 else None
        target_instance = None
        if target_role is None and not roles:
            instance_roles = [
                (instance, role)
                for instance in character.instances
                for role in instance.roles
                if isinstance(role, CountryLeaderRole)
            ]
            if len(instance_roles) == 1:
                target_instance, target_role = instance_roles[0]

        needs_name = name and character.name != leader.name
        needs_portrait = (
            portrait and (civilian is None or civilian.large != large)
        ) or (not character.portraits and leader.character_id in self._characters)
        needs_ideology = (
            ideology
            and target_role is not None
            and target_role.ideology != leader.ideology
        )
        if not (needs_name or needs_portrait or needs_ideology):
            return

        self._materialize_character_override(character)
        if character.path is not None:
            self._note_target(character.path)
        if needs_name:
            character.name = leader.name
            character.touched_fields.add("name")
        # The portraits follow a new portrait slug; a change of the name or
        # the ideology leaves the leader's pictures as they are. Updating the
        # civilian large portrait preserves any civilian small and military
        # portrait channels on the same character.
        if needs_portrait:
            if civilian is not None:
                civilian.large = large
            else:
                character.portraits.append(
                    CharacterPortrait(channel="civilian", large=large)
                )
            character.touched_fields.add("portraits")
        if needs_ideology and target_role is not None:
            target_role.ideology = leader.ideology
            target_role.touched_fields.add("ideology")
            if target_instance is not None:
                target_instance.touched_fields.add("roles")
                character.touched_fields.add("instances")
            else:
                character.touched_fields.add("roles")
        self._mark_character_dirty(character)

    def delete_country(self, tag: str) -> None:
        """Stage the deletion of a country the mod defines, with its generated localisation.

        Raises:
            NotFoundError: No one defines ``tag``.
            ReadOnlyError: The game or a base mod defines ``tag``; removing it
                needs a total-conversion tag replacement instead.
        """
        tag = require_country_tag(tag)
        read_only = ReadOnlyError(
            f"Cannot delete game country '{tag}' without an explicit total-conversion "
            "tag replacement strategy"
        )
        if tag not in self._countries:
            if self._is_known_country_tag(tag):
                raise read_only
            raise not_found("country", tag, self.list_countries(), plural="countries")
        country = self._countries[tag]
        if any(
            path is not None and not path.resolve(strict=False).is_relative_to(self.mod_root)
            for path in (country.definition_path, country.history_path, country.character_path)
        ):
            raise read_only
        del self._countries[tag]
        self._deleted_countries[tag] = country
        self._created_country_tags.discard(tag)
        # Characters of the country's own file (and mod characters created for
        # the tag in this session or in its own files) go with it, and so do
        # their localisation keys.
        removed_characters: list[str] = []
        touched_character_files: set[Path] = set()
        mod_root_resolved = self.mod_root.resolve(strict=False)
        country_char_resolved = (
            country.character_path.resolve(strict=False)
            if country.character_path is not None
            else None
        )
        for character_id, character in list(self._characters.items()):
            char_path_resolved = (
                character.path.resolve(strict=False)
                if character.path is not None
                else None
            )
            same_roster = (
                country_char_resolved is not None
                and char_path_resolved == country_char_resolved
            )
            owned_by_country = character.country_tag == tag and (
                char_path_resolved is None
                or char_path_resolved.is_relative_to(mod_root_resolved)
            )
            if same_roster or owned_by_country:
                del self._characters[character_id]
                self._dirty_characters.discard(character_id)
                removed_characters.append(character_id)
                if character.path is not None:
                    touched_character_files.add(character.path)
        if country.character_path is not None:
            self._dirty_character_files.discard(country.character_path)
            touched_character_files.add(country.character_path)
        for path in touched_character_files:
            resolved_path = path.resolve(strict=False)
            still_used = any(
                character.path is not None
                and character.path.resolve(strict=False) == resolved_path
                for character in self._characters.values()
            )
            if not still_used:
                self._dirty_character_files.discard(path)
                if path.exists() and resolved_path != country_char_resolved:
                    self._dirty_character_files.add(path)
                    self._dirty.add("characters")
            else:
                self._dirty_character_files.add(path)
                self._dirty.add("characters")
        if not self._dirty_characters and not self._dirty_character_files:
            self._dirty.discard("characters")
        if removed_characters or country.character_path is not None:
            self._reload_on_discard.add("characters")
        loc_keys: list[str] = []
        for suffix in _country_localisation_suffixes(country):
            key = f"{tag}{suffix}"
            loc_keys.extend((key, f"{key}_DEF"))
        loc_keys.append(f"{tag}_ADJ")
        if country.leader and country.leader.character_id:
            loc_keys.extend((country.leader.character_id, f"{country.leader.character_id}_desc"))
        for character_id in removed_characters:
            loc_keys.extend((character_id, f"{character_id}_desc"))
        for key in set(loc_keys):
            self._delete_loc_all_languages(key)
        self._dirty.add("countries")
        self._dirty_countries.add(tag)

    def rebuild_country_color_table(self) -> Path:
        """Stage a new ``common/countries/colors.txt`` with the colour of every loaded country.

        For a total conversion that replaces all country tags: the game can
        keep an inherited colour table even when the tag files are replaced.
        The table is built from ``list_countries()``, so call it after the
        country edits. Written on ``save()``.

        Returns:
            The path of the staged table.

        Raises:
            ValueError: The descriptor does not replace ``common/country_tags``,
                or no country is loaded.
        """
        from ..layers import replace_paths
        if Path("common/country_tags") not in replace_paths(self.mod_root):
            raise ValueError("Full color-table rebuilding requires explicit country-tag replacement")
        countries = {tag: self.get_country(tag) for tag in self.list_countries()}
        if not countries:
            raise ValueError("Cannot replace country colors with an empty registry")
        # The table this rebuild replaces, as it is now.
        target = self._output_path("common/countries/colors.txt")
        self._script_file_updates[target] = serialize_country_colors_file(
            "", {tag: country.color for tag, country in countries.items()})
        self._dirty.add("script_files")
        return target
