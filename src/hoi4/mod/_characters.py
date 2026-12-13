"""Character, role and instance authoring."""

from __future__ import annotations

from typing import Any, Unpack

import copy
from collections.abc import Sequence
import dataclasses
from pathlib import Path
import typing

from ..fields import CharacterFields, CharacterInstanceFields, CharacterRoleFields
from ..characters import (
    PORTRAIT_CHANNELS,
    _infer_country_tag,
    AdvisorRole,
    Character,
    CharacterInstance,
    CharacterPortrait,
    CharacterRole,
    CountryLeaderRole,
    load_characters_file,
    role_key,
)
from ..paths import (
    require_country_tag,
    require_script_id,
)
from ..syntax import Block, parse
from ..textio import read_text
from ..errors import AlreadyExistsError, NotFoundError, not_found
from ._countries import CountriesLayer
from ._shared import MISSING, _D, _Missing, _check_field_names, _check_model, _check_model_lists
from ._localisation import LocalisationLayer


def _validate_portrait_channels(portraits: Sequence[CharacterPortrait]) -> None:
    for portrait in portraits:
        if portrait.channel not in PORTRAIT_CHANNELS:
            raise ValueError(
                "CharacterPortrait.channel must be 'civilian', 'army', or 'navy', "
                f"got {portrait.channel!r}"
            )


def _history_recruits_character(history: str, character_id: str) -> bool:
    if not history:
        return False
    for item, _ in parse(history).root.walk():
        if item.op != "=":
            continue
        if item.name == "recruit_character" and item.scalar == character_id:
            return True
        if (
            item.name == "set_country_leader"
            and type(item.value) is Block
            and item.value.scalar("character") == character_id
        ):
            return True
    return False


def _require_character_lookup_id(value: str) -> str:
    """Validate an id to look up: any script word, including non-ASCII letters."""

    text = str(value)
    if not text or any(
        character.isspace() or not character.isprintable() or character in '{}=<>#"/\\'
        for character in text
    ):
        return require_script_id(text, label="character ID")
    return text


def _missing_role(
    character: Character, role_type: str, occurrence: int | None, count: int
) -> NotFoundError:
    which = "" if occurrence is None else f" occurrence {occurrence}"
    return NotFoundError(
        f"Character '{character.id}' has no '{role_type}' role{which} "
        f"({count} '{role_type}' roles).",
        kind="character role",
        id=role_type,
    )


