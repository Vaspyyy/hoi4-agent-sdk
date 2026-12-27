"""Country package completeness validation."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal
from collections.abc import Sequence

from ..characters import (
    AdvisorRole,
    ArmyCommanderRole,
    CountryLeaderRole,
)
from ..country_package import CountryPackageReport
from ..oob import (
    OrderOfBattle,
)
from ..parser import (
    ParseError,
    PdxNode,
    parse_pdx,
)
from ..countries import STANDARD_IDEOLOGY_GROUPS
from ..types import (
    Country,
    ValidationIssue,
)
from ..validation import validate_country
from ._characters import CharactersLayer
from ._context import ContextLayer
from ._oob_validation import OobValidationLayer
from ._oobs import OobsLayer
from ._shared import _keep_recent

# A localisation key: no spaces, with an underscore (``GER_erwin_rommel``).
# A name without one is the text the SDK wrote, not a key.
_KEY_LIKE_RE = re.compile(r"[\w.\-]*_[\w.\-]*")
_PORTRAIT_TEXTURE_EXTENSIONS = (".dds", ".tga", ".png")


def _is_portrait_texture_path(value: str) -> bool:
    """Whether a portrait reference names a texture file rather than a sprite."""

    normalized = value.strip()
    if not normalized:
        return False
    return (
        "/" in normalized
        or "\\" in normalized
        or normalized.lower().endswith(_PORTRAIT_TEXTURE_EXTENSIONS)
    )


def _runtime_activation_of(
    root: PdxNode,
) -> dict[str, tuple[set[int], set[int], set[str]]]:
    """What one effect gives each key's runtime activation evidence.

    For a country tag, that is the states it gets with ``transfer_state``
    inside its own block, the states that add its core inside a state
    block, and how it is activated (``release``, ``release_puppet``,
    ``puppet``, ``create_subject``). A block keyed by the tag puts the
    effects below it in the tag's scope; a numeric block (a state) ends it
    and starts a state scope, which the tag's own block ends again. Every
    block key is recorded, because any string may be asked about.
    """

    found: dict[str, tuple[set[int], set[int], set[str]]] = {}

    def entry(key: str) -> tuple[set[int], set[int], set[str]]:
        value = found.get(key)
        if value is None:
            value = found[key] = (set(), set(), set())
        return value

    def scalar_int(node: PdxNode) -> int | None:
        if node.value is None:
            return None
        try:
            return int(node.value)
        except ValueError:
            return None

    # ``scoped``: the keys of the blocks entered since the last state block,
    # which are the keys in whose country scope a statement runs. ``state``:
    # the id of that state block, or None outside one. A statement is in
    # the state scope of key K when ``state`` is set and K's own block was
    # not entered below it. A state block's own key counts as entered, so a
    # key that is all digits is in its own scope there, as the per-country
    # walk this replaces had it.
    def walk(node: PdxNode, scoped: frozenset[str], state: int | None) -> None:
        if node.is_block() and node.key:
            if node.key.isdigit():
                scoped, state = frozenset({node.key}), int(node.key)
            else:
                scoped = scoped | {node.key}
        key = node.key
        if key == "transfer_state" and scoped:
            state_id = scalar_int(node)
            if state_id is not None:
                for tag in scoped:
                    entry(tag)[0].add(state_id)
        if (
            key == "add_core_of"
            and node.value is not None
            and state is not None
            and node.value not in scoped
        ):
            entry(node.value)[1].add(state)
        if key in {"release", "release_puppet", "puppet"} and node.value is not None:
            entry(node.value)[2].add(key)
        if key == "create_subject" and node.is_block():
            for child in node.children:
                if child.key in {"subject", "target"} and child.value is not None:
                    entry(child.value)[2].add("create_subject")
        for child in node.children:
            walk(child, scoped, state)

    walk(root, frozenset(), None)
    return found


class CountryPackageLayer(OobValidationLayer, ContextLayer, OobsLayer, CharactersLayer):
    """Country package completeness validation."""

    def _validate_countries(self, known_parties: set[str]) -> list[ValidationIssue]:
        """Check every country's history values and its variant unlocks."""

        errors: list[ValidationIssue] = []
        dynamic_tags = self._dynamic_country_tags()
        for country in list(self._countries.values()):
            errors.extend(
                validate_country(
                    country,
                    known_parties=known_parties,
                    has_localisation=self._has_loc,
                    leader_ideologies=self._recruited_leader_ideologies(country),
                    dynamic_tag=country.tag in dynamic_tags,
                )
            )
            errors.extend(self._validate_equipment_variant_unlocks(country))
        return errors

    def _recruited_leader_ideologies(self, country: Country) -> list[str] | None:
        """Ideologies of the recruited characters that can lead the country.

        ``None`` when a recruited character cannot be found, so the caller
        falls back to the one leader the country model knows.
        """

        recruited = country.recruited_characters
        if not recruited:
            return None
        ideologies: list[str] = []
        for character_id in recruited:
            try:
                character = self.get_character(character_id)
            except (KeyError, ValueError):
                return None
            ideologies.extend(
                role.ideology
                for role in self._all_character_roles(character)
                if isinstance(role, CountryLeaderRole) and role.ideology
            )
        return ideologies

    def _country_runtime_activation_evidence(
        self,
        tag: str,
    ) -> tuple[set[int], set[int], set[str], set[str]]:
        """Return runtime state transfers, cores, activators, and source labels."""

        transfers, cores, activators, sources = self._runtime_activation_index().get(
            tag, (frozenset(), frozenset(), frozenset(), frozenset())
        )
        return set(transfers), set(cores), set(activators), set(sources)

    def _runtime_activation_index(
        self,
    ) -> dict[str, tuple[frozenset[int], frozenset[int], frozenset[str], frozenset[str]]]:
        """The runtime activation evidence of every block key, read once per validate() run.

        The country package check asks for every country; walking all
        focus, event, decision and on-action effects once per country took
        most of a large mod's validation. One walk of each effect records,
        for every key it could be asked about, what that key's evidence
        would gain from it. Outside a run it is built on every call.
        """

        return self._run_cached("runtime_activation_index", self._build_runtime_activation_index)

    def _build_runtime_activation_index(
        self,
    ) -> dict[str, tuple[frozenset[int], frozenset[int], frozenset[str], frozenset[str]]]:
        scripts: list[tuple[str, str]] = []
        display_paths: dict[Path, str] = {}

        def add_script(label: str, body: str, path: Path | None) -> None:
            if not body.strip():
                return
            if path is not None and path not in display_paths:
                display_paths[path] = self._display_path(path)
            source = f"{display_paths[path]}:{label}" if path else label
            scripts.append((source, body))

        for tree in self._focus_trees.values():
            for focus in tree.focuses:
                add_script(
                    f"focus {focus.id} completion_reward",
                    focus.completion_reward,
                    tree.path,
                )
                add_script(
                    f"focus {focus.id} select_effect",
                    focus.select_effect,
                    tree.path,
                )
                add_script(
                    f"focus {focus.id} cancel_effect",
                    focus.cancel_effect,
                    tree.path,
                )
                add_script(
                    f"focus {focus.id} bypass_effect",
                    focus.bypass_effect,
                    tree.path,
                )
        for event in self._events.values():
            add_script(f"event {event.id} immediate", event.immediate, event.path)
            for index, option in enumerate(event.options):
                add_script(
                    f"event {event.id} option {index}",
                    option.effect,
                    event.path,
                )
        for decision in self._decisions.values():
            add_script(
                f"decision {decision.id} complete_effect",
                decision.complete_effect,
                decision.path,
            )
            add_script(
                f"decision {decision.id} remove_effect",
                decision.remove_effect,
                decision.path,
            )
            for effect_field in ("timeout_effect", "cancel_effect"):
                add_script(
                    f"decision {decision.id} {effect_field}",
                    getattr(decision, effect_field),
                    decision.path,
                )
        for occurrences in self._on_action_occurrences.values():
            for action in occurrences:
                add_script(
                    f"on_action {action.id} effect",
                    action.effect,
                    action.path,
                )

        transferred: dict[str, set[int]] = {}
        cored: dict[str, set[int]] = {}
        activated: dict[str, set[str]] = {}
        sources: dict[str, set[str]] = {}
        # Trees parsed for an earlier run are reused by exact body text. The
        # bodies of this run and the newest older ones are kept, so the cache
        # does not grow with every edit of a long session.
        parsed_before = self._runtime_activation_parse_cache
        parsed: dict[str, PdxNode | None] = {}
        for source, body in scripts:
            if body not in parsed:
                if body in parsed_before:
                    parsed[body] = parsed_before[body]
                else:
                    try:
                        parsed[body] = parse_pdx(body)
                    except ParseError:
                        # General script validation owns syntax diagnostics.
                        parsed[body] = None
            root = parsed[body]
            if root is None:
                continue
            # The walker only reads nodes. Exact body keys remain valid even
            # when effects change or an authoring transaction rolls back.
            found = _runtime_activation_of(root)
            # A script is a source of a key when it adds something new to
            # that key's evidence, in script order.
            for key, (states, cores, activators) in found.items():
                gained = False
                for kind, values in ((transferred, states), (cored, cores)):
                    known = kind.setdefault(key, set())
                    if not values <= known:
                        known |= values
                        gained = True
                known_activators = activated.setdefault(key, set())
                if not activators <= known_activators:
                    known_activators |= activators
                    gained = True
                if gained:
                    sources.setdefault(key, set()).add(source)
        self._runtime_activation_parse_cache = _keep_recent(parsed_before, parsed, floor=256)
        return {
            key: (
                frozenset(transferred.get(key, ())),
                frozenset(cored.get(key, ())),
                frozenset(activated.get(key, ())),
                frozenset(sources.get(key, ())),
            )
            for key in transferred.keys() | cored.keys() | activated.keys()
        }

    def _inherits_flag(self, relative: Path) -> bool:
        """Whether the game or a base mod brings the flag of this size.

        Either the file itself or, as the game ships it for most of its
        tags, one flag per ideology group (``<TAG>_fascism.tga`` ...).
        """

        if self.resolve_content_path(relative) is not None:
            return True
        return all(
            self.resolve_content_path(relative.with_name(f"{relative.stem}_{group}.tga"))
            is not None
            for group in STANDARD_IDEOLOGY_GROUPS
        )

    def validate_country_package(
        self,
        tag: str,
        *,
        minimum_land_provinces: int = 2,
        allowed_state_ids: Sequence[int] = (),
        check_geography: bool = True,
        lifecycle: Literal["auto", "starting", "runtime"] = "auto",
    ) -> CountryPackageReport:
        """Validate one complete country package with lifecycle awareness.

        ``auto`` treats a country owning scenario-start states as ``starting``.
        A country with no starting territory is ``runtime`` only when loaded
        focus, event, decision, or on-action effects provide activation
        evidence. Otherwise its lifecycle remains unresolved and validation
        fails with a targeted remediation.

        A complete report proves structural authoring completeness only. It
        does not prove that runtime popularity thresholds or other dynamic
        trigger arithmetic are achievable in play.

        Args:
            minimum_land_provinces: For the geography check: report cut-off
                land only from this many land provinces up.
            allowed_state_ids: States that may be cut off or enclosed on purpose.
            check_geography: Run the map checks (they need NumPy and Pillow).
            lifecycle: ``"starting"`` for a country present at scenario
                start, ``"runtime"`` for one released later, ``"auto"`` to
                decide from the files.

        Returns:
            The findings; ``report.complete`` says whether nothing is missing.

        Raises:
            NotFoundError: No one defines ``tag``.
            ValueError: ``tag`` is not a valid tag, or ``lifecycle`` is not
                one of the three values.
        """

        tag = self._require_known_country(tag)
        if lifecycle not in {"auto", "starting", "runtime"}:
            raise ValueError(
                "lifecycle must be 'auto', 'starting', or 'runtime'"
            )
        country = self.get_country(tag)
        findings: list[ValidationIssue] = []
        recruited = set(country.recruited_characters)
        roster = {
            character.id: character
            for character in self._characters.values()
            if character.country_tag == tag or character.id in recruited
        }
        for character_id in sorted(recruited):
            if character_id in roster:
                continue
            try:
                inherited = self.get_character(
                    character_id, include_vanilla=True, default=None
                )
            except ValueError:
                inherited = None
            if inherited is not None:
                roster[character_id] = inherited

        def issue(
            code: str,
            message: str,
            *,
            file_path: str | None = None,
            state_id: int | None = None,
            severity: str = "error",
        ) -> None:
            findings.append(
                ValidationIssue(
                    message=message,
                    severity=severity,
                    code=code,
                    country_tag=tag,
                    file_path=file_path,
                    state_id=state_id,
                )
            )

        flag_paths = (
            self.mod_root / "gfx" / "flags" / f"{tag}.tga",
            self.mod_root / "gfx" / "flags" / "medium" / f"{tag}.tga",
            self.mod_root / "gfx" / "flags" / "small" / f"{tag}.tga",
        )
        missing_flags = [
            path.relative_to(self.mod_root).as_posix()
            for path in flag_paths
            if not path.is_file()
            and path not in self._pending_asset_writes
            and not self._inherits_flag(path.relative_to(self.mod_root))
        ]
        if missing_flags:
            issue(
                "missing_country_flag",
                (
                    f"Country '{tag}' is missing required flag size(s): "
                    f"{', '.join(missing_flags)}. Import a source image with "
                    "import_flag_to_mod()."
                ),
            )

        requires_generated_names = False
        for reference in self._country_oob_references(country):
            try:
                if self.get_oob(reference.name).air_wings:
                    requires_generated_names = True
                    break
            except (KeyError, ValueError):
                continue
        if requires_generated_names:
            name_pool_tags = self._known_country_name_pool_tags()
            if tag not in name_pool_tags and "default" not in name_pool_tags:
                issue(
                    "missing_country_name_pool",
                    (
                        f"Country '{tag}' has no common/names entry. HOI4 will fail "
                        "to generate names for aces and other dynamic characters. "
                        "Call set_country_name_pool() with culturally appropriate "
                        "given names and surnames."
                    ),
                )

        undefined = sorted(recruited - set(roster))
        for character_id in undefined:
            issue(
                "undefined_recruited_character",
                (
                    f"Country '{tag}' recruits undefined character "
                    f"'{character_id}'. Create it or remove the recruitment entry."
                ),
            )

        for character in roster.values():
            if character.recruitment_expected is True and character.id not in recruited:
                issue(
                    "unrecruited_character",
                    (
                        f"Character '{character.id}' was created for immediate "
                        f"recruitment but is not recruited by country '{tag}'."
                    ),
                    file_path=str(character.path) if character.path else None,
                )

        recruited_characters = [
            character
            for character_id, character in roster.items()
            if character_id in recruited
        ]
        leader_ids = {
            character.id
            for character in recruited_characters
            if any(
                isinstance(role, CountryLeaderRole)
                for role in self._all_character_roles(character)
            )
        }
        if not leader_ids:
            issue(
                "missing_country_leader",
                (
                    f"Country '{tag}' has no recruited character with a "
                    "country_leader role."
                ),
                severity="warning",
            )

        advisor_ids = {
            character.id
            for character in recruited_characters
            if any(
                isinstance(role, AdvisorRole)
                and role.slot == "political_advisor"
                for role in self._all_character_roles(character)
            )
        }
        commander_ids = {
            character.id
            for character in recruited_characters
            if any(
                isinstance(role, ArmyCommanderRole)
                for role in self._all_character_roles(character)
            )
        }
        if len(advisor_ids) < 2:
            issue(
                "insufficient_political_advisors",
                (
                    f"Country '{tag}' has {len(advisor_ids)} recruited political "
                    "advisor(s); create and recruit at least 2."
                ),
                severity="warning",
            )
        if len(commander_ids) < 2:
            issue(
                "insufficient_military_commanders",
                (
                    f"Country '{tag}' has {len(commander_ids)} recruited army "
                    "commander(s); create and recruit at least 2."
                ),
                severity="warning",
            )

        sprite_textures = self._known_sprite_textures()
        visible_characters = [
            character
            for character in roster.values()
            if self._all_character_roles(character)
        ]
        for character in visible_characters:
            portraits = list(character.portraits)
            portraits.extend(
                portrait
                for instance in character.instances
                if instance.roles
                for portrait in instance.portraits
            )
            portrait_refs = {
                ref
                for portrait in portraits
                for ref in (portrait.large, portrait.small)
                if ref
            }
            roles = self._all_character_roles(character)
            # The game's own files use every channel for it.
            if any(isinstance(role, AdvisorRole) for role in roles) and not any(
                portrait.small for portrait in portraits
            ):
                issue(
                    "missing_character_small_portrait",
                    (
                        f"Advisor character '{character.id}' has no small portrait. "
                        "Advisor cards require a small sprite on one channel "
                        "(portraits.civilian.small, portraits.army.small or "
                        "portraits.navy.small) that an interface/*.gfx file declares."
                    ),
                    file_path=str(character.path) if character.path else None,
                )
            if not portrait_refs:
                issue(
                    "missing_character_portrait",
                    (
                        f"Visible character '{character.id}' has no portrait. "
                        "Import one and declare its sprite with write_portrait_gfx()."
                    ),
                    file_path=str(character.path) if character.path else None,
                )
            for portrait_ref in sorted(portrait_refs):
                texture = sprite_textures.get(portrait_ref)
                if texture is not None:
                    if not self._texture_exists(texture):
                        issue(
                            "missing_character_portrait_texture",
                            (
                                f"Character '{character.id}' portrait sprite "
                                f"'{portrait_ref}' points to missing texture '{texture}'."
                            ),
                            file_path=str(character.path) if character.path else None,
                        )
                    continue
                if _is_portrait_texture_path(portrait_ref):
                    normalized_texture = portrait_ref.strip().replace("\\", "/").lstrip("/")
                    try:
                        exists = self._texture_exists(normalized_texture)
                    except ValueError:
                        exists = False
                    if not exists:
                        issue(
                            "missing_character_portrait_texture",
                            (
                                f"Character '{character.id}' portrait points to "
                                f"missing texture '{normalized_texture}'."
                            ),
                            file_path=str(character.path) if character.path else None,
                        )
                    continue
                issue(
                    "missing_character_portrait_gfx",
                    (
                        f"Character '{character.id}' portrait sprite "
                        f"'{portrait_ref}' has no interface/*.gfx declaration."
                    ),
                    file_path=str(character.path) if character.path else None,
                )
            # A character loaded from a file may be named by ``name = KEY``,
            # a key of the game or a base mod. The SDK writes the name as text
            # and the key under the character's id, so the id always counts.
            name_key = character.name if _KEY_LIKE_RE.fullmatch(character.name) else ""
            name_keys = list(dict.fromkeys(key for key in (name_key, character.id) if key))
            if not any(self._has_loc(key) for key in name_keys):
                issue(
                    "missing_character_localization",
                    (
                        f"Character '{character.id}' is missing name localization "
                        f"(looked for {' or '.join(repr(key) for key in name_keys)})."
                    ),
                    file_path=str(character.path) if character.path else None,
                )

        owned_states = [
            state for state in self._effective_states() if state.owner == tag
        ]
        owned_by_id = {state.id: state for state in owned_states}
        (
            runtime_state_ids,
            runtime_core_ids,
            runtime_activators,
            activation_sources,
        ) = self._country_runtime_activation_evidence(tag)
        resolved_lifecycle: str = lifecycle
        if lifecycle == "auto":
            if owned_states:
                resolved_lifecycle = "starting"
            elif runtime_state_ids or runtime_activators:
                resolved_lifecycle = "runtime"
            else:
                resolved_lifecycle = "unresolved"

        if resolved_lifecycle == "unresolved" or (
            resolved_lifecycle == "runtime"
            and not runtime_state_ids
            and not runtime_activators
        ):
            issue(
                "missing_country_activation",
                (
                    f"Country '{tag}' owns no scenario-start states and has no "
                    "runtime activation path. Assign starting territory and an "
                    "OOB, or add a focus/event/decision/on-action release path "
                    "that gives the country territory."
                ),
            )
        elif resolved_lifecycle == "runtime" and runtime_state_ids:
            if country.capital not in runtime_state_ids:
                issue(
                    "runtime_capital_not_assigned",
                    (
                        f"Runtime-created country '{tag}' receives states "
                        f"{sorted(runtime_state_ids)}, but not its declared "
                        f"capital state {country.capital}."
                    ),
                    state_id=country.capital,
                )
            elif (
                country.capital in runtime_state_ids
                and country.capital not in runtime_core_ids
            ):
                issue(
                    "runtime_capital_not_cored",
                    (
                        f"Runtime-created country '{tag}' receives capital state "
                        f"{country.capital}, but no runtime add_core_of = {tag} "
                        "was found for that state."
                    ),
                    state_id=country.capital,
                )

        matching_oobs = [
            oob
            for oob in self._oobs.values()
            if oob.country_tag == tag and oob.kind == "land"
        ]
        land_references = [
            reference
            for reference in self._country_oob_references(country)
            if reference.kind == "land"
        ]
        package_oob: OrderOfBattle | None = None
        if resolved_lifecycle == "starting":
            if land_references:
                try:
                    package_oob = self.get_oob(land_references[0].name)
                except KeyError:
                    issue(
                        "missing_oob_reference",
                        (
                            f"Country '{tag}' references missing OOB "
                            f"'{land_references[0].name}'."
                        ),
                    )
            elif len(matching_oobs) == 1:
                # Some scenarios deliberately load their sole tag-prefixed OOB
                # from an on-action rather than the country-history ``oob`` key.
                package_oob = matching_oobs[0]
            else:
                issue(
                    "missing_land_oob",
                    (
                        f"Starting country '{tag}' has no unambiguous land OOB. "
                        "Use create_oob(..., assign=True), or explicitly load one "
                        "tag-owned OOB from scenario script."
                    ),
                    severity="warning",
                )
        if package_oob is not None:
            if not package_oob.templates or not package_oob.divisions:
                issue(
                    "empty_land_oob",
                    (
                        f"Country '{tag}' OOB '{package_oob.name}' must contain at "
                        "least one land template and one starting division."
                    ),
                    file_path=(
                        str(package_oob.path)
                        if package_oob.path
                        else None
                    ),
                )
            findings.extend(
                self._validate_oob_context(
                    package_oob,
                    tag,
                    land_references[0] if land_references else None,
                    structure=True,
                )
            )

        capital = owned_by_id.get(country.capital)
        if resolved_lifecycle == "starting":
            if not owned_states:
                issue(
                    "no_owned_territory",
                    (
                        f"Starting country '{tag}' owns no states. Assign "
                        "scenario-start territory before treating the package "
                        "as complete."
                    ),
                )
            if capital is None:
                issue(
                    "capital_not_owned",
                    (
                        f"Starting country '{tag}' capital state "
                        f"{country.capital} is not owned by {tag}."
                    ),
                    state_id=country.capital,
                )
            elif tag not in capital.cores:
                issue(
                    "capital_not_cored",
                    (
                        f"Starting country '{tag}' capital state "
                        f"{country.capital} is not cored by {tag}."
                    ),
                    state_id=country.capital,
                    severity="warning",
                )

        if (
            resolved_lifecycle == "starting"
            and check_geography
            and capital is not None
        ):
            try:
                components = self.find_disconnected_states(
                    tag,
                    minimum_land_provinces=minimum_land_provinces,
                    allowed_state_ids=allowed_state_ids,
                )
            except (FileNotFoundError, RuntimeError):
                # Topology is intentionally optional; callers who require it
                # can invoke find_disconnected_states() directly.
                components = ()
            for component in components:
                issue(
                    "disconnected_country_territory",
                    (
                        f"Country '{tag}' owns a component disconnected from "
                        f"capital state {country.capital}: states "
                        f"{list(component.state_ids)}, "
                        f"{component.land_province_count} land province(s). "
                        "Fix the border or pass allowed_state_ids for a deliberate "
                        "island/overseas component."
                    ),
                    state_id=component.state_ids[0],
                    severity="warning",
                )
            try:
                enclosed = self.find_enclosed_foreign_states(
                    tag,
                    allowed_state_ids=allowed_state_ids,
                )
            except (FileNotFoundError, RuntimeError):
                enclosed = ()
            for component in enclosed:
                issue(
                    "enclosed_foreign_territory",
                    (
                        f"Country '{tag}' completely encloses foreign states "
                        f"{list(component.state_ids)} containing "
                        f"{component.land_province_count} land province(s). "
                        "This often means a state was missed during a border "
                        "transfer; fix it or explicitly allow the state."
                    ),
                    state_id=component.state_ids[0],
                    severity="warning",
                )

        return CountryPackageReport(
            tag=tag,
            findings=tuple(findings),
            lifecycle=resolved_lifecycle,
            advisor_count=len(advisor_ids),
            commander_count=len(commander_ids),
            character_count=len(roster),
            owned_state_count=len(owned_states),
            runtime_state_ids=tuple(sorted(runtime_state_ids)),
            activation_sources=tuple(sorted(activation_sources)),
        )
