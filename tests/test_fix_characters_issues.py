"""Regression tests for the characters subsystem issue batch.

Covers issues:
#101, #141, #146, #147, #174, #185, #201, #237, #238, #262, #268, #269,
#290, #308, #323, #324, #372, #378, #379.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from hoi4 import (
    AdvisorRole,
    Character,
    CharacterInstance,
    CharacterPortrait,
    CountryLeaderRole,
    Mod,
)
from hoi4.characters import (
    load_characters_file,
    serialize_character,
    serialize_characters_file,
)
from hoi4.errors import NotFoundError
from hoi4.syntax import parse
from hoi4.validation import character_ids_in


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ── #101 / #185 / #269: Character updates preserve localization ───────────


def test_101_update_character_portraits_preserves_existing_localization(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    _write(
        mod_root,
        "common/characters/ABC.txt",
        "characters = {\n"
        "\tABC_hero = {\n"
        "\t\tname = ABC_hero\n"
        "\t\tportraits = {\n"
        "\t\t\tcivilian = { large = GFX_old_portrait }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    original_loc = (
        "\ufeffl_english:\n"
        ' ABC_hero:0 "General Hero"\n'
        ' ABC_hero_desc:0 "Veteran field commander."\n'
    )
    loc_path = _write(
        mod_root,
        "localisation/english/ABC_characters_l_english.yml",
        original_loc,
    )

    mod = Mod(mod_root)
    mod.update_character(
        "ABC_hero",
        portraits=[CharacterPortrait(channel="civilian", large="GFX_new_portrait")],
    )

    assert mod.get_loc("ABC_hero") == "General Hero"
    assert mod.get_loc("ABC_hero_desc") == "Veteran field commander."
    result = mod.save(require_changes=True)
    assert loc_path not in result.written_files
    assert loc_path.read_text(encoding="utf-8") == original_loc


def test_101_update_character_portraits_on_inherited_character_preserves_game_loc(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    _write(
        game_root,
        "common/characters/GER.txt",
        "characters = {\n"
        "\tGER_rommel = {\n"
        "\t\tname = GER_rommel\n"
        "\t\tportraits = {\n"
        "\t\t\tcivilian = { large = GFX_old_rommel }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    _write(
        game_root,
        "localisation/english/characters_l_english.yml",
        "\ufeffl_english:\n"
        ' GER_rommel:0 "Erwin Rommel"\n'
        ' GER_rommel_desc:0 "The Desert Fox."\n',
    )
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    mod = Mod(mod_root, hoi4_install=game_root)
    mod.update_character(
        "GER_rommel",
        portraits=[CharacterPortrait(channel="civilian", large="GFX_new_rommel")],
    )

    assert mod.get_loc("GER_rommel") == "Erwin Rommel"
    assert mod.get_loc("GER_rommel_desc") == "The Desert Fox."
    result = mod.save(require_changes=True)
    assert not any(path.suffix == ".yml" for path in result.written_files)


def test_101_update_character_name_preserves_custom_description_and_existing_key(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    _write(mod_root, "common/country_tags/00_countries.txt", 'ABC = "countries/ABC.txt"\n')
    _write(mod_root, "common/countries/ABC.txt", "color = { 10 20 30 }\n")
    _write(mod_root, "history/countries/ABC - ABC.txt", "capital = 1\n")
    _write(
        mod_root,
        "common/characters/ABC.txt",
        "characters = {\n"
        "\tABC_hero = {\n"
        '\t\tname = "Original Name"\n'
        "\t}\n"
        "}\n",
    )
    _write(
        mod_root,
        "localisation/english/ABC_characters_l_english.yml",
        "\ufeffl_english:\n"
        ' ABC_hero:0 "Original Name"\n'
        ' ABC_hero_desc:0 "Detailed biography."\n'
        ' ABC_hero_alt_key:0 "Field Marshal Hero"\n',
    )

    mod = Mod(mod_root)
    mod.update_character("ABC_hero", name="Updated Name")
    assert mod.get_loc("ABC_hero") == "Updated Name"
    assert mod.get_loc("ABC_hero_desc") == "Detailed biography."

    # Setting name to an already-localized key must not overwrite localized text with the raw key.
    mod.update_character("ABC_hero", name="ABC_hero_alt_key")
    assert mod.get_loc("ABC_hero") == "Updated Name"
    assert mod.get_loc("ABC_hero_alt_key") == "Field Marshal Hero"
    assert mod.get_loc("ABC_hero_desc") == "Detailed biography."


def test_185_portrait_update_keeps_staged_authored_description(tmp_path: Path) -> None:
    root = tmp_path / "mod"
    _write(
        root,
        "common/characters/ABC_characters.txt",
        "characters = {\n"
        "\tABC_leader_1 = {\n"
        '\t\tname = "Ada Beispiel"\n'
        "\t\tcountry_leader = {\n"
        "\t\t\tideology = conservatism\n"
        "\t\t\tdesc = ABC_leader_1_desc\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    bio = "Ada Beispiel led the republic through two decades of reform."
    loc = _write(
        root,
        "localisation/english/ABC_l_english.yml",
        f'\ufeffl_english:\n ABC_leader_1:0 "Ada Beispiel"\n ABC_leader_1_desc:0 "{bio}"\n',
    )

    mod = Mod(root)
    mod.set_loc("ABC_leader_1_desc", "A rewritten biography staged before the update.")
    mod.update_character("ABC_leader_1", portraits=[])

    assert mod.get_loc("ABC_leader_1_desc") == "A rewritten biography staged before the update."
    mod.save(require_changes=True)
    assert "A rewritten biography staged before the update." in loc.read_text(encoding="utf-8")

    reloaded = Mod(root)
    assert reloaded.get_loc("ABC_leader_1_desc") == "A rewritten biography staged before the update."
    assert bio not in loc.read_text(encoding="utf-8")


def test_269_portrait_update_keeps_handwritten_name_and_description_loc(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "common/characters/AAA_characters.txt",
        "characters = {\n"
        "\tAAA_probe = {\n"
        '\t\tname = "Probe"\n'
        "\t\tportraits = { civilian = { large = GFX_portrait_AAA_probe } }\n"
        "\t}\n"
        "}\n",
    )
    _write(
        tmp_path,
        "localisation/english/AAA_characters_l_english.yml",
        "l_english:\n"
        ' AAA_probe:0 "The Great Probe"\n'
        ' AAA_probe_desc:0 "A handwritten biography."\n',
    )
    mod = Mod(tmp_path)
    mod.update_character(
        "AAA_probe",
        portraits=[
            CharacterPortrait(channel="civilian", large="GFX_portrait_AAA_probe_new")
        ],
    )
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.get_loc("AAA_probe") == "The Great Probe"
    assert reloaded.get_loc("AAA_probe_desc") == "A handwritten biography."


def test_269_inherited_key_named_character_portrait_edit_writes_no_mod_loc(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    _write(
        game,
        "common/characters/AAA.txt",
        "characters = {\n"
        "\tAAA_x = {\n"
        "\t\tname = AAA_x_name\n"
        "\t\tportraits = { civilian = { large = GFX_old } }\n"
        "\t}\n"
        "}\n",
    )
    _write(
        game,
        "localisation/english/AAA_l_english.yml",
        "\ufeffl_english:\n"
        ' AAA_x_name:0 "Adolf Fake"\n'
        ' AAA_x_desc:0 "A real biography."\n',
    )
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    mod = Mod(mod_root, hoi4_install=game)
    mod.update_character(
        "AAA_x",
        portraits=[CharacterPortrait(channel="civilian", large="GFX_new")],
    )
    result = mod.save(require_changes=True)
    assert not any(path.suffix == ".yml" for path in result.written_files)
    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.get_loc("AAA_x_name") == "Adolf Fake"
    assert reloaded.get_loc("AAA_x_desc") == "A real biography."
    assert reloaded.get_loc("AAA_x", default=None) is None


# ── #141 / #262: create_character(overwrite=True, path=...) ─────────────


def test_141_overwriting_character_at_another_path_removes_old_definition(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abcland", capital=1)
    mod.create_character(
        "ABC",
        Character(id="ABC_envoy", name="First"),
        path="common/characters/ABC_characters.txt",
    )
    mod.save(require_changes=True)
    old_file = tmp_path / "common/characters/ABC_characters.txt"
    assert "ABC_envoy = {" in old_file.read_text(encoding="utf-8")

    reloaded = Mod(tmp_path)
    reloaded.create_character(
        "ABC",
        Character(id="ABC_envoy", name="Second"),
        overwrite=True,
        path="common/characters/ABC_moved.txt",
    )
    result = reloaded.save(require_changes=True)
    assert tmp_path / "common/characters/ABC_moved.txt" in result.written_files

    fresh = Mod(tmp_path)
    assert fresh.get_character("ABC_envoy").name == "Second"
    assert "ABC_envoy = {" not in old_file.read_text(encoding="utf-8")
    assert not any(
        issue.code == "duplicate_character_id" for issue in fresh.validate(stage="build")
    )


def test_262_create_character_overwrite_to_another_file_has_no_duplicates(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_character(
        "TST",
        Character(id="TST_hero", name="Old Name"),
        recruit=False,
        path="common/characters/a_file.txt",
    )
    mod.save(require_changes=True)

    mod = Mod(tmp_path)
    mod.create_character(
        "TST",
        Character(id="TST_hero", name="New Name"),
        recruit=False,
        overwrite=True,
        path="common/characters/b_file.txt",
    )
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    duplicates = [
        diagnostic
        for diagnostic in reloaded.load_diagnostics
        if diagnostic.error_type == "DuplicateIdentifierError"
        and "TST_hero" in diagnostic.message
    ]
    assert duplicates == []
    assert reloaded.get_character("TST_hero", include_vanilla=False).name == "New Name"


def test_141_262_moving_character_into_populated_file_preserves_existing_characters(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_character(
        "TST",
        Character(id="TST_hero", name="Hero V1"),
        recruit=False,
        path="common/characters/a_file.txt",
    )
    mod.create_character(
        "TST",
        Character(id="TST_other", name="Other"),
        recruit=False,
        path="common/characters/b_file.txt",
    )
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    reloaded.create_character(
        "TST",
        Character(id="TST_hero", name="Hero V2"),
        recruit=False,
        overwrite=True,
        path="common/characters/b_file.txt",
    )
    reloaded.save(require_changes=True)

    fresh = Mod(tmp_path)
    assert fresh.load_diagnostics == ()
    assert fresh.list_characters() == ["TST_hero", "TST_other"]
    assert fresh.get_character("TST_hero").name == "Hero V2"
    assert fresh.get_character("TST_other").name == "Other"


def test_141_262_moving_unsaved_character_leaves_no_ghost_old_file(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_character(
        "TST",
        Character(id="TST_hero", name="V1"),
        recruit=False,
        path="common/characters/unsaved_old.txt",
    )
    mod.create_character(
        "TST",
        Character(id="TST_hero", name="V2"),
        recruit=False,
        overwrite=True,
        path="common/characters/final.txt",
    )
    mod.save(require_changes=True)

    assert not (tmp_path / "common/characters/unsaved_old.txt").exists()
    assert (tmp_path / "common/characters/final.txt").is_file()
    assert Mod(tmp_path).get_character("TST_hero").name == "V2"


# ── #146 / #147 / #237 / #308 / #372: Deleting a country leader ─────────


def test_146_deleting_saved_country_leader_removes_recruitment(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Testland")
    mod.save()

    history = tmp_path / "history/countries/ABC - Testland.txt"
    assert "recruit_character = ABC_leader_1" in history.read_text(encoding="utf-8")

    fresh = Mod(tmp_path)
    assert fresh.get_country("ABC").leader is not None
    assert "ABC_leader_1" in fresh.get_country("ABC").recruited_characters

    fresh.delete_character("ABC_leader_1")
    fresh.save()

    assert "ABC_leader_1" not in fresh.list_characters("ABC")
    assert "recruit_character = ABC_leader_1" not in history.read_text(encoding="utf-8")

    reloaded = Mod(tmp_path)
    assert "ABC_leader_1" not in reloaded.get_country("ABC").recruited_characters
    codes = {issue.code for issue in reloaded.validate_country_package("ABC").errors}
    assert "undefined_recruited_character" not in codes


def test_147_237_deleting_unsaved_country_leader_removes_recruitment(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path / "mod")
    mod.create_country("TST", "Test Realm")
    leader = mod.get_country("TST").leader
    assert leader is not None and leader.character_id == "TST_leader_1"

    mod.delete_character("TST_leader_1")
    assert mod.get_character("TST_leader_1", default=None) is None
    result = mod.save(require_changes=True)

    history = next(
        path
        for path in result.written_files
        if path.name.startswith("TST - ") and path.parent.name == "countries"
    )
    assert "recruit_character = TST_leader_1" not in history.read_text(encoding="utf-8")

    reloaded = Mod(tmp_path / "mod")
    country = reloaded.get_country("TST")
    assert "TST_leader_1" not in country.recruited_characters
    assert country.leader is None or country.leader.character_id != "TST_leader_1"
    assert not any(
        issue.code == "undefined_recruited_character" for issue in reloaded.validate()
    )


def test_308_delete_saved_leader_keeps_other_recruited_characters(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testia", leader_name="Alice")
    mod.create_character(
        "TST",
        Character(
            id="TST_advisor",
            name="Bob",
            roles=[AdvisorRole(slot="political_advisor")],
        ),
    )
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    reloaded.delete_character("TST_leader_1")
    reloaded.save(require_changes=True)

    history = (tmp_path / "history/countries/TST - Testia.txt").read_text(encoding="utf-8")
    assert "TST_leader_1" not in history
    assert "TST_advisor" in history

    final = Mod(tmp_path)
    assert final.get_country("TST").recruited_characters == ["TST_advisor"]
    assert not any(
        issue.code in {"undefined_recruited_character", "unknown_character"}
        for issue in final.validate(stage="build")
    )


def test_372_replace_deleted_leader_character_does_not_keep_old_recruitment(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    mod = Mod(mod_root)
    mod.create_country("TST", "Testland", leader_name="Old Leader")
    mod.save(require_changes=True)

    mod.delete_character("TST_leader_1")
    mod.create_character(
        "TST",
        Character(
            id="TST_new_leader",
            name="New Leader",
            portraits=[CharacterPortrait(channel="civilian", large="GFX_portrait_TST_new")],
            roles=[CountryLeaderRole(ideology="liberalism")],
        ),
        recruit=True,
    )
    mod.save(require_changes=True)

    reloaded = Mod(mod_root)
    assert reloaded.get_country("TST").recruited_characters == ["TST_new_leader"]
    assert [
        issue for issue in reloaded.validate() if issue.code == "undefined_recruited_character"
    ] == []


# ── #174: Invalid portrait channels rejected cleanly ────────────────────


def test_174_invalid_portrait_channel_rejected_on_construction_and_mutation(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match=r"civilian.*army.*navy"):
        CharacterPortrait(
            channel="Army",  # type: ignore[arg-type]
            large="GFX_portrait_GER_test_leader",
        )

    mod = Mod(tmp_path)
    mod.create_character(
        "GER",
        Character(
            id="GER_existing",
            name="Existing",
            instances=[CharacterInstance(name="Young")],
        ),
        recruit=False,
    )
    mod.save(require_changes=True)

    # Mutating a valid CharacterPortrait after construction must still be rejected before staging.
    bad_portrait = CharacterPortrait(channel="army", large="GFX_bad")
    bad_portrait.channel = "naval"  # type: ignore[assignment]

    with pytest.raises(ValueError, match=r"civilian.*army.*navy"):
        mod.create_character(
            "GER",
            Character(id="GER_new", name="New", portraits=[bad_portrait]),
            recruit=False,
        )
    assert mod.get_character("GER_new", default=None) is None
    assert mod.preview() == ""

    with pytest.raises(ValueError, match=r"civilian.*army.*navy"):
        mod.update_character("GER_existing", portraits=[bad_portrait])
    assert mod.preview() == ""

    with pytest.raises(ValueError, match=r"civilian.*army.*navy"):
        mod.add_character_instance(
            "GER_existing", CharacterInstance(portraits=[bad_portrait])
        )
    assert mod.preview() == ""

    with pytest.raises(ValueError, match=r"civilian.*army.*navy"):
        mod.update_character_instance("GER_existing", 0, portraits=[bad_portrait])
    assert mod.preview() == ""


# ── #201: add_character_role() preserves copied roles ───────────────────


def test_201_copying_loaded_role_to_another_and_same_character_saves_it(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path,
        "common/characters/ABC.txt",
        "characters = {\n"
        "\tABC_bob = {\n"
        "\t\tname = ABC_BOB\n"
        "\t\tadvisor = {\n"
        "\t\t\tslot = political_advisor\n"
        "\t\t\tidea_token = ABC_bob_idea\n"
        "\t\t\ttraits = { silent_workhorse }\n"
        "\t\t\tcost = 100\n"
        "\t\t\tcan_be_fired = no\n"
        "\t\t}\n"
        "\t}\n"
        "\tABC_alice = {\n"
        "\t\tname = ABC_ALICE\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)

    source_role = mod.get_character("ABC_bob").roles[0]
    mod.add_character_role("ABC_alice", source_role)
    mod.add_character_role("ABC_bob", source_role)
    mod.update_character_role("ABC_bob", "advisor", occurrence=1, cost=250)

    mod.save(require_changes=True)
    rendered = path.read_text(encoding="utf-8")
    assert not parse(rendered).problems
    reloaded = {character.id: character for character in load_characters_file(path)}

    assert len(reloaded["ABC_alice"].roles) == 1
    alice_role = reloaded["ABC_alice"].roles[0]
    assert isinstance(alice_role, AdvisorRole)
    assert alice_role.slot == "political_advisor"
    assert alice_role.cost == 100
    assert "can_be_fired = no" in alice_role.raw_block

    assert len(reloaded["ABC_bob"].roles) == 2
    bob_costs = sorted(
        role.cost for role in reloaded["ABC_bob"].roles if isinstance(role, AdvisorRole)
    )
    assert bob_costs == [100, 250]


# ── #238: update_country(leader_...) keeps prior update_character rename ─


def test_238_renamed_leader_character_survives_update_country_leader_edit(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "common/country_tags/t.txt", 'TST = "countries/Test.txt"\n')
    _write(tmp_path, "common/countries/Test.txt", "color = { 1 2 3 }\n")
    _write(
        tmp_path,
        "common/characters/TST_characters.txt",
        "characters = {\n"
        '\tTST_leader = { name = "Bob" country_leader = { ideology = liberalism } }\n'
        "}\n",
    )
    _write(
        tmp_path,
        "history/countries/TST - Test.txt",
        "capital = 1\n"
        "recruit_character = TST_leader\n"
        "set_politics = { ruling_party = democratic elections_allowed = yes }\n",
    )

    mod = Mod(tmp_path)
    # Transaction dry-run must revert the synced country leader facade on exit.
    with mod.transaction():
        mod.update_character("TST_leader", name="Trial")
        assert mod.get_country("TST").leader is not None
        assert mod.get_country("TST").leader.name == "Trial"
    assert mod.get_country("TST").leader is not None
    assert mod.get_country("TST").leader.name == "Bob"

    mod.update_character("TST_leader", name="Alice")
    assert mod.get_character("TST_leader").name == "Alice"

    mod.update_country("TST", leader_ideology="liberalism")
    assert mod.get_character("TST_leader").name == "Alice"
    assert mod.get_loc("TST_leader") == "Alice"

    mod.save(require_changes=True)
    fresh = Mod(tmp_path)
    assert fresh.get_character("TST_leader").name == "Alice"
    leader = fresh.get_country("TST").leader
    assert leader is not None
    assert leader.name == "Alice"
    assert fresh.get_loc("TST_leader") == "Alice"


# ── #268: Unprefixed recruited character keeps country_tag across reload ─


def test_268_unprefixed_recruited_character_keeps_tag_and_unrecruits_on_delete(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "common/country_tags/00_countries.txt", 'TST = "countries/TST.txt"\n')
    _write(tmp_path, "common/countries/TST.txt", "color = { 10 20 30 }\n")

    mod = Mod(tmp_path)
    mod.create_character(
        "TST",
        Character(
            id="bob",
            name="Bob",
            portraits=[CharacterPortrait(large="GFX_portrait_TST_bob")],
            roles=[CountryLeaderRole()],
        ),
        path="common/characters/00_custom.txt",
    )
    assert "bob" in mod.list_characters("TST")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.get_character("bob").country_tag == "TST"
    assert "bob" in reloaded.list_characters("TST")

    history = tmp_path / "history/countries/TST - TST.txt"
    assert "recruit_character = bob" in history.read_text(encoding="utf-8")

    reloaded_for_delete = Mod(tmp_path)
    reloaded_for_delete.delete_character("bob")
    reloaded_for_delete.save(require_changes=True)

    assert "recruit_character = bob" not in history.read_text(encoding="utf-8")
    codes = {issue.code for issue in reloaded_for_delete.validate(stage="build")}
    assert "character_ref" not in codes


# ── #323: add_character_instance() keeps copied roles ───────────────────


def test_323_copied_instance_keeps_its_roles_and_unknown_keys(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "common/characters/ABC_characters.txt",
        "characters = {\n"
        "\tABC_hero = {\n"
        '\t\tname = "ABC Hero"\n'
        "\t\tportraits = {\n"
        "\t\t\tcivilian = { large = GFX_portrait_ABC_hero }\n"
        "\t\t}\n"
        "\t\tinstance = {\n"
        "\t\t\tgender = female\n"
        '\t\t\tname = "ABC Hero (young)"\n'
        "\t\t\tadvisor = {\n"
        "\t\t\t\tslot = political_advisor\n"
        "\t\t\t\tidea_token = ABC_hero_idea\n"
        "\t\t\t\tallowed = { original_tag = ABC }\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    original = mod.get_character("ABC_hero").instances[0]

    added = mod.add_character_instance("ABC_hero", original)
    added.allowed = 'has_dlc = "Man the Guns"'
    assert [
        role.idea_token for role in added.roles if isinstance(role, AdvisorRole)
    ] == ["ABC_hero_idea"]

    mod.save(require_changes=True)
    rendered = path.read_text(encoding="utf-8")
    assert not parse(rendered).problems
    assert rendered.count("advisor = {") == 2, rendered
    assert rendered.count("gender = female") == 2, rendered

    loaded = Mod(tmp_path).get_character("ABC_hero")
    assert len(loaded.instances) == 2
    for instance in loaded.instances:
        assert [
            role.idea_token for role in instance.roles if isinstance(role, AdvisorRole)
        ] == ["ABC_hero_idea"]


# ── #324: create_character() from a loaded copy writes updated fields ───


def test_324_create_character_from_loaded_copy_writes_its_fields(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "common/characters/ABC_characters.txt",
        "characters = {\n"
        "\tABC_hero = {\n"
        '\t\tname = "ABC Hero"\n'
        "\t\tadvisor = {\n"
        "\t\t\tslot = political_advisor\n"
        "\t\t\tidea_token = ABC_hero_idea\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    template = mod.get_character("ABC_hero")
    clone = dataclasses.replace(template, id="XYZ_hero", name="XYZ Hero")
    created = mod.create_character("XYZ", clone, recruit=False)
    assert created.name == "XYZ Hero"

    mod.save(require_changes=True)

    target = tmp_path / "common/characters/XYZ_characters.txt"
    rendered = target.read_text(encoding="utf-8")
    assert not parse(rendered).problems
    assert 'name = "XYZ Hero"' in rendered, rendered
    assert 'name = "ABC Hero"' not in rendered, rendered
    assert "\t\t\t\tadvisor = {" not in rendered, rendered

    reloaded = Mod(tmp_path).get_character("XYZ_hero")
    assert reloaded.name == "XYZ Hero"
    assert len(reloaded.roles) == 1
    assert isinstance(reloaded.roles[0], AdvisorRole)
    assert reloaded.roles[0].idea_token == "ABC_hero_idea"


# ── #378: Rejected add_character_role() does not persist override ───────


def test_378_rejected_add_character_role_does_not_persist_override_on_save(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    _write(game_root, "common/country_tags/00_countries.txt", 'VAN = "countries/Vanilla.txt"\n')
    _write(game_root, "common/countries/Vanilla.txt", "color = { 10 20 30 }\n")
    _write(
        game_root,
        "history/countries/VAN - Vanilla.txt",
        "capital = 1\nrecruit_character = VAN_guy\n",
    )
    _write(
        game_root,
        "history/states/1-State.txt",
        'state = {\n\tid = 1\n\tname = "STATE_1"\n\tprovinces = { 1 }\n\thistory = { owner = VAN }\n}\n',
    )
    _write(
        game_root,
        "common/characters/VAN.txt",
        'characters = {\n\tVAN_guy = {\n\t\tname = "Guy"\n\t\tadvisor = { slot = political_advisor idea_token = van_adv }\n\t}\n}\n',
    )
    mod_root = tmp_path / "mod"

    mod = Mod(mod_root, hoi4_install=game_root)
    with pytest.raises(NotFoundError):
        mod.add_character_role(
            "VAN_guy",
            AdvisorRole(slot="army_chief"),
            instance_occurrence=99,
        )

    mod.create_character(
        "VAN",
        Character(id="MOD_new_char", name="New Char"),
        recruit=False,
    )
    result = mod.save(require_changes=True)

    override_path = mod_root / "common/characters/VAN.txt"
    assert not override_path.exists()
    assert override_path not in result.written_files
    assert mod.get_character("VAN_guy").path == game_root / "common/characters/VAN.txt"


# ── #379: Multiple characters = { } blocks in one file ──────────────────


MULTI_BLOCK_SOURCE = (
    "# header comment\r\n"
    "characters = {\r\n"
    "\tGER_first = {\r\n"
    '\t\tname = "First"\r\n'
    "\t\tunknown_first = yes # keep\r\n"
    "\t}\r\n"
    "}\r\n"
    "\r\n"
    "# between blocks\r\n"
    "characters = {\r\n"
    "\tGER_second = {\r\n"
    '\t\tname = "Second"\r\n'
    "\t\tunknown_second = yes\r\n"
    "\t}\r\n"
    "}\r\n"
)


def test_379_loader_and_serializer_handle_multiple_characters_blocks(
    tmp_path: Path,
) -> None:
    root = tmp_path / "mod"
    path = root / "common/characters/GER_characters.txt"
    path.parent.mkdir(parents=True)
    original_bytes = b"\xef\xbb\xbf" + MULTI_BLOCK_SOURCE.encode("utf-8")
    path.write_bytes(original_bytes)

    # Loader agrees with validation scanner on every block.
    loaded = load_characters_file(path)
    assert set(character_ids_in(MULTI_BLOCK_SOURCE)) == {"GER_first", "GER_second"}
    assert [character.id for character in loaded] == ["GER_first", "GER_second"]

    # Serializer invariant 1: unchanged input serializes byte-for-byte identically.
    assert serialize_characters_file(loaded, MULTI_BLOCK_SOURCE) == MULTI_BLOCK_SOURCE

    # Mod lookup sees characters from every block.
    mod = Mod(root)
    assert mod.list_characters() == ["GER_first", "GER_second"]
    assert mod.get_character("GER_second").name == "Second"

    # Serializer invariants 2-4: one-field edit in block 2 changes only that value,
    # preserves BOM, CRLF, comments, unknown keys, and parses/validates cleanly.
    mod.update_character("GER_second", name="Second Updated")
    mod.save(require_changes=True)

    saved_bytes = path.read_bytes()
    assert saved_bytes.startswith(b"\xef\xbb\xbf")
    saved_text = saved_bytes.decode("utf-8-sig")
    assert saved_text == MULTI_BLOCK_SOURCE.replace('"Second"', '"Second Updated"')
    assert not parse(saved_text).problems
    assert not any(issue.severity == "error" for issue in Mod(root).validate(stage="build"))

    # Deleting from block 2 and adding a new character keeps block 1 untouched.
    mod2 = Mod(root)
    mod2.delete_character("GER_second", remove_recruitment=False)
    mod2.create_character(
        "GER",
        Character(id="GER_third", name="Third"),
        recruit=False,
        path="common/characters/GER_characters.txt",
    )
    mod2.save(require_changes=True)

    reloaded = Mod(root)
    assert reloaded.list_characters() == ["GER_first", "GER_third"]
    final_text = path.read_text(encoding="utf-8-sig")
    assert "# between blocks" in final_text
    assert "unknown_first = yes # keep" in final_text
    assert "GER_second" not in final_text
    assert not parse(final_text).problems


# ── #290: serialize_character() does not double-indent loaded raw_block ──


def test_290_serialize_loaded_character_preserves_single_level_indentation(
    tmp_path: Path,
) -> None:
    char_path = _write(
        tmp_path,
        "common/characters/TST.txt",
        "characters = {\n"
        "\tTST_a = {\n"
        "\t\tname = TST_a\n"
        "\t\tportraits = {\n"
        "\t\t\tcivilian = { large = GFX_a }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    loaded = load_characters_file(char_path)[0]
    char_lines = serialize_character(loaded).splitlines()
    assert char_lines == [
        "\tTST_a = {",
        "\t\tname = TST_a",
        "\t\tportraits = {",
        "\t\t\tcivilian = { large = GFX_a }",
        "\t\t}",
        "\t}",
    ]

    # Direct file serialization without original and appending into an existing
    # file must also keep single-level indentation without trailing whitespace lines.
    fresh_file_lines = serialize_characters_file([loaded]).splitlines()
    assert "\tTST_a = {" in fresh_file_lines
    assert "\t\tname = TST_a" in fresh_file_lines
    assert "\t\tportraits = {" in fresh_file_lines
    assert "\t\t\tcivilian = { large = GFX_a }" in fresh_file_lines
    assert all(line == line.rstrip(" \t") for line in fresh_file_lines)

    edited = dataclasses.replace(loaded, name="TST_renamed", touched_fields={"name"})
    edited_lines = serialize_character(edited).splitlines()
    assert "\t\tname = TST_renamed" in edited_lines
    assert "\t\tportraits = {" in edited_lines
    assert "\t\t\tcivilian = { large = GFX_a }" in edited_lines
    assert all(line == line.rstrip(" \t") for line in edited_lines)