class CharactersLayer(CountriesLayer, LocalisationLayer):
    """Character, role and instance authoring."""

    # ── Characters ──────────────────────────────────────────────

    def list_characters(
        self,
        tag: str | None = None,
        *,
        include_vanilla: bool = False,
    ) -> list[str]:
        """Return the sorted ids of the known characters, optionally of one country.

        Args:
            tag: Only characters of this country.
            include_vanilla: Also load and list the characters of the game
                and the base mods.

        Raises:
            ValueError: ``tag`` is not a valid country tag.
        """
        normalized = require_country_tag(tag) if tag is not None else None
        own: set[str] = set()
        for character_id, character in self._characters.items():
            if normalized is None:
                own.add(character_id)
                continue
            if character.country_tag == normalized:
                own.add(character_id)
            elif not character.country_tag:
                tags = self._recruiting_country_tags(character_id)
                if tags:
                    character.country_tag = tags[0]
                if normalized in tags:
                    own.add(character_id)
        if include_vanilla:
            if normalized is None:
                own |= self._inherited_ids("character")
            else:
                # A character's tag comes from its id, else from its file's
                # name: no file has to be read to filter by it.
                visible: dict[Path, bool] = {}
                for character_id, sources in self._inherited_index_of("character").items():
                    if character_id in self._characters:
                        continue  # the mod's definition is the one that counts
                    for source in sources:
                        if source not in visible:
                            visible[source] = self._inherited_file_visible(source)
                        if visible[source]:
                            if _infer_country_tag(character_id, source) == normalized:
                                own.add(character_id)
                            break
        return sorted(own)

    def get_character(
        self,
        character_id: str,
        *,
        include_vanilla: bool = True,
        default: _D | _Missing = MISSING,
    ) -> Character | _D:
        """Return the character ``character_id``.

        ``include_vanilla`` also looks at the game's and base mods'
        characters; such a result is a read-only copy.

        Args:
            default: Returned instead of raising ``NotFoundError`` when no
                character has this id.

        Raises:
            NotFoundError: No character has this id and no default was given.
            ValueError: ``character_id`` is not a valid id.
        """
        # Look up before validating: the game accepts ids the SDK would not
        # generate, such as ``COL_alfonso_lópez_pumarejo`` in vanilla.
        if character_id is None:
            raise TypeError("Character ID cannot be None")
        character: Character | None = self._characters.get(str(character_id))
        if character is not None:
            if not character.country_tag:
                self._resolve_character_country_tag(character)
            return character
        character_id = _require_character_lookup_id(character_id)
        if include_vanilla and self._base_content is not None:
            character = self._inherited_definition("character", character_id)
        if character is None:
            if default is not MISSING:
                return default
            raise not_found("character", character_id, self._characters)
        if not character.country_tag:
            self._resolve_character_country_tag(character)
        return character

    def _default_character_file(self, tag: str) -> Path:
        """The mod-relative file a new character of ``tag`` goes to.

        ``common/characters/<TAG>_characters.txt``, unless the game or a base
        mod has a file of that name that the mod does not have: a new mod
        file there would replace their whole roster with the one character.
        """

        relative = Path("common") / "characters" / f"{tag}_characters.txt"
        target = self.mod_root / relative
        # A path that is only noted (a country of the game was prepared for
        # an edit) is not a file of the mod.
        if (
            not target.exists()
            and not any(
                character.path == target for character in self._characters.values()
            )
            and self._inherits_file(relative)
        ):
            return Path("common") / "characters" / f"{tag}_mod_characters.txt"
        return relative

    def create_character(
        self,
        tag: str,
        character: Character,
        *,
        recruit: bool = True,
        overwrite: bool = False,
        path: str | Path | None = None,
    ) -> Character:
        """Add ``character`` to the mod as a character of ``tag``; staged until ``save()``.

        The mod keeps a copy, so later changes to ``character`` do not reach
        it. An advisor role without an ``idea_token`` gets the character id,
        and one without ``allowed`` gets ``original_tag = <tag>``. The name
        (or the id) goes into the English localisation as the character's
        name and description.

        Args:
            recruit: Add the character to the country's recruited characters.
                Pass false for a character that an event or focus unlocks.
            overwrite: Replace an existing character with this id.
            path: The output file. Without it, the existing character's mod
                file or ``common/characters/<tag>_characters.txt``.

        Returns:
            The character as stored in the mod.

        Raises:
            TypeError: ``character`` is not a ``Character``, or one of its lists holds
                something of another class; nothing changed.
            NotFoundError: ``recruit`` is true and no one defines ``tag``.
            AlreadyExistsError: The id exists and ``overwrite`` is false.
            ValueError: ``tag`` or the character id is not valid, or ``path``
                is outside the mod.
        """
        tag = require_country_tag(tag)
        _check_model("create_character", character, "character", (Character,))
        _validate_portrait_channels(character.portraits)
        for instance in character.instances:
            _validate_portrait_channels(instance.portraits)
        character_id = require_script_id(character.id, label="character ID")
        if recruit and not self._is_known_country_tag(tag):
            raise not_found(
                "country",
                tag,
                self._country_tag_candidates(),
                plural="countries",
                hint=(
                    f"Cannot recruit character '{character_id}'. Create or load the "
                    "country first, or pass recruit=False for an event-unlocked definition."
                ),
            )
        existing = self._characters.get(character_id)
        if existing is not None and not overwrite:
            raise AlreadyExistsError(
                f"Character '{character_id}' already exists. "
                "Use overwrite=True only for deliberate replacement."
            )
        old_path = existing.path if existing is not None else None
        target = self._output_path(
            path
            or (
                old_path
                if old_path is not None
                and old_path.resolve(strict=False).is_relative_to(self.mod_root)
                else self._default_character_file(tag)
            ),
        )
        replacement = copy.deepcopy(character)
        replacement.id = character_id
        replacement.country_tag = tag
        replacement.path = target
        replacement.recruitment_expected = recruit
        self._reset_copied_children(replacement)
        if existing is not None and old_path == target:
            replacement.source_index = existing.source_index
            replacement.raw_block = existing.raw_block
            replacement.touched_fields = {"name", "portraits", "roles", "instances"}
        else:
            replacement.source_index = -1
            replacement.raw_block = ""
            replacement.touched_fields.clear()
        self._prepare_character_roles(replacement, tag)
        self._characters[character_id] = replacement
        if old_path is not None and old_path != target:
            if old_path in self._original_files or old_path.exists():
                self._dirty_character_files.add(old_path)
            elif not any(item.path == old_path for item in self._characters.values()):
                self._dirty_character_files.discard(old_path)
        self._dirty_characters.add(character_id)
        self._dirty_character_files.add(target)
        self._dirty.add("characters")
        if recruit:
            self._set_character_recruited(tag, character_id, recruited=True)
        if existing is not None:
            leader_roles = [
                role for role in replacement.roles if isinstance(role, CountryLeaderRole)
            ]
            self._sync_country_leader_facade(
                replacement,
                name=True,
                ideology=leader_roles[0].ideology if len(leader_roles) == 1 else None,
            )
        self._sync_character_loc(replacement)
        return replacement

    def update_character(self, character_id: str, **fields: Unpack[CharacterFields]) -> Character:
        """Patch a character's top-level ``name`` or ``portraits``.

        Roles and instances have their own methods. A character loaded from
        the game or a base mod is copied into the mod first.

        Returns:
            The updated character.

        Raises:
            NotFoundError: No character has this id.
            TypeError: A field name is unknown, or ``portraits`` holds something
                that is not a ``CharacterPortrait``; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        character = self.get_character(character_id)
        if "country_tag" in kwargs:
            raise TypeError(
                "update_character() cannot update country_tag, even to the existing tag. "
                "Remove country_tag from this call; persistent character reassignment "
                "is not supported."
            )
        _check_field_names("update_character", dict(kwargs), {"name", "portraits"})
        _check_model_lists("update_character", Character, kwargs)
        if "portraits" in kwargs:
            _validate_portrait_channels(kwargs["portraits"])
        previous_name = character.name
        self._materialize_character_override(character)
        for key, value in kwargs.items():
            setattr(character, key, copy.deepcopy(value))
        character.touched_fields.update(kwargs)
        self._dirty_characters.add(character.id)
        if character.path is not None:
            self._dirty_character_files.add(character.path)
        self._dirty.add("characters")
        if "name" in kwargs:
            self._sync_country_leader_facade(character, name=True)
            self._sync_updated_character_loc(character, previous_name=previous_name)
        return character

    def delete_character(
        self,
        character_id: str,
        *,
        remove_recruitment: bool = True,
    ) -> None:
        """Stage the deletion of a character and the localisation the mod holds for it.

        ``remove_recruitment`` also removes it from its country's
        ``recruit_character`` list. A character of the game or a base mod
        is deleted by writing an override of its file.

        Raises:
            NotFoundError: No character has this id.
        """
        character = self.get_character(character_id)
        self._materialize_character_override(character)
        self._characters.pop(character.id, None)
        if character.path is not None:
            self._dirty_character_files.add(character.path)
        self._dirty_characters.add(character.id)
        self._dirty.add("characters")
        if remove_recruitment:
            tags: list[str] = []
            if character.country_tag:
                tags.append(character.country_tag)
            for tag in self._recruiting_country_tags(character.id):
                if tag not in tags:
                    tags.append(tag)
            for tag in tags:
                self._set_character_recruited(
                    tag,
                    character.id,
                    recruited=False,
                )
        self._delete_loc_all_languages(character.id)
        self._delete_loc_all_languages(f"{character.id}_desc")

    def add_character_instance(
        self,
        character_id: str,
        instance: CharacterInstance,
    ) -> CharacterInstance:
        """Append a copy of ``instance`` to a character; staged until ``save()``.

        A character of the game or a base mod is copied into the mod first.

        Returns:
            The added instance as stored in the mod.

        Raises:
            TypeError: ``instance`` is not a ``CharacterInstance``, or one of its
                lists holds something of another class; nothing changed.
            NotFoundError: No character has this id.
            ValueError: The character comes from the game but no game install
                is configured.
        """
        character = self.get_character(character_id)
        _check_model("add_character_instance", instance, "instance", (CharacterInstance,))
        _validate_portrait_channels(instance.portraits)
        self._materialize_character_override(character)
        new_instance = copy.deepcopy(instance)
        new_instance.source_occurrence = -1
        new_instance.touched_fields.clear()
        for portrait in new_instance.portraits:
            portrait.raw_block = ""
            portrait.touched_fields.clear()
        for role in new_instance.roles:
            role.source_occurrence = -1
            role.touched_fields.clear()
        self._prepare_roles(
            new_instance.roles,
            character.country_tag,
            character.id,
        )
        character.instances.append(new_instance)
        character.touched_fields.add("instances")
        self._mark_character_dirty(character)
        return new_instance

    def update_character_instance(
        self,
        character_id: str,
        occurrence: int,
        **fields: Unpack[CharacterInstanceFields],
    ) -> CharacterInstance:
        """Patch ``allowed``, ``name`` or ``portraits`` of one instance (zero-based).

        Roles of an instance have their own methods.

        Returns:
            The updated instance.

        Raises:
            NotFoundError: The character or that instance does not exist.
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        character = self.get_character(character_id)
        self._require_character_instance(character, occurrence)
        _check_field_names(
            "update_character_instance", dict(kwargs), {"allowed", "name", "portraits"}
        )
        _check_model_lists("update_character_instance", CharacterInstance, kwargs)
        if "portraits" in kwargs:
            _validate_portrait_channels(kwargs["portraits"])
        self._materialize_character_override(character)
        instance = character.instances[occurrence]
        for key, value in kwargs.items():
            setattr(instance, key, copy.deepcopy(value))
        instance.touched_fields.update(kwargs)
        character.touched_fields.add("instances")
        self._mark_character_dirty(character)
        return instance

    def delete_character_instance(
        self,
        character_id: str,
        occurrence: int,
    ) -> None:
        """Remove one ``instance`` block (zero-based ``occurrence``) of a character.

        Raises:
            NotFoundError: The character or that instance does not exist.
        """
        character = self.get_character(character_id)
        self._require_character_instance(character, occurrence)
        self._materialize_character_override(character)
        character.instances.pop(occurrence)
        character.touched_fields.add("instances")
        self._mark_character_dirty(character)

    @staticmethod
    def _require_character_instance(character: Character, occurrence: int) -> None:
        if occurrence < 0 or occurrence >= len(character.instances):
            raise NotFoundError(
                f"Character '{character.id}' has no instance occurrence {occurrence} "
                f"({len(character.instances)} instances).",
                kind="character instance",
                id=occurrence,
            )

    def add_character_role(
        self,
        character_id: str,
        role: CharacterRole,
        *,
        instance_occurrence: int | None = None,
    ) -> CharacterRole:
        """Append a copy of ``role`` to a character or one of its instances; staged until ``save()``.

        A character of the game or a base mod is copied into the mod first.

        Args:
            instance_occurrence: Add the role to this instance (zero-based)
                instead of to the character itself.

        Returns:
            The added role as stored in the mod.

        Raises:
            TypeError: ``role`` is not a role object; nothing changed.
            NotFoundError: The character, or the chosen instance, does not exist.
            ValueError: The character comes from the game but no game install
                is configured.
        """
        _check_model("add_character_role", role, "role", typing.get_args(CharacterRole))
        character = self.get_character(character_id)
        roles, scope = self._character_role_scope(character, instance_occurrence)
        self._materialize_character_override(character)
        new_role = copy.deepcopy(role)
        new_role.source_occurrence = -1
        new_role.touched_fields.clear()
        self._prepare_roles([new_role], character.country_tag, character.id)
        roles.append(new_role)
        scope.touched_fields.add("roles")
        if isinstance(scope, CharacterInstance):
            character.touched_fields.add("instances")
        self._mark_character_dirty(character)
        return new_role

    def update_character_role(
        self,
        character_id: str,
        role_type: str,
        *,
        occurrence: int | None = None,
        instance_occurrence: int | None = None,
        **fields: Unpack[CharacterRoleFields],
    ) -> CharacterRole:
        """Patch one role of a character or of one of its instances.

        When the character has several roles of ``role_type``, pass
        ``occurrence=`` (zero-based). ``instance_occurrence=`` picks an
        instance instead of the character's own roles.

        Returns:
            The updated role.

        Raises:
            NotFoundError: The character, the instance or the role does not exist.
            TypeError: A field name is unknown; nothing changed.
            ValueError: Several roles match and no ``occurrence`` was given.
        """
        kwargs: dict[str, Any] = dict(fields)
        if role_type not in {
            "country_leader",
            "advisor",
            "corps_commander",
            "field_marshal",
            "navy_leader",
        }:
            raise ValueError(f"Unsupported character role type: {role_type}")
        character = self.get_character(character_id)
        roles, scope = self._character_role_scope(character, instance_occurrence)
        matches = [role for role in roles if role_key(role) == role_type]
        if not matches:
            raise _missing_role(character, role_type, occurrence, 0)
        if occurrence is None:
            if len(matches) != 1:
                raise ValueError(
                    f"Character '{character_id}' has {len(matches)} '{role_type}' "
                    "roles; pass occurrence= to select one."
                )
            role = matches[0]
        else:
            if occurrence < 0 or occurrence >= len(matches):
                raise _missing_role(character, role_type, occurrence, len(matches))
            role = matches[occurrence]
        internal = {"raw_block", "touched_fields", "source_occurrence", "kind"}
        valid = {
            field.name for field in dataclasses.fields(role)
        } - internal
        _check_field_names("update_character_role", dict(kwargs), valid)
        _check_model_lists("update_character_role", type(role), kwargs)
        self._materialize_character_override(character)
        for key, value in kwargs.items():
            setattr(role, key, copy.deepcopy(value))
        role.touched_fields.update(kwargs)
        scope.touched_fields.add("roles")
        if isinstance(scope, CharacterInstance):
            character.touched_fields.add("instances")
        self._mark_character_dirty(character)
        if (
            instance_occurrence is None
            and isinstance(role, CountryLeaderRole)
            and "ideology" in kwargs
        ):
            self._sync_country_leader_facade(character, ideology=role.ideology)
        return role

    def remove_character_role(
        self,
        character_id: str,
        role_type: str,
        *,
        occurrence: int | None = None,
        instance_occurrence: int | None = None,
    ) -> None:
        """Remove one role of a character or of one of its instances.

        Raises:
            NotFoundError: The character, the instance or the role does not exist.
            ValueError: Several roles match and no ``occurrence`` was given.
        """
        character = self.get_character(character_id)
        roles, scope = self._character_role_scope(character, instance_occurrence)
        indexes = [
            index for index, role in enumerate(roles) if role_key(role) == role_type
        ]
        if not indexes:
            raise _missing_role(character, role_type, occurrence, 0)
        if occurrence is None:
            if len(indexes) != 1:
                raise ValueError(
                    f"Character '{character_id}' has {len(indexes)} '{role_type}' "
                    "roles; pass occurrence= to select one."
                )
            index = indexes[0]
        else:
            if occurrence < 0 or occurrence >= len(indexes):
                raise _missing_role(character, role_type, occurrence, len(indexes))
            index = indexes[occurrence]
        self._materialize_character_override(character)
        roles.pop(index)
        scope.touched_fields.add("roles")
        if isinstance(scope, CharacterInstance):
            character.touched_fields.add("instances")
        self._mark_character_dirty(character)

    def _character_role_scope(
        self,
        character: Character,
        instance_occurrence: int | None,
    ) -> tuple[
        list[CharacterRole],
        Character | CharacterInstance,
    ]:
        if instance_occurrence is None:
            return character.roles, character
        if instance_occurrence < 0 or instance_occurrence >= len(character.instances):
            raise NotFoundError(
                f"Character '{character.id}' has no instance occurrence "
                f"{instance_occurrence} ({len(character.instances)} instances).",
                kind="character instance",
                id=instance_occurrence,
            )
        instance = character.instances[instance_occurrence]
        return instance.roles, instance

    @staticmethod
    def _reset_copied_children(character: Character) -> None:
        for portrait in character.portraits:
            portrait.raw_block = ""
            portrait.touched_fields.clear()
        for role in character.roles:
            role.source_occurrence = -1
            role.touched_fields.clear()
        for instance in character.instances:
            instance.source_occurrence = -1
            instance.touched_fields.clear()
            for portrait in instance.portraits:
                portrait.raw_block = ""
                portrait.touched_fields.clear()
            for role in instance.roles:
                role.source_occurrence = -1
                role.touched_fields.clear()

    def _has_mod_country_sources(self) -> bool:
        return (
            "countries" in self._section_loaded
            or (self.mod_root / "history" / "countries").is_dir()
            or (self.mod_root / "common" / "country_tags").is_dir()
        )

    def _recruiting_country_tags(self, character_id: str) -> list[str]:
        if "countries" in self._section_loading or not self._has_mod_country_sources():
            return []
        tags: list[str] = []
        for tag in sorted(self._countries):
            country = self._countries[tag]
            if (
                character_id in country.recruited_characters
                or (
                    country.leader is not None
                    and country.leader.character_id == character_id
                )
                or _history_recruits_character(country.raw_history, character_id)
            ):
                tags.append(tag)
        return tags

    def _resolve_character_country_tag(self, character: Character) -> str:
        if character.country_tag:
            return character.country_tag
        tags = self._recruiting_country_tags(character.id)
        if tags:
            character.country_tag = tags[0]
        return character.country_tag

    def _sync_country_leader_facade(
        self,
        character: Character,
        *,
        name: bool = False,
        ideology: str | None = None,
    ) -> None:
        if "countries" in self._section_loading or not self._has_mod_country_sources():
            return
        changed = False
        for country in self._countries.values():
            if (
                country.leader is not None
                and country.leader.character_id == character.id
            ):
                if name:
                    country.leader.name = character.name
                    changed = True
                if ideology is not None:
                    country.leader.ideology = ideology
                    changed = True
        if changed:
            self._reload_on_discard.add("countries")

    def _sync_updated_character_loc(
        self,
        character: Character,
        *,
        previous_name: str,
    ) -> None:
        name = character.name
        if not name:
            return
        # If ``name`` already resolves as a localisation key in any layer
        # (for example ``name = GER_rommel``), HOI4 resolves that key directly;
        # writing it under ``character.id`` would overwrite localized text with
        # a raw key string.
        if self.get_loc(name, default=None) is not None:
            return
        existing_name_loc = self.get_loc(character.id, default=None)
        if name == previous_name and existing_name_loc is not None:
            return
        target = (
            self.mod_root
            / "localisation"
            / "english"
            / f"{character.country_tag or 'mod'}_characters_l_english.yml"
        )
        dirty_keys: list[str] = []
        if existing_name_loc != name:
            self._loc_entries[character.id] = name
            dirty_keys.append(character.id)
        desc_key = f"{character.id}_desc"
        if self.get_loc(desc_key, default=None) is None:
            self._loc_entries[desc_key] = name
            dirty_keys.append(desc_key)
        if not dirty_keys:
            return
        for key in dirty_keys:
            self._loc_sources.setdefault(key, target)
            self._dirty_loc_files.add(self._loc_sources[key])
        self._dirty_loc_keys.update(dirty_keys)
        self._dirty.add("localization")

    def _prepare_character_roles(self, character: Character, tag: str) -> None:
        self._prepare_roles(character.roles, tag, character.id)
        for instance in character.instances:
            self._prepare_roles(instance.roles, tag, character.id)

    @staticmethod
    def _prepare_roles(
        roles: list[CharacterRole],
        tag: str,
        character_id: str = "",
    ) -> None:
        for role in roles:
            if isinstance(role, AdvisorRole):
                if not role.idea_token:
                    role.idea_token = character_id
                if not role.allowed and tag:
                    role.allowed = f"original_tag = {tag}"

    def _set_character_recruited(
        self,
        tag: str,
        character_id: str,
        *,
        recruited: bool,
    ) -> None:
        if not recruited and not self._is_known_country_tag(tag):
            return  # no country, so no recruitment list to remove it from
        country = self.get_country(tag)
        if not recruited:
            has_leader = (
                country.leader is not None
                and country.leader.character_id == character_id
            )
            if (
                character_id not in country.recruited_characters
                and not has_leader
                and tag not in self._countries
            ):
                return
        self._materialize_country_override(country)
        values = list(country.recruited_characters)
        if (
            not recruited
            and country.leader is not None
            and country.leader.character_id == character_id
        ):
            country.leader = None
        if (
            country.leader
            and country.leader.character_id
            and country.leader.character_id not in values
            and not _history_recruits_character(
                country.raw_history, country.leader.character_id
            )
        ):
            values.append(country.leader.character_id)
        if recruited and character_id not in values:
            values.append(character_id)
        if not recruited:
            values = [value for value in values if value != character_id]
        country.recruited_characters = values
        country.touched_fields.add("recruited_characters")
        self._dirty_countries.add(tag)
        self._dirty.add("countries")

    def _mark_character_dirty(self, character: Character) -> None:
        self._dirty_characters.add(character.id)
        if character.path is not None:
            self._dirty_character_files.add(character.path)
        self._dirty.add("characters")

    def _materialize_character_override(self, character: Character) -> None:
        source = character.path
        if source is None:
            target = self.mod_root / "common" / "characters" / (
                f"{character.country_tag or 'mod'}_characters.txt"
            )
            character.path = target
            self._dirty_character_files.add(target)
            return
        if source.resolve(strict=False).is_relative_to(self.mod_root):
            return
        relative = (
            self._base_content.relative(source.resolve(strict=False))
            if self._base_content is not None else None
        )
        if relative is None:
            raise ValueError(
                f"Cannot retarget character '{character.id}' without a HOI4 install"
            )
        target = self._output_path(relative)
        source_text = read_text(source)
        for item in load_characters_file(source, country_tag=character.country_tag):
            cached = self._characters.get(item.id)
            if cached is None and item.id != character.id:
                item.path = target
                self._characters[item.id] = item
            elif cached is not None and cached.path == source:
                cached.path = target
        self._original_files.setdefault(
            target,
            self._read_noted_text(target) or source_text,
        )
        character.path = target
        self._characters[character.id] = character
        self._dirty_character_files.add(target)

    @staticmethod
    def _all_character_roles(character: Character) -> tuple[CharacterRole, ...]:
        return (
            *character.roles,
            *(role for instance in character.instances for role in instance.roles),
        )
