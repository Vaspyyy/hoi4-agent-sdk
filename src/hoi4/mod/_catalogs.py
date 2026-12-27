"""Catalogs of known identifiers (ideas, events, technologies, equipment, sprites)."""

from __future__ import annotations

import contextlib
import csv
import dataclasses
import io
import re
from collections.abc import Collection
from pathlib import Path

from .._disk_cache import NAMES_ON_DISK, PAIRS_ON_DISK, DiskAnalysis, string_map
from ..characters import AdvisorRole
from ..events import VALID_EVENT_TYPES
from ..focus_layout import allow_branch_condition, block_allow_branch_condition
from ..gui import gui_windows_in_text
from ..ideas import idea_ids_in_text
from ..parser import (
    iter_assignment_blocks,
)
from ..patching import (
    top_level_assignments,
)
from ..paths import resolve_mod_output_path
from ..script_references import (
    DEFINITIONS_ON_DISK,
    Definitions,
    FileReferences,
    decode_file_references,
    definitions_of,
    encode_file_references,
    file_references,
    dynamic_tags_of,
    resolve_equipment,
)
from ..syntax import parse
from ..textio import decode_text, read_text
from ._shared import _keep_recent
from ._sources import SourcesLayer

# ``[?name]`` in a localisation text reads a variable or a flag
# (``[?SIA_flag:days_left]``); every dotted part may be the name.
_LOC_VALUE_RE = re.compile(r"\[\?([A-Za-z_@][A-Za-z0-9_.@]*)")
# Folders whose script the game reads as effects, triggers and definitions.
_CORPUS_DIRECTORIES = ("common", "events", "history")
_REFERENCES_ON_DISK = DiskAnalysis(
    "file_references", encode_file_references, decode_file_references
)


_FOCUS_KEYS = ("focus", "shared_focus", "joint_focus")


def _focus_ids(text: str) -> frozenset[str]:
    """The ``id`` of every focus in a focus file.

    Read from the focuses of each ``focus_tree`` and from the top-level
    ``focus``, ``shared_focus`` and ``joint_focus`` blocks.
    """

    ids: set[str] = set()
    root = parse(text).root
    blocks = [block for key in _FOCUS_KEYS for block in root.blocks(key, fold=True)]
    for tree in root.blocks("focus_tree", fold=True):
        blocks.extend(block for key in _FOCUS_KEYS for block in tree.blocks(key, fold=True))
    for block in blocks:
        focus_id = block.scalar("id", fold=True)
        if focus_id:
            ids.add(focus_id)
    return frozenset(ids)


def _shared_focuses_in(text: str) -> dict[str, tuple[frozenset[str], str | None]]:
    """What a tree needs to know of every top-level focus of a focus file, by id.

    These are the ``shared_focus`` and ``joint_focus`` blocks (and a bare
    ``focus``) that a tree pulls in with ``shared_focus = ID``. For each: its
    prerequisites and its ``allow_branch`` condition (``None`` without one,
    ``""`` when it always holds).
    """

    found: dict[str, tuple[frozenset[str], str | None]] = {}
    root = parse(text).root
    for key in _FOCUS_KEYS:
        for block in root.blocks(key, fold=True):
            focus_id = block.scalar("id", fold=True)
            if focus_id:
                parents = frozenset(
                    item.scalar
                    for group in block.blocks("prerequisite", fold=True)
                    for item in group.assignments("focus", fold=True)
                    if item.scalar
                )
                found[focus_id] = (parents, block_allow_branch_condition(block))
    return found


# A list of ``[id, prerequisites, condition]`` in the file's order. JSON keeps
# ``null`` (no ``allow_branch``) apart from ``""`` (one that always holds).
_SHARED_FOCUSES_ON_DISK: DiskAnalysis[dict[str, tuple[frozenset[str], str | None]]] = (
    DiskAnalysis(
        "shared_focuses",
        lambda found: [
            [focus_id, sorted(parents), condition]
            for focus_id, (parents, condition) in found.items()
        ],
        lambda data: {
            str(focus_id): (
                frozenset(str(parent) for parent in parents),
                None if condition is None else str(condition),
            )
            for focus_id, parents, condition in data
        },
    )
)


def _sprite_names(text: str) -> frozenset[str]:
    """The ``name = GFX_...`` of every sprite declared in a ``.gfx`` text."""

    names: set[str] = set()
    for assignment, _ in parse(text).root.walk():
        if assignment.op != "=" or assignment.name.lower() != "name":
            continue
        name = assignment.scalar
        if name is not None and name.startswith("GFX_"):
            names.add(name)
    return frozenset(names)


def _all_sprite_names(text: str) -> frozenset[str]:
    """The ``name`` of every sprite entry inside ``spriteTypes`` in a ``.gfx`` text."""

    names: set[str] = set()
    for container in parse(text).root.blocks("spriteTypes", fold=True):
        for entry in container.assignments():
            if entry.op != "=" or entry.block is None:
                continue
            name = entry.block.scalar("name", fold=True)
            if name:
                names.add(name.strip())
    return frozenset(names)


_GUI_WINDOWS_ON_DISK: DiskAnalysis[dict[str, frozenset[str]]] = DiskAnalysis(
    "gui_windows",
    lambda found: [[name, sorted(elements)] for name, elements in found.items()],
    lambda data: {
        str(name): frozenset(str(element) for element in elements)
        for name, elements in data
    },
)


def _name_pool_tags(text: str) -> frozenset[str]:
    """Tags (and ``default``) with a name pool block in a ``common/names`` file."""

    return frozenset(
        span.key
        for span in top_level_assignments(text)
        if span.is_block and (span.key == "default" or re.fullmatch(r"[A-Z0-9]{3}", span.key))
    )


def _sub_unit_types(text: str) -> frozenset[str]:
    """The sub-unit types the ``sub_units`` blocks of a units file define."""

    return frozenset(
        span.key
        for body, _, _ in iter_assignment_blocks(text, "sub_units")
        for span in top_level_assignments(body)
        if span.is_block
    )


def _idea_ids(text: str) -> frozenset[str]:
    """The id of every idea in an ideas file."""

    return frozenset(idea_ids_in_text(text))


def _event_ids(text: str) -> frozenset[str]:
    """The id of every event an event file defines.

    A top-level block counts when its key is an event type the game knows or
    ends in ``_event``, like the loader reads it.
    """

    doc = parse(text)
    ids = {
        event_id
        for item in doc.root.assignments()
        if item.block is not None
        and (item.name in VALID_EVENT_TYPES or item.name.endswith("_event"))
        and (event_id := item.block.scalar("id"))
    }
    ids.update(definitions_of(doc, "events/file.txt").events)
    return frozenset(ids)


def _character_ids(text: str) -> frozenset[str]:
    """The id of every character in the ``characters = { ... }`` blocks of a file."""

    return frozenset(
        character.name
        for container in parse(text).root.blocks("characters", fold=True)
        for character in container.assignments()
        if character.block is not None
    )


def _sprite_textures(text: str) -> dict[str, str]:
    """``name -> texturefile`` of every sprite declaration in a ``.gfx`` text."""

    parsed: dict[str, str] = {}
    for assignment, _ in parse(text).root.walk():
        if assignment.op != "=" or assignment.block is None:
            continue
        if not assignment.name.lower().endswith("spritetype"):
            continue
        name: str | None = None
        texture: str | None = None
        for item in assignment.block.assignments():
            if item.op != "=":
                continue
            scalar = item.scalar
            if scalar is None:
                continue
            key = item.name.lower()
            if key == "name":
                name = scalar.strip()
            elif key == "texturefile":
                texture = scalar.strip().replace("\\", "/")
        if name and texture:
            parsed[name] = texture
    return parsed


_TEXTURES_ON_DISK: DiskAnalysis[dict[str, str]] = DiskAnalysis("sprite_textures", dict, string_map)


def _loc_value_names(text: str) -> frozenset[str]:
    """Names a localisation text reads with ``[?name]``; every dotted part counts."""

    found: set[str] = set()
    for match in _LOC_VALUE_RE.finditer(text):
        found.update(part for part in match.group(1).split(".") if part)
    return frozenset(found)


def _technology_unlocks(text: str) -> tuple[tuple[str, str], ...]:
    """``(equipment, technology)`` for each ``enable_equipments`` entry, in order."""

    pairs: list[tuple[str, str]] = []
    for wrapper in parse(text).root.assignments("technologies"):
        if wrapper.block is None:
            continue
        for technology in wrapper.block.assignments():
            if technology.block is None:
                continue
            for enabled in technology.block.blocks("enable_equipments"):
                for equipment in enabled.values():
                    pairs.append((equipment.value, technology.key.value))
    return tuple(pairs)


def _dynamic_tags(text: str) -> frozenset[str]:
    """Tags declared after ``dynamic_tags = yes`` in a country tags file."""

    return frozenset(dynamic_tags_of(parse(text).root))


def _province_types(text: str) -> dict[int, str]:
    """``province id -> type`` (``land``, ``sea``, ``lake``) of ``map/definition.csv``."""

    province_types: dict[int, str] = {}
    for row in csv.reader(io.StringIO(text), delimiter=";"):
        if len(row) < 5:
            continue
        try:
            numeric_id = int(row[0].strip())
        except ValueError:
            continue
        province_types[numeric_id] = row[4].strip().lower()
    return province_types


_PROVINCE_TYPES_ON_DISK: DiskAnalysis[dict[int, str]] = DiskAnalysis(
    "province_types",
    lambda types: [[province, kind] for province, kind in types.items()],
    lambda data: {int(province): str(kind) for province, kind in data},
)


class CatalogsLayer(SourcesLayer):
    """Catalogs of known identifiers (ideas, events, technologies, equipment, sprites)."""

    def _inherited_references(self, path: Path, relative: str) -> FileReferences | None:
        """The references of an inherited file, kept until the file changes.

        A second Mod over the same game, or a second validation, does not
        parse the whole game again; a later process reads them from disk.
        """

        key = str(path)
        try:
            found = self._cached_result(
                f"file_references:{relative}",
                path,
                lambda text: file_references(key, relative, text, own=False),
                _REFERENCES_ON_DISK,
            )
        except (OSError, ValueError):
            return None
        if found.path != key:
            # Stored by a process that read the same file at another path.
            found = dataclasses.replace(found, path=key)
        return found

    def _definitions_in(self, relative: str, *, skip: Collection[Path] = ()) -> Definitions:
        """What the effective files of one folder define, read from the tree.

        Each file is read once while it is unchanged (``hoi4._file_cache``),
        and an inherited file's result is kept on disk for later processes;
        a file with a pending import is read from its pending text. ``skip``
        leaves out mod files whose content the loaded models hold.
        """

        # definitions_of routes by folder, so any file name inside it works.
        label = f"{relative}/file.txt"
        merged = Definitions()
        for _, found in self._effective_script_results(
            relative,
            f"definitions:{relative}",
            lambda text: definitions_of(parse(text), label),
            DEFINITIONS_ON_DISK,
            skip=skip,
        ):
            merged.events.update(found.events)
            merged.ideas.update(found.ideas)
            merged.advisor_ideas |= found.advisor_ideas
            merged.focus_trees |= found.focus_trees
            merged.technologies |= found.technologies
            merged.equipment.update(found.equipment)
            merged.equipment_copies.extend(found.equipment_copies)
            merged.tags |= found.tags
            merged.organizations |= found.organizations
        return merged

    # Every catalog below has one shape. The mod's own content comes from the
    # loaded models, which hold unsaved creations, edits and deletions. The
    # files of the game and the base mods, and the mod's files whose content
    # no model edit replaces (also files that failed to load), come from a
    # scan that hoi4._file_cache keeps per file until the file changes. A
    # mod file with unsaved model edits is not scanned, so a deleted id does
    # not come back, and nothing about the mod's content is kept in
    # _scan_cache, so save() and discard() never leave a catalog stale.

    def _known_advisor_idea_ids(self) -> set[str]:
        """``idea_token`` of every advisor: hired, removed and checked as ideas."""

        tokens = {
            role.idea_token
            for character in self._characters.values()
            for role in (
                *character.roles,
                *(role for instance in character.instances for role in instance.roles),
            )
            if isinstance(role, AdvisorRole) and role.idea_token
        }
        replaced = set(self._group_characters_by_file(dirty_only=True))
        tokens |= self._definitions_in("common/characters", skip=replaced).advisor_ideas
        return tokens

    def _known_organization_ids(self) -> set[str]:
        """Military-industrial organizations; ``show_ideas_tooltip`` can name them."""

        return set(self._definitions_in("common/military_industrial_organization").organizations)

    def _defined_country_tags(self) -> set[str]:
        """Every country tag the game will know with this mod, pending edits included.

        The tags of the effective ``common/country_tags`` files: the game's
        and the base mods' files unless the mod overrides them or hides the
        folder with ``replace_path``, and the mod's own. A country deleted
        through the API is gone from the mod's files before ``save()``, and
        a created one is there.
        """

        purpose = "definitions:common/country_tags"
        label = "common/country_tags/file.txt"
        deleted = set(self._deleted_countries)
        tags: set[str] = set()
        for _, source, pending in self._effective_script_files("common/country_tags"):
            try:
                if pending is not None:
                    found = definitions_of(parse(pending()), label).tags
                else:
                    # The same entry as ``_definitions_in("common/country_tags")``.
                    found = self._cached_result(
                        purpose,
                        source,
                        lambda text: definitions_of(parse(text), label),
                        DEFINITIONS_ON_DISK,
                    ).tags
            except (OSError, ValueError):
                continue
            own = pending is not None or source.is_relative_to(self.mod_root)
            tags |= found - deleted if own else found
        tags.update(self._countries)
        return tags

    def _known_country_tags(self) -> set[str]:
        """Every tag a script may scope into.

        The defined tags and the aliases of ``common/country_tag_aliases``
        (``SOU``, ``SPD``, ``VIC``, ...). Dynamic tags ``D01`` to ``D99`` are
        checked by their shape.
        """

        tags = self._defined_country_tags()
        tags |= self._definitions_in("common/country_tag_aliases").tags
        return tags

    def _known_focus_tree_ids(self) -> set[str]:
        """Focus trees of the mod (with pending edits) and the ones it inherits.

        The container of a file's top-level focuses (``kind == "file"``) is
        not a tree the game knows.
        """

        trees = self._own_focus_tree_ids()
        replaced = set(self._group_focus_trees_by_file(dirty_only=True))
        trees |= self._definitions_in("common/national_focus", skip=replaced).focus_trees
        return trees

    def _shared_focuses(
        self,
    ) -> tuple[dict[str, frozenset[str]], dict[str, str | None]]:
        """The prerequisites and the ``allow_branch`` condition of every shared or joint focus.

        Two maps by focus id, for every such focus the game will know.
        ``shared_focus = ID`` in a tree puts ``ID`` on its canvas, and with it
        the shared focuses below it; a focus of the tree that hangs below one
        is hidden with it. The mod's own come from the models (with pending
        edits), the inherited ones from a scan of each file (kept on disk
        for later processes).
        """

        parents: dict[str, frozenset[str]] = {}
        conditions: dict[str, str | None] = {}
        for tree in self._focus_trees.values():
            if tree.kind != "file":
                continue
            for focus in tree.focuses:
                if focus.id:
                    parents[focus.id] = frozenset(
                        ref for group in focus.prerequisites for ref in group
                    )
                    conditions[focus.id] = allow_branch_condition(focus)
        replaced = set(self._group_focus_trees_by_file(dirty_only=True))
        for _, found in self._effective_script_results(
            "common/national_focus",
            "shared_focuses",
            _shared_focuses_in,
            _SHARED_FOCUSES_ON_DISK,
            skip=replaced,
        ):
            for focus_id, (refs, condition) in found.items():
                if focus_id not in parents:
                    parents[focus_id] = refs
                    conditions[focus_id] = condition
        return parents, conditions

    def _own_focus_tree_ids(self) -> set[str]:
        """The mod's own focus trees, with pending edits.

        The container of a file's top-level focuses is left out: it is how
        the SDK holds them, and ``load_focus_tree`` cannot name it.
        """

        return {tree_id for tree_id, tree in self._focus_trees.items() if tree.kind != "file"}

    def _known_focus_ids(self) -> set[str]:
        """Every focus id of the mod (with pending edits) and of the files it inherits.

        Shared and joint focuses count, so a mod's focus may require or
        anchor to a focus the game defines. Each file is scanned once while
        it is unchanged. The mod's files with unsaved focus edits are read
        from the models only, so a deleted focus does not come back.
        """

        ids = {focus.id for tree in self._focus_trees.values() for focus in tree.focuses}
        replaced = set(self._group_focus_trees_by_file(dirty_only=True))
        for _, found in self._effective_script_results(
            "common/national_focus", "focus_ids", _focus_ids, NAMES_ON_DISK, skip=replaced
        ):
            ids |= found
        return ids

    def _localisation_value_names(self) -> set[str]:
        """Names that localisation texts read with ``[?name]``: variables and flags.

        Read from the mod's entries (with pending edits) and the effective
        English localisation it inherits (honoring mod overrides and
        ``replace_path``).
        """

        def build() -> set[str]:
            names: set[str] = set()
            if self._base_content is not None:
                pending_files = (
                    set(self._group_loc_by_file(dirty_only=True))
                    if "localization" in self._dirty
                    else set()
                )
                for relative, path in self.content_files("localisation").items():
                    if self._in_mod_root(path):
                        continue
                    rel_path = Path(relative)
                    if rel_path.suffix.lower() != ".yml":
                        continue
                    in_english_dir = rel_path.parts[:2] == ("localisation", "english")
                    if not in_english_dir and "english" not in rel_path.name.lower():
                        continue
                    # With base mods, ``self._loc_entries`` already holds every
                    # effective ``localisation/english`` entry (with key-level
                    # overrides and pending edits applied).
                    if self._content_layers is not None and in_english_dir:
                        continue
                    if self.mod_root / rel_path in pending_files:
                        continue
                    try:
                        found = self._cached_result(
                            "localisation_value_names", path, _loc_value_names, NAMES_ON_DISK
                        )
                    except (OSError, ValueError):
                        continue
                    names |= found
            for value in self._loc_entries.values():
                if "[?" in value:
                    names |= _loc_value_names(value)
            return names

        return set(self._run_cached("localisation_value_names", build))

    def _pending_script_texts(self) -> dict[Path, str | None]:
        """Text every changed file will have after ``save()``; ``None`` deletes it.

        Rendered once per validate() run; the result is shared, never change it.
        """

        return self._run_cached("pending_script_texts", self._render_pending_script_texts)

    def _render_pending_script_texts(self) -> dict[Path, str | None]:
        render = getattr(self, "_render_dirty_files", None)
        pending: dict[Path, str | None] = {
            resolve_mod_output_path(self.mod_root, path): content
            for path, content in self._script_file_updates.items()
        }
        if render is None:
            return pending
        try:
            pending.update(render())
        except Exception:
            # A malformed pending edit (or save guard) failed full rendering.
            # Render each dirty file independently so validation still inspects
            # every valid pending edit and never reads stale on-disk text for a
            # dirty file that failed to serialize.
            pending.update(self._render_dirty_files_best_effort())
        return pending

    def _render_dirty_files_best_effort(self) -> dict[Path, str | None]:
        from ..bookmarks import serialize_bookmarks_file
        from ..characters import serialize_characters_file
        from ..countries import (
            country_color_tags,
            country_file_paths,
            country_table_colors,
            seed_country_colors_file,
            serialize_country_colors_file,
            serialize_country_files,
        )
        from ..decisions import serialize_decision_categories_file, serialize_decisions_file
        from ..dynamic_modifiers import serialize_dynamic_modifiers_file
        from ..events import serialize_events_file
        from ..focus import serialize_focus_file
        from ..gui import serialize_gui_file
        from ..ideas import serialize_ideas_file
        from ..ideologies import load_ideologies_file, serialize_ideologies_file
        from ..layers import FolderView
        from ..on_actions import serialize_on_actions_file
        from ..oob import serialize_oob
        from ..states import serialize_state
        from ..tags import (
            country_tag_entries,
            remove_country_tag_entries,
            sort_generated_country_tags,
        )

        rendered: dict[Path, str | None] = dict(self._script_file_updates)
        same_as_inherited = getattr(self, "_same_as_inherited", None)
        repair_override = getattr(self, "_repair_new_override", None)

        if "country_names" in self._dirty:
            path = self.mod_root / "common" / "names" / "00_generated_names.txt"
            try:
                rendered[path] = self._render_country_name_pools() or None
            except Exception:
                rendered[path] = None

        if "countries" in self._dirty:
            tag_path = self.mod_root / "common" / "country_tags" / "00_generated_tags.txt"
            try:
                tag_text = remove_country_tag_entries(
                    self._read_current_text(tag_path), set(self._deleted_countries)
                )
                for tag in sorted(self._dirty_countries):
                    if tag not in self._countries:
                        continue
                    line = f'{tag} = "countries/{tag}.txt"'
                    declared_in_mod = tag in self._country_tag_mappings.get(
                        FolderView(self.mod_root), {}
                    )
                    declared_by_vanilla = tag in self._vanilla_tags
                    if (
                        not declared_in_mod
                        and not declared_by_vanilla
                        and tag not in {registered for registered, _ in country_tag_entries(tag_text)}
                    ):
                        tag_text = (
                            tag_text.rstrip() + ("\n" if tag_text.strip() else "") + line + "\n"
                        )
                tag_text = sort_generated_country_tags(tag_text)
                rendered[tag_path] = tag_text or None
            except Exception:
                rendered[tag_path] = None
            tags_dir = self.mod_root / "common" / "country_tags"
            if self._deleted_countries and tags_dir.is_dir():
                for source_path in sorted(tags_dir.glob("*.txt")):
                    if source_path == tag_path:
                        continue
                    try:
                        source_text = self._read_current_text(source_path)
                        updated_text = remove_country_tag_entries(
                            source_text, set(self._deleted_countries)
                        )
                        if updated_text != source_text:
                            rendered[source_path] = updated_text or None
                    except Exception:
                        rendered[source_path] = None
            for deleted_country in self._deleted_countries.values():
                for path in country_file_paths(self.mod_root, deleted_country):
                    rendered[resolve_mod_output_path(self.mod_root, path)] = None
            for tag in sorted(self._dirty_countries):
                dirty_country = self._countries.get(tag)
                if dirty_country is None:
                    continue
                try:
                    country_files = serialize_country_files(
                        self.mod_root,
                        dirty_country,
                        keep_history_path=self._overrides_inherited(dirty_country.history_path),
                    )
                except Exception:
                    for path in country_file_paths(self.mod_root, dirty_country):
                        rendered[resolve_mod_output_path(self.mod_root, path)] = None
                    continue
                for path, content in country_files.items():
                    if path in self._dirty_character_files:
                        continue
                    if (
                        not path.exists()
                        and same_as_inherited is not None
                        and same_as_inherited(path, content)
                    ):
                        continue
                    rendered[path] = content
                if (
                    dirty_country.history_path is not None
                    and dirty_country.history_path not in country_files
                ):
                    rendered[dirty_country.history_path] = None
            colors_path = self.mod_root / "common" / "countries" / "colors.txt"
            try:
                colors_original = self._read_current_text(colors_path)
                existing_color_tags = country_color_tags(colors_original)
                own_table = bool(colors_original.strip()) or colors_path in self._script_file_updates
                inherited_colors_path = (
                    self._base_content.file("common/countries/colors.txt")
                    if self._base_content is not None and not own_table
                    else None
                )
                inherited_colors = (
                    read_text(inherited_colors_path) if inherited_colors_path is not None else ""
                )
                table_tags = existing_color_tags | country_color_tags(inherited_colors)
                current_colors = colors_original or inherited_colors
                color_updates = {
                    tag: country.color
                    for tag in self._dirty_countries
                    if (country := self._countries.get(tag)) is not None
                    and {"*", "color", "color_ui"} & country.touched_fields
                    and (
                        tag in table_tags
                        or (tag in self._vanilla_tags and country.color_ui is not None)
                    )
                    and country_table_colors(current_colors, tag)
                    != (
                        tuple(country.color),
                        tuple(country.color_ui) if country.color_ui is not None else None,
                    )
                }
                ui_color_updates = {
                    tag: self._countries[tag].color_ui for tag in color_updates
                }
                deleted_color_tags = set(self._deleted_countries) & existing_color_tags
                colors_base = self._script_file_updates.get(colors_path, colors_original)
                if (
                    (color_updates or deleted_color_tags)
                    and self._base_content is not None
                    and not own_table
                ):
                    vanilla_colors_path = self._base_content.file("common/countries/colors.txt")
                    if vanilla_colors_path is not None:
                        colors_base = seed_country_colors_file(
                            colors_base, read_text(vanilla_colors_path)
                        )
                colors_text = serialize_country_colors_file(
                    colors_base,
                    color_updates,
                    deleted_tags=deleted_color_tags,
                    ui_colors=ui_color_updates,
                )
                if colors_text != colors_original and not (
                    not colors_path.exists()
                    and same_as_inherited is not None
                    and same_as_inherited(colors_path, colors_text)
                ):
                    rendered[colors_path] = colors_text or None
            except Exception:
                rendered[colors_path] = None

        if "characters" in self._dirty:
            for path, characters in self._group_characters_by_file(dirty_only=True).items():
                try:
                    rendered[path] = serialize_characters_file(
                        characters, self._original_files.get(path, "")
                    )
                except Exception:
                    rendered[path] = None

        if "oobs" in self._dirty:
            for path in self._dirty_oob_files:
                matching = next((oob for oob in self._oobs.values() if oob.path == path), None)
                try:
                    rendered[path] = serialize_oob(matching) if matching is not None else None
                except Exception:
                    rendered[path] = None

        if "states" in self._dirty:
            rendered.update(self._deleted_state_files)
            for state_id in self._dirty_states:
                state = self._states.get(state_id)
                if state is None:
                    continue
                path = resolve_mod_output_path(
                    self.mod_root,
                    state.path or Path("history") / "states" / f"{state_id}-STATE.txt",
                )
                try:
                    rendered[path] = serialize_state(state)
                except Exception:
                    rendered[path] = None

        if "map" in self._dirty:
            for relative, map_text in self._map_file_updates.items():
                rendered[self.mod_root / relative] = map_text

        if "events" in self._dirty:
            event_files, namespaces = self._group_events_by_file(dirty_only=True)
            for path, events in event_files.items():
                try:
                    rendered[path] = serialize_events_file(
                        namespaces.get(path), events, self._original_files.get(path, "")
                    )
                except Exception:
                    rendered[path] = None

        if "on_actions" in self._dirty:
            for path, actions in self._group_on_actions_by_file(dirty_only=True).items():
                original = self._original_files.get(path)
                if not actions and original is None:
                    rendered[path] = None
                else:
                    try:
                        rendered[path] = serialize_on_actions_file(actions, original or "")
                    except Exception:
                        rendered[path] = None

        if "decisions" in self._dirty:
            for path, categories in self._group_decisions_by_file(dirty_only=True).items():
                try:
                    rendered[path] = serialize_decisions_file(
                        categories, self._original_files.get(path, "")
                    )
                except Exception:
                    rendered[path] = None
            for path, categories in self._group_decision_categories_by_file(
                dirty_only=True
            ).items():
                try:
                    category_text = serialize_decision_categories_file(
                        categories, self._original_files.get(path, "")
                    )
                    rendered[path] = category_text if category_text.strip() else None
                except Exception:
                    rendered[path] = None

        if "ideas" in self._dirty:
            for path, ideas in self._group_ideas_by_file(dirty_only=True).items():
                container = self._idea_file_containers.get(path)
                if container is None:
                    container = "ideas" if path.parent.name == "ideas" else "country_ideas"
                try:
                    rendered[path] = serialize_ideas_file(
                        ideas,
                        container_name=container,
                        original=self._original_files.get(path, ""),
                    )
                except Exception:
                    rendered[path] = None

        if "ideologies" in self._dirty:
            for path in self._dirty_ideology_files:
                ideologies = [
                    ideology for ideology in self._ideologies.values() if ideology.path == path
                ]
                original = self._original_files.get(path, "")
                if (
                    path not in self._original_files
                    and not path.is_file()
                    and self._base_content is not None
                ):
                    source = self._base_content.file(path.relative_to(self.mod_root))
                    if source is not None:
                        original = self._read_current_text(source)
                        updated_ids = {ideology.id for ideology in ideologies}
                        ideologies.extend(
                            sibling
                            for sibling in load_ideologies_file(source)
                            if sibling.id not in updated_ids
                        )
                try:
                    rendered[path] = serialize_ideologies_file(ideologies, original=original)
                except Exception:
                    rendered[path] = None

        if "dynamic_modifiers" in self._dirty:
            for path in self._dirty_dynamic_modifier_files:
                modifiers = [
                    modifier
                    for modifier in self._dynamic_modifiers.values()
                    if modifier.path == path
                ]
                try:
                    dynamic_text = serialize_dynamic_modifiers_file(
                        modifiers, original=self._original_files.get(path, "")
                    )
                    inherited = self._inherits_file(path.relative_to(self.mod_root))
                    rendered[path] = dynamic_text if dynamic_text.strip() or inherited else None
                except Exception:
                    rendered[path] = None

        if "bookmarks" in self._dirty:
            for path in self._dirty_bookmark_files:
                bookmarks = [bookmark for bookmark in self._bookmarks if bookmark.path == path]
                try:
                    rendered[path] = serialize_bookmarks_file(
                        bookmarks, original=self._original_files.get(path, "")
                    )
                except Exception:
                    rendered[path] = None

        if "defines" in self._dirty:
            for path in sorted(self._dirty_define_files):
                try:
                    rendered[path] = self._render_define_file(path)
                except Exception:
                    rendered[path] = None

        if "focus" in self._dirty:
            for path, trees in self._group_focus_trees_by_file(dirty_only=True).items():
                try:
                    rendered[path] = serialize_focus_file(trees, self._original_files.get(path, ""))
                except Exception:
                    rendered[path] = None

        if "gui" in self._dirty:
            for path in self._dirty_gui_files:
                windows = [
                    window for window in self._gui_windows.values() if window.path == path
                ]
                try:
                    gui_text = serialize_gui_file(
                        windows, original=self._original_files.get(path, "")
                    )
                    inherited = self._inherits_file(path.relative_to(self.mod_root))
                    rendered[path] = gui_text if gui_text.strip() or inherited else None
                except Exception:
                    rendered[path] = None

        resolved: dict[Path, str | None] = {}
        for path, output in rendered.items():
            try:
                output_path = resolve_mod_output_path(self.mod_root, path)
            except ValueError:
                continue
            if output is not None and repair_override is not None:
                with contextlib.suppress(Exception):
                    output = repair_override(output_path, output)
            resolved[output_path] = output
        return resolved

    def _reference_corpus(self, *, inherited: bool = True) -> list[FileReferences]:
        """The references of every script file the game will read.

        The mod's own files come with their pending edits. With ``inherited``,
        the files of the game and base mods that the mod does not override (or
        hide with ``replace_path``) come too, marked ``own=False``. The checks
        of one validate() run share the list.
        """

        return list(
            self._run_cached(
                f"reference_corpus:{inherited}",
                lambda: self._build_reference_corpus(inherited=inherited),
            )
        )

    def _build_reference_corpus(self, *, inherited: bool) -> list[FileReferences]:
        pending = self._pending_script_texts()
        sources: dict[str, Path] = {}
        for top in _CORPUS_DIRECTORIES:
            if inherited:
                sources.update(
                    (Path(relative).as_posix(), path)
                    for relative, path in self.content_files(top).items()
                )
            else:
                folder = self.mod_root / top
                if folder.is_dir():
                    for path in folder.rglob("*.txt"):
                        sources[path.relative_to(self.mod_root).as_posix()] = path
        for path in pending:
            if path.is_relative_to(self.mod_root):
                relative = path.relative_to(self.mod_root).as_posix()
                if relative.split("/", 1)[0] in _CORPUS_DIRECTORIES:
                    sources[relative] = path
        cache = self._own_reference_cache
        characters = self._character_scope_names()
        corpus: list[FileReferences] = []
        for relative, path in sorted(sources.items()):
            if not relative.endswith(".txt"):
                continue
            if not self._in_mod_root(path):
                found = self._inherited_references(path, relative)
                if found is not None:
                    corpus.append(found)
                continue
            if path in pending:
                text = pending[path]
                if text is None:
                    continue
            else:
                try:
                    text = read_text(path)
                except (OSError, ValueError):
                    continue
            cached = cache.get(path)
            if cached is None or cached[0] != text or cached[1] is not characters:
                found = file_references(
                    str(path), relative, text, own=True, characters=characters
                )
                cached = (text, characters, found)
                cache[path] = cached
            corpus.append(cached[2])
        return corpus

    def _character_scope_names(self) -> frozenset[str]:
        """The ids of every character, lower case: used as a key, one opens its scope.

        The references of the mod's own files are read with them, so what
        stands inside ``GER_erwin_rommel = { owner = { ... } }`` keeps its
        scope. The files of the game are read without: their references are
        only counted as uses.
        """

        def build() -> frozenset[str]:
            names = frozenset(name.lower() for name in self._known_character_ids())
            # The same object as long as the names are the same, so that the
            # cached references of a file are checked by identity.
            if names != self._character_scope_names_seen:
                self._character_scope_names_seen = names
            return self._character_scope_names_seen

        return self._run_cached("character_scope_names", build)

    def _known_idea_ids(self) -> set[str]:
        ids = set(self._ideas)
        # Dirty files will be serialized from their surviving models, and an
        # imported idea file is loaded into them. Never recover deleted IDs
        # from their on-disk contents.
        replaced = set(self._group_ideas_by_file(dirty_only=True))
        replaced.update(self._script_file_updates)
        for relative in ("common/ideas", "common/national_ideas"):
            for _, found in self._effective_script_results(
                relative, "idea_ids", _idea_ids, NAMES_ON_DISK, skip=replaced
            ):
                ids |= found
        return ids

    def _known_event_ids(self) -> set[str]:
        ids = set(self._events)
        replaced = set(self._group_events_by_file(dirty_only=True)[0])
        for _, found in self._effective_script_results(
            "events", "event_ids", _event_ids, NAMES_ON_DISK, skip=replaced
        ):
            ids |= found
        return ids

    def _known_character_ids(self) -> set[str]:
        ids = set(self._characters)
        replaced = set(self._group_characters_by_file(dirty_only=True))
        for _, found in self._effective_script_results(
            "common/characters", "character_ids", _character_ids, NAMES_ON_DISK, skip=replaced
        ):
            ids |= found
        return ids

    def _known_focus_icons(self) -> set[str]:
        """Every ``GFX_`` sprite of the effective ``interface/*.gfx`` files.

        A staged sprite file (not saved yet) replaces the file on disk.
        """

        icons: set[str] = set()
        for name, source in self.content_files("interface").items():
            if not name.lower().endswith(".gfx"):
                continue
            if self.mod_root / name in self._pending_asset_writes:
                continue
            try:
                found = self._cached_result("sprite_names", source, _sprite_names, NAMES_ON_DISK)
            except (OSError, ValueError):
                continue
            icons |= found
        for path, content in self._pending_asset_writes.items():
            if path.suffix.lower() == ".gfx":
                icons |= _sprite_names(decode_text(content))
        return icons

    def _known_sprite_names(self) -> set[str]:
        """Every sprite ``name`` declared in effective ``interface/**/*.gfx`` files.

        Unlike ``_known_focus_icons()``, this also includes non-``GFX_`` UI
        sprites (such as ``button_type_1`` or ``ToolTip``) and staged ``.gfx``
        writes.
        """

        def build() -> set[str]:
            sprites: set[str] = set()
            for name, source in self.content_files("interface").items():
                if not name.lower().endswith(".gfx"):
                    continue
                if self.mod_root / name in self._pending_asset_writes:
                    continue
                try:
                    found = self._cached_result(
                        "all_sprite_names", source, _all_sprite_names, NAMES_ON_DISK
                    )
                except (OSError, ValueError):
                    continue
                sprites |= found
            for path, content in self._pending_asset_writes.items():
                if path.suffix.lower() == ".gfx":
                    sprites |= _all_sprite_names(decode_text(content))
            return sprites

        return set(self._run_cached("all_sprite_names", build))

    def _known_gui_windows(self) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
        """Map effective ``interface/**/*.gui`` window names to their element names.

        Returns ``(window_elements, file_elements_by_window)`` where
        ``window_elements[win]`` is the set of named controls inside ``win``,
        and ``file_elements_by_window[win]`` is the union of all named controls
        across sibling windows in the same ``.gui`` file (used when a
        ``scripted_gui`` ``dynamic_lists`` entry picks its ``entry_container``
        dynamically via scripted localisation).
        """

        def build() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
            by_file: dict[str, dict[str, set[str]]] = {}
            pending = self._pending_script_texts()
            mod_gui_relatives: set[str] = set()

            for window in self._gui_windows.values():
                if window.path is not None and window.path.is_relative_to(self.mod_root):
                    rel = window.path.relative_to(self.mod_root).as_posix()
                else:
                    rel = f"interface/{window.name}.gui"
                mod_gui_relatives.add(rel)
                by_file.setdefault(rel, {}).setdefault(window.name, set()).update(
                    window.element_names()
                )

            for path in self._dirty_gui_files:
                if path.is_relative_to(self.mod_root):
                    mod_gui_relatives.add(path.relative_to(self.mod_root).as_posix())
            for path, text in pending.items():
                if (
                    path.is_relative_to(self.mod_root)
                    and path.suffix.lower() == ".gui"
                    and path.is_relative_to(self.mod_root / "interface")
                ):
                    rel = path.relative_to(self.mod_root).as_posix()
                    if rel not in mod_gui_relatives and text is not None:
                        mod_gui_relatives.add(rel)
                        for wname, elems in gui_windows_in_text(text).items():
                            by_file.setdefault(rel, {}).setdefault(wname, set()).update(elems)

            for name, source in self.content_files("interface").items():
                if not name.lower().endswith(".gui"):
                    continue
                rel = Path(name).as_posix()
                if rel in mod_gui_relatives or self._in_mod_root(source):
                    continue
                try:
                    found = self._cached_result(
                        "gui_windows", source, gui_windows_in_text, _GUI_WINDOWS_ON_DISK
                    )
                except (OSError, ValueError):
                    continue
                for wname, elems in found.items():
                    by_file.setdefault(rel, {}).setdefault(wname, set()).update(elems)

            window_elements: dict[str, set[str]] = {}
            file_elements_by_window: dict[str, set[str]] = {}
            for windows_in_file in by_file.values():
                all_in_file: set[str] = set()
                for win_elems in windows_in_file.values():
                    all_in_file |= win_elems
                for wname, win_elems in windows_in_file.items():
                    window_elements.setdefault(wname, set()).update(win_elems)
                    file_elements_by_window.setdefault(wname, set()).update(all_in_file)
            return window_elements, file_elements_by_window

        windows, file_elems = self._run_cached("known_gui_windows", build)
        return (
            {name: set(elems) for name, elems in windows.items()},
            {name: set(elems) for name, elems in file_elems.items()},
        )

    def _known_sprite_textures(self) -> dict[str, str]:
        # Results of an earlier run are reused by exact file text. The texts
        # of this run and the newest older ones are kept, so the cache does
        # not grow with every edit of a long session.
        scanned_before = self._sprite_text_parse_cache
        scanned: dict[str, dict[str, str]] = {}

        def scan_text(text: str, textures: dict[str, str]) -> None:
            cached = scanned.get(text)
            if cached is None:
                cached = scanned_before.get(text)
                if cached is None:
                    cached = _sprite_textures(text)
                scanned[text] = cached
            textures.update(cached)

        def build() -> dict[str, str]:
            textures: dict[str, str] = {}
            inherited_files: list[Path] = []
            own_files: list[Path] = []
            for name, source in self.content_files("interface").items():
                if not name.lower().endswith(".gfx"):
                    continue
                if self.mod_root / name in self._pending_asset_writes:
                    continue
                if self._in_mod_root(source):
                    own_files.append(source)
                else:
                    inherited_files.append(source)
            inherited_files.sort(key=self._inherited_layer)
            for path in inherited_files:
                try:
                    found: dict[str, str] = self._cached_result(
                        "sprite_textures", path, _sprite_textures, _TEXTURES_ON_DISK
                    )
                except (OSError, ValueError):
                    continue
                textures.update(found)
            for path in own_files:
                try:
                    text = read_text(path)
                    scan_text(text, textures)
                except (OSError, ValueError):
                    continue
            for path, content in self._pending_asset_writes.items():
                if path.suffix.lower() == ".gfx":
                    scan_text(decode_text(content), textures)
            self._sprite_text_parse_cache = _keep_recent(scanned_before, scanned)
            return textures

        # The country package check asks once per country; within one
        # validate() run the mod's files do not change, so read them once.
        return dict(self._run_cached("sprite_textures", build))

    def _texture_exists(self, relative_path: str) -> bool:
        normalized = relative_path.replace("\\", "/").lstrip("/")
        if not normalized:
            return False
        try:
            target = resolve_mod_output_path(self.mod_root, normalized)
            if target in self._pending_asset_writes:
                return True
            return self.resolve_content_path(normalized) is not None
        except ValueError:
            return False

    def _known_technology_ids(self) -> set[str]:
        return set(self._definitions_in("common/technologies").technologies)

    def _equipment_unlock_technologies(self) -> dict[str, tuple[str, ...]]:
        if self._equipment_unlock_cache is not None:
            return dict(self._equipment_unlock_cache)
        unlocks: dict[str, list[str]] = {}
        for _, pairs in self._effective_script_results(
            "common/technologies", "equipment_unlocks", _technology_unlocks, PAIRS_ON_DISK
        ):
            for equipment, technology in pairs:
                unlocks.setdefault(equipment, []).append(technology)
        self._equipment_unlock_cache = {
            equipment: tuple(dict.fromkeys(technologies))
            for equipment, technologies in unlocks.items()
        }
        return dict(self._equipment_unlock_cache)

    def _known_equipment_ids(self) -> set[str]:
        found = self._definitions_in("common/units/equipment")
        return set(resolve_equipment(found.equipment, found.equipment_copies))

    def _dynamic_country_tags(self) -> set[str]:
        """Tags declared after ``dynamic_tags = yes`` in a tag file: civil-war tags."""

        tags: set[str] = set()
        for _, found in self._effective_script_results(
            "common/country_tags", "dynamic_tags", _dynamic_tags, NAMES_ON_DISK
        ):
            tags |= found
        return tags

    def _known_country_name_pool_tags(self) -> set[str]:
        """Tags with a name pool; the pending ``set_country_name_pool`` edits count."""

        tags: set[str] = set()
        for _, found in self._effective_script_results(
            "common/names", "name_pool_tags", _name_pool_tags, NAMES_ON_DISK
        ):
            tags |= found
        return tags

    def _known_sub_unit_types(self) -> set[str]:
        """Sub-unit types of ``common/units/*.txt`` (not its sub-folders)."""

        units = self.mod_root / "common" / "units"
        nested = {
            target
            for target, _, _ in self._effective_script_files("common/units")
            if target.parent != units
        }
        result: set[str] = set()
        for _, found in self._effective_script_results(
            "common/units", "sub_unit_types", _sub_unit_types, NAMES_ON_DISK, skip=nested
        ):
            result |= found
        return result

    def _effective_province_types(self) -> dict[int, str]:
        cached = self._scan_cache.get("province_type_rows")
        if cached is not None:
            # The scan cache stores strings, so encode ``id:type`` pairs.
            cached_result: dict[int, str] = {}
            for item in cached:
                id_text, separator, province_type = item.partition(":")
                if separator and id_text.isdigit():
                    cached_result[int(id_text)] = province_type
            return cached_result
        path: Path | None = next(
            (
                found for view in self._data_views()
                if (found := view.file("map/definition.csv")) is not None
            ),
            None,
        )
        province_types: dict[int, str] = {}
        if path is not None:
            rows: dict[int, str] = self._cached_result(
                "province_types", path, _province_types, _PROVINCE_TYPES_ON_DISK
            )
            province_types = dict(rows)
        self._scan_cache["province_type_rows"] = {
            f"{province_id}:{province_type}"
            for province_id, province_type in province_types.items()
        }
        return province_types
