"""Regression tests for countries core & authoring issues.

Covers issues:
#108, #111, #116, #123, #125, #132, #133, #148, #173, #178, #186, #190, #207,
#219, #221, #225, #227, #239, #243, #252, #257, #258, #283, #299, #312, #313,
#325, #327, #328, #359, #380, #381, #388, #392, plus the countries/tags subpath
resolution of #353 and update_country atomicity (#198).
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from hoi4 import AdvisorRole, Character, CharacterPortrait, Leader, Mod, ParseError
from hoi4.countries import color_from_value, country_loc_entries, read_country
from hoi4.errors import SaveRefusedError
from hoi4.patching import top_level_assignments
from hoi4.syntax import parse
from hoi4.tags import (
    country_tag_entries,
    resolve_country_filename,
    sort_generated_country_tags,
)


def _write(path: Path, text: str, *, bom: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = ("\ufeff" + text) if bom else text
    path.write_bytes(raw.encode("utf-8"))
    return path


def _setup_simple_country(
    root: Path,
    tag: str = "ABC",
    *,
    def_name: str | None = None,
    def_text: str = "color = { 10 20 30 }\n",
    history_name: str | None = None,
    history_text: str = "capital = 1\n",
    tag_file: str = "common/country_tags/00_countries.txt",
) -> Path:
    file_name = def_name or f"{tag}.txt"
    _write(root / tag_file, f'{tag} = "countries/{file_name}"\n')
    _write(root / "common" / "countries" / file_name, def_text)
    hist_name = history_name or f"{tag} - Test.txt"
    return _write(root / "history" / "countries" / hist_name, history_text)


# ── #111 / #239: popularity & technology value types ────────────────────────


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("popularities", {"fascism": "60"}),
        ("popularities", {"democratic": "sixty"}),
        ("popularities", {"fascism": "abc", "democratic": 40}),
        ("popularities", {"fascism": True}),
        ("popularities", {"fascism": 50.5}),
        ("popularities", {"fascism": None}),
        ("technologies", {"infantry_weapons": "1"}),
        ("technologies", {"infantry_weapons": "one"}),
        ("technologies", {"infantry_weapons": True}),
        ("technologies", {"infantry_weapons": 1.5}),
        ("technologies", {"infantry_weapons": None}),
    ],
)
def test_country_mapping_values_reject_non_integers_before_staging(
    tmp_path: Path,
    field: str,
    bad_value: dict[str, object],
) -> None:
    mod = Mod(tmp_path)
    with pytest.raises(TypeError, match=rf"create_country\(\): {field} must.*numbers"):
        mod.create_country("ABC", "Example", **{field: bad_value})  # type: ignore[arg-type]
    assert mod.list_countries() == []
    assert mod.preview() == ""

    mod.create_country("ABC", "Example", popularities={"fascism": 60, "democratic": 40})
    mod.save(require_changes=True)

    with pytest.raises(TypeError, match=rf"update_country\(\): {field} must.*numbers"):
        mod.update_country("ABC", **{field: bad_value})  # type: ignore[arg-type]
    assert mod.get_country("ABC").popularities == {"fascism": 60, "democratic": 40}
    assert mod.get_country("ABC").technologies == {}
    assert mod.preview() == ""
    mod.validate(stage="build")


# ── #116 (and update_country atomicity for #198) ────────────────────────────


def test_failed_update_country_does_not_mutate_in_memory_state(tmp_path: Path) -> None:
    # Leaderless country on disk: failed update must not create an orphan leader character.
    mod_root = tmp_path / "mod"
    _setup_simple_country(mod_root, history_text="capital = 5\n")
    mod = Mod(mod_root)

    with pytest.raises(ParseError):
        mod.update_country(
            "ABC",
            capital=10,
            leader_name="Ghost Leader",
            technologies={"bad key": 1},
        )

    assert mod.get_country("ABC").capital == 5
    assert mod.list_characters() == []
    assert mod.preview() == ""

    # Country with an existing leader: failed update must not rename the leader either.
    mod2_root = tmp_path / "mod2"
    mod2 = Mod(mod2_root)
    mod2.create_country("DEF", "Defland", capital=5, leader_name="Original Leader")
    mod2.save(require_changes=True)
    mod2 = Mod(mod2_root)

    with pytest.raises(ParseError):
        mod2.update_country(
            "DEF",
            capital=10,
            leader_name="Ghost Leader",
            technologies={"bad key": 1},
        )

    assert mod2.get_country("DEF").capital == 5
    assert mod2.get_character("DEF_leader_1").name == "Original Leader"
    assert mod2.get_loc("DEF_leader_1") == "Original Leader"
    assert mod2.preview() == ""


def test_failed_update_country_does_not_save_orphan_character_to_disk(tmp_path: Path) -> None:
    mod_root = tmp_path / "mod"
    _setup_simple_country(
        mod_root,
        history_text=(
            "capital = 5\n"
            'create_country_leader = {\n\tname = "Legacy Leader"\n\tideology = liberalism\n}\n'
        ),
    )
    mod = Mod(mod_root)

    with pytest.raises(ParseError):
        mod.update_country(
            "ABC",
            capital=10,
            leader_name="Ghost Leader",
            technologies={"bad key": 1},
        )

    mod.create_idea("unrelated_idea")
    mod.save(require_changes=True)

    reloaded = Mod(mod_root)
    assert reloaded.list_characters() == []
    assert reloaded.get_country("ABC").capital == 5
    assert reloaded.get_country("ABC").recruited_characters == []
    assert reloaded.get_country("ABC").leader is not None
    assert reloaded.get_country("ABC").leader.name == "Legacy Leader"
    assert not (mod_root / "common/characters/ABC_characters.txt").exists()


def test_failed_update_country_on_vanilla_country_leaves_it_unmaterialized(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    game_root = tmp_path / "game"
    _setup_simple_country(
        game_root,
        tag="GER",
        def_name="Germany.txt",
        history_name="GER - Germany.txt",
        history_text="capital = 64\n",
    )
    mod = Mod(mod_root, hoi4_install=game_root)

    with pytest.raises(ParseError):
        mod.update_country("GER", capital=10, technologies={"bad key": 1})

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mod.save()

    assert mod.list_countries() == []
    ger = mod.get_country("GER")
    assert ger.capital == 64
    assert ger.history_path is not None
    assert ger.history_path.is_relative_to(game_root.resolve())


def test_rejected_update_country_edit_is_not_written_by_later_save(tmp_path: Path) -> None:
    grey = (128, 128, 128)
    leaked = (10, 20, 30)
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abcland", color=grey)
    mod.save(require_changes=True)
    mod = Mod(tmp_path)

    with pytest.raises(ParseError):
        mod.update_country("ABC", color=leaked, technologies={"not a technology": 1})

    mod.update_country(
        "ABC",
        technologies={"infantry_weapons": 1},
        leader_name="New Leader",
    )
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.get_country("ABC").color == grey


# ── #123: set_country_name_pool string arguments ────────────────────────────


def test_name_pool_takes_bare_string_as_single_name_and_validates_types(tmp_path: Path) -> None:
    mod = Mod(tmp_path / "mod")
    mod.set_country_name_pool(
        "GER",
        male_names="Hans",
        surnames="Meyer",
        female_names="Anna",
        callsigns="Eagle",
    )
    preview = mod.preview()
    assert '"Hans"' in preview
    assert '"Meyer"' in preview
    assert '"Anna"' in preview
    assert '"Eagle"' in preview
    assert '"H" "a" "n" "s"' not in preview
    assert '"M" "e" "y" "r"' not in preview

    with pytest.raises(TypeError):
        mod.set_country_name_pool("GER", male_names=b"Hans", surnames=["Meyer"])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        mod.set_country_name_pool("GER", male_names=[123], surnames=["Meyer"])  # type: ignore[list-item]


# ── #125 / #190 / #359: delete_country then create_country before save ──────


@pytest.mark.parametrize(
    "tag_file",
    [
        "common/country_tags/00_generated_tags.txt",
        "common/country_tags/00_custom_tags.txt",
    ],
)
def test_recreating_deleted_country_before_save_persists_country_and_colors(
    tmp_path: Path,
    tag_file: str,
) -> None:
    root = tmp_path / "mod"
    _write(root / tag_file, 'ZZZ = "countries/ZZZ.txt"\n')
    _write(root / "common/countries/ZZZ.txt", "color = { 50 50 50 }\n")
    _write(root / "common/countries/colors.txt", "ZZZ = {\n\tcolor = rgb { 50 50 50 }\n}\n")
    old_history = _write(
        root / "history/countries/ZZZ - Old Zed.txt",
        "capital = 1\nset_politics = { ruling_party = neutrality }\n",
    )

    mod = Mod(root)
    mod.delete_country("ZZZ")
    assert "ZZZ" not in mod.list_countries()

    mod.create_country("ZZZ", "New Zed", color=(10, 20, 30), capital=2, overwrite=True)
    assert mod.get_country("ZZZ").name == "New Zed"

    mod.save(require_changes=True)
    assert not old_history.exists()

    reloaded = Mod(root)
    assert "ZZZ" in reloaded.list_countries()
    country = reloaded.get_country("ZZZ")
    assert country.name == "New Zed"
    assert country.color == (10, 20, 30)
    assert country.capital == 2


def test_recreating_saved_country_after_delete_keeps_tag_in_same_and_fresh_session(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Alpha", color=(10, 20, 30), leader_name="Al")
    mod.save(require_changes=True)

    # Same-session delete + recreate (issue #359)
    mod.delete_country("ABC")
    mod.create_country("ABC", "Beta", color=(200, 100, 50), leader_name="Be", overwrite=True)
    assert mod.list_countries() == ["ABC"]
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.list_countries() == ["ABC"]
    assert reloaded.get_country("ABC").name == "Beta"
    assert reloaded.get_character("ABC_leader_1").name == "Be"

    # Fresh-session delete + recreate without overwrite=True also succeeds cleanly (issue #190)
    reloaded.delete_country("ABC")
    reloaded.create_country("ABC", "Gamma", color=(1, 2, 3), leader_name="Ga")
    reloaded.save(require_changes=True)

    final = Mod(tmp_path)
    assert final.list_countries() == ["ABC"]
    assert final.get_country("ABC").name == "Gamma"
    assert final.get_character("ABC_leader_1").name == "Ga"


def test_recreating_deleted_country_from_custom_files_keeps_registration(tmp_path: Path) -> None:
    _write(tmp_path / "common/country_tags/custom.txt", 'ABC = "countries/ABC.txt"\n')
    _write(tmp_path / "common/countries/ABC.txt", "color = { 10 20 30 }\n")
    _write(
        tmp_path / "common/characters/ABC_characters.txt",
        'characters = {\n\tABC_leader_1 = {\n\t\tname = "Al"\n'
        "\t\tcountry_leader = { ideology = liberalism }\n\t}\n}\n",
    )
    _write(tmp_path / "history/countries/ABC - Alpha.txt", "capital = 1\n")

    mod = Mod(tmp_path)
    mod.delete_country("ABC")
    mod.create_country("ABC", "Beta", color=(200, 100, 50), leader_name="Be", overwrite=True)
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.list_countries() == ["ABC"]
    assert reloaded.get_country("ABC").name == "Beta"


# ── #132 / #243 / #328 / #392: repeated history statements ──────────────────


def test_update_country_ideas_replaces_all_top_level_idea_blocks(tmp_path: Path) -> None:
    _setup_simple_country(
        tmp_path,
        history_text=(
            "capital = 1\n"
            "add_ideas = {\n\tidea_a\n\tidea_b\n}\n"
            "add_ideas = idea_c\n"
            "remove_ideas = idea_b\n"
            "remove_ideas = idea_unused\n"
        ),
    )
    mod = Mod(tmp_path)
    assert mod.get_country("ABC").ideas == ["idea_a", "idea_c"]

    mod.update_country("ABC", ideas=["idea_new"])
    mod.save(require_changes=True)

    assert Mod(tmp_path).get_country("ABC").ideas == ["idea_new"]


@pytest.mark.parametrize(
    "ideas_block",
    [
        "add_ideas = { first_idea }\nadd_ideas = { second_idea }\n",
        "add_ideas = first_idea\nadd_ideas = { second_idea }\n",
    ],
)
def test_update_country_ideas_removes_secondary_add_ideas_entries(
    tmp_path: Path,
    ideas_block: str,
) -> None:
    _setup_simple_country(tmp_path, history_text=f"capital = 1\n{ideas_block}")
    mod = Mod(tmp_path, strict_loading=True)
    assert mod.get_country("ABC").ideas == ["first_idea", "second_idea"]

    mod.update_country("ABC", ideas=["first_idea", "third_idea"])
    mod.save(require_changes=True)
    assert Mod(tmp_path, strict_loading=True).get_country("ABC").ideas == [
        "first_idea",
        "third_idea",
    ]


def test_update_country_ideas_preserves_dated_blocks_and_comments(tmp_path: Path) -> None:
    history_path = _setup_simple_country(
        tmp_path,
        tag="TST",
        history_text=(
            "capital = 1\n"
            "add_ideas = {\n\tfirst_idea # keep note\n}\n"
            "add_ideas = {\n\tsecond_idea\n}\n"
            "1939.1.1 = { add_ideas = later_idea }\n"
        ),
    )
    mod = Mod(tmp_path)
    assert mod.get_country("TST").ideas == ["first_idea", "second_idea"]

    mod.update_country("TST", ideas=["first_idea"])
    mod.save(require_changes=True)

    saved = history_path.read_text(encoding="utf-8")
    assert "first_idea # keep note" in saved
    assert "second_idea" not in saved
    assert "1939.1.1 = { add_ideas = later_idea }" in saved
    assert Mod(tmp_path).get_country("TST").ideas == ["first_idea"]


def test_update_country_ideas_removes_scalar_after_block_and_block_after_scalar(
    tmp_path: Path,
) -> None:
    history_path = _setup_simple_country(
        tmp_path,
        tag="TST",
        history_text=(
            "capital = 1\n"
            "add_ideas = scalar_idea # starting scalar\n"
            "add_ideas = {\n\tblock_idea_a\n\tblock_idea_b\n}\n"
        ),
    )
    mod = Mod(tmp_path)
    assert mod.get_country("TST").ideas == ["scalar_idea", "block_idea_a", "block_idea_b"]

    mod.update_country("TST", ideas=["scalar_idea"])
    mod.save(require_changes=True)
    saved = history_path.read_text(encoding="utf-8")
    assert "scalar_idea # starting scalar" in saved
    assert "block_idea_a" not in saved
    assert Mod(tmp_path).get_country("TST").ideas == ["scalar_idea"]


def test_update_country_last_wins_scalars_round_trip_when_repeated(tmp_path: Path) -> None:
    _setup_simple_country(
        tmp_path,
        history_text=(
            "capital = 1\n"
            "set_stability = 0.25\n"
            "set_stability = 0.50\n"
            "set_war_support = 0.15\n"
            "set_war_support = 0.40\n"
            'oob = "ABC_1936_old"\n'
            'set_oob = "ABC_1936_mid"\n'
            'set_oob = "ABC_1936"\n'
            "set_technology = {\n\tinfantry_weapons = 1\n}\n"
            "set_technology = {\n\tgw_artillery = 1\n}\n"
        ),
    )
    mod = Mod(tmp_path)
    mod.update_country(
        "ABC",
        stability=0.75,
        war_support=0.65,
        oob="ABC_revised",
        technologies={"gw_artillery": 1, "motorised_infantry": 1},
    )
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path).get_country("ABC")
    assert reloaded.stability == 0.75
    assert reloaded.war_support == 0.65
    assert reloaded.oob == "ABC_revised"
    assert reloaded.technologies == {"gw_artillery": 1, "motorised_infantry": 1}


# ── #219 / #327 / #388: multiple set_technology blocks & popup = no ─────────


def test_update_country_technologies_round_trips_across_multiple_blocks(tmp_path: Path) -> None:
    history_path = _setup_simple_country(
        tmp_path,
        history_text=(
            "capital = 1\n"
            "set_technology = {\n\tinfantry_weapons = 1 # keep comment\n}\n"
            "set_technology = {\n\tgw_artillery = 1\n}\n"
        ),
    )
    mod = Mod(tmp_path, strict_loading=True)
    country = mod.get_country("ABC")
    assert country.technologies == {"infantry_weapons": 1, "gw_artillery": 1}

    mod.update_country("ABC", technologies={**country.technologies, "tech_support": 1})
    mod.save(require_changes=True)

    saved_text = history_path.read_text(encoding="utf-8")
    assert "infantry_weapons = 1 # keep comment" in saved_text
    assert not parse(saved_text).problems

    reloaded = Mod(tmp_path, strict_loading=True)
    assert reloaded.get_country("ABC").technologies == {
        "infantry_weapons": 1,
        "gw_artillery": 1,
        "tech_support": 1,
    }


def test_updating_technologies_keeps_popup_and_file_encoding_crlf(tmp_path: Path) -> None:
    game = tmp_path / "game"
    _setup_simple_country(
        game,
        tag="POL",
        def_name="Poland.txt",
        history_name="POL - Poland.txt",
        history_text=(
            "capital = 10\r\n"
            "set_technology = {\r\n"
            "\tinfantry_weapons = 1\r\n"
            "\tpopup = no\r\n"
            "}\r\n"
        ),
    )
    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root, hoi4_install=game)

    country = mod.get_country("POL")
    assert country.technologies == {"infantry_weapons": 1}

    mod.update_country("POL", technologies={"infantry_weapons": 1, "support_weapons": 1})
    mod.save(require_changes=True)

    history = (root / "history/countries/POL - Poland.txt").read_text(encoding="utf-8")
    assert "support_weapons = 1" in history
    assert "popup = no" in history
    assert not parse(history).problems
    assert Mod(root, hoi4_install=game).get_country("POL").technologies == {
        "infantry_weapons": 1,
        "support_weapons": 1,
    }


def test_country_history_bom_crlf_and_unchanged_fidelity(tmp_path: Path) -> None:
    original = (
        "\ufeffcapital = 1\r\n"
        "set_stability = 0.5\r\n"
        "set_technology = {\r\n"
        "\tinfantry_weapons = 1 # stay\r\n"
        "\tpopup = no\r\n"
        "}\r\n"
    )
    history_path = tmp_path / "history/countries/ABC - Test.txt"
    _setup_simple_country(tmp_path)
    history_path.write_bytes(original.encode("utf-8"))

    mod = Mod(tmp_path)
    mod.update_country("ABC", technologies={"infantry_weapons": 1, "tech_support": 1})
    mod.save(require_changes=True)

    raw = history_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    decoded = raw.decode("utf-8-sig")
    assert "\r\n" in decoded
    assert "infantry_weapons = 1 # stay\r\n" in decoded
    assert "popup = no\r\n" in decoded
    assert "tech_support = 1" in decoded
    assert not parse(decoded).problems


# ── #133: leader portrait update preserves other channels & small portrait ──


def test_update_country_leader_portrait_slug_preserves_other_portraits(tmp_path: Path) -> None:
    _setup_simple_country(
        tmp_path,
        def_name="Abcland.txt",
        history_name="ABC - Abcland.txt",
        history_text="capital = 1\nrecruit_character = ABC_leader\n",
    )
    _write(
        tmp_path / "common/characters/ABC.txt",
        """characters = {
\tABC_leader = {
\t\tname = "Existing Leader"
\t\tportraits = {
\t\t\tcivilian = {
\t\t\t\tlarge = "GFX_old_civilian_large"
\t\t\t\tsmall = "GFX_old_civilian_small"
\t\t\t}
\t\t\tarmy = {
\t\t\t\tlarge = "GFX_old_army_large"
\t\t\t\tsmall = "GFX_old_army_small"
\t\t\t}
\t\t}
\t\tcountry_leader = {
\t\t\tideology = liberalism
\t\t}
\t\tcorps_commander = {
\t\t\tskill = 2
\t\t\tattack_skill = 2
\t\t\tdefense_skill = 2
\t\t\tplanning_skill = 1
\t\t\tlogistics_skill = 1
\t\t}
\t}
}
""",
    )

    mod = Mod(tmp_path)
    mod.update_country("ABC", leader_portrait_slug="replacement")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    char = reloaded.get_character("ABC_leader")
    by_channel = {p.channel: p for p in char.portraits}
    assert by_channel["civilian"].large == "GFX_portrait_ABC_replacement"
    assert by_channel["civilian"].small == "GFX_old_civilian_small"
    assert by_channel["army"].large == "GFX_old_army_large"
    assert by_channel["army"].small == "GFX_old_army_small"


# ── #173 / #325 / #252: country localisation parsing & fallback ─────────────


def test_country_loc_entries_strips_trailing_comments_and_unescapes_quotes() -> None:
    text = (
        "l_english:\n"
        ' TST:0 "Testland" # trailing comment\n'
        ' TST_DEF:0 "The \\"Great\\" Testland" # another comment\n'
        ' TST_ADJ:0 "Testish" # adj comment\n'
    )
    entries = country_loc_entries(text)
    assert entries["TST"]["TST"] == "Testland"
    assert entries["TST"]["TST_DEF"] == 'The "Great" Testland'
    assert entries["TST"]["TST_ADJ"] == "Testish"


def test_get_country_matches_get_loc_with_trailing_comments(tmp_path: Path) -> None:
    _setup_simple_country(tmp_path, tag="TST")
    _write(
        tmp_path / "localisation/english/countries_l_english.yml",
        (
            "l_english:\n"
            ' TST:0 "Testland" # vanilla comment\n'
            ' TST_DEF:0 "The Testland"\n'
            ' TST_ADJ:0 "Testish" # adj comment\n'
        ),
        bom=True,
    )

    mod = Mod(tmp_path)
    country = mod.get_country("TST")
    assert country.name == mod.get_loc("TST") == "Testland"
    assert country.adjective == mod.get_loc("TST_ADJ") == "Testish"

    mod.update_country("TST", name=country.name, adjective=country.adjective)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mod.save()

    reloaded = Mod(tmp_path)
    assert reloaded.get_loc("TST") == "Testland"
    assert reloaded.get_loc("TST_ADJ") == "Testish"
    assert reloaded.get_country("TST").name == "Testland"
    assert reloaded.get_country("TST").adjective == "Testish"


def test_read_country_ignores_unrelated_keys_ending_with_tag(tmp_path: Path) -> None:
    mod_root = tmp_path / "mod"
    vanilla_root = tmp_path / "hoi4"

    _write(
        mod_root / "localisation/english/countries_l_english.yml",
        'l_english:\n TIGER:0 "Bengal Tiger"\n',
        bom=True,
    )
    _setup_simple_country(
        vanilla_root,
        tag="GER",
        def_name="Germany.txt",
        history_name="GER - Germany.txt",
        history_text="capital = 64\n",
    )
    _write(
        vanilla_root / "localisation/english/countries_l_english.yml",
        'l_english:\n GER:0 "German Reich" # comment\n GER_ADJ:0 "German"\n',
        bom=True,
    )

    mod = Mod(mod_root, hoi4_install=vanilla_root)
    germany = mod.get_country("GER")
    assert germany.name == "German Reich"
    assert germany.adjective == "German"
    assert mod.country_tag_conflicts("GER") == ["vanilla: GER (German Reich)"]


# ── #178: delete_country drops session-staged characters ────────────────────


def test_deleting_country_removes_leader_and_characters_created_in_session(
    tmp_path: Path,
) -> None:
    _setup_simple_country(
        tmp_path,
        def_name="Abcland.txt",
        history_name="ABC - Abcland.txt",
        history_text="capital = 1\nresearch_slots = 3\n",
    )
    mod = Mod(tmp_path)
    country = mod.update_country("ABC", leader_name="Alfred Leader", leader_ideology="liberalism")
    assert country.leader is not None
    assert country.leader.character_id == "ABC_leader_1"
    mod.create_character(
        "ABC",
        Character(
            id="ABC_advisor_1",
            country_tag="ABC",
            name="Extra Advisor",
            portraits=[CharacterPortrait(channel="civilian", large="GFX_l", small="GFX_s")],
            roles=[AdvisorRole(slot="political_advisor", idea_token="ABC_advisor_1")],
        ),
    )
    assert sorted(mod.list_characters()) == ["ABC_advisor_1", "ABC_leader_1"]

    mod.delete_country("ABC")

    assert mod.list_characters() == []
    assert mod.get_loc("ABC_leader_1", default=None) is None
    assert mod.get_loc("ABC_advisor_1", default=None) is None
    mod.save(require_changes=True)

    characters = tmp_path / "common/characters"
    assert not (characters / "ABC_characters.txt").exists()
    assert not (characters / "ABC_mod_characters.txt").exists()

    fresh = Mod(tmp_path)
    assert "ABC" not in fresh.list_countries()
    assert fresh.list_characters() == []


# ── #186 / #283: leader updates preserve existing leader biographies ────────


def test_leader_updates_keep_authored_biography(tmp_path: Path) -> None:
    bio = "Ada Beispiel led the republic through two decades of reform."
    _setup_simple_country(
        tmp_path,
        history_name="ABC - Abc.txt",
        history_text="capital = 1\nrecruit_character = ABC_leader\n",
    )
    _write(
        tmp_path / "common/characters/ABC_characters.txt",
        (
            "characters = {\n"
            "\tABC_leader = {\n"
            '\t\tname = "Ada Beispiel"\n'
            "\t\tportraits = { civilian = { large = GFX_portrait_ABC_leader } }\n"
            "\t\tcountry_leader = { ideology = conservatism desc = ABC_leader_desc }\n"
            "\t}\n"
            "}\n"
        ),
    )
    _write(
        tmp_path / "localisation/english/ABC_l_english.yml",
        (
            "l_english:\n"
            ' ABC:0 "Abcland"\n'
            ' ABC_DEF:0 "Abcland"\n'
            ' ABC_ADJ:0 "Abcish"\n'
            ' ABC_leader:0 "Ada Beispiel"\n'
            f' ABC_leader_desc:0 "{bio}"\n'
        ),
        bom=True,
    )

    mod = Mod(tmp_path)
    # Issue #283: unchanged or non-name leader field leaves biography untouched
    mod.update_country("ABC", leader_ideology="conservatism")
    assert mod.get_loc("ABC_leader_desc") == bio
    assert "ABC_leader_desc" not in mod.preview()

    # Issue #186: changing leader_name updates name key but preserves biography
    mod.update_country("ABC", leader_name="Ada Lovelace")
    assert mod.get_loc("ABC_leader") == "Ada Lovelace"
    assert mod.get_loc("ABC_leader_desc") == bio
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.get_loc("ABC_leader") == "Ada Lovelace"
    assert reloaded.get_loc("ABC_leader_desc") == bio


# ── #207: leader in non-standard character file is not duplicated ───────────


@pytest.mark.parametrize(
    "char_file",
    [
        "common/characters/TST_mod_characters.txt",
        "common/characters/shared_leaders.txt",
    ],
)
def test_editing_country_does_not_duplicate_leader_outside_standard_roster(
    tmp_path: Path,
    char_file: str,
) -> None:
    _setup_simple_country(
        tmp_path,
        tag="TST",
        history_text="capital = 5\nrecruit_character = TST_leader\n",
    )
    _write(
        tmp_path / char_file,
        "characters = {\n"
        "\tTST_leader = {\n"
        '\t\tname = "TST_the_leader"\n'
        "\t\tportraits = { civilian = { large = GFX_portrait_TST_custom } }\n"
        "\t\tcountry_leader = { ideology = nazism }\n"
        "\t}\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    assert mod.get_country("TST").leader is not None
    assert mod.get_country("TST").leader.name == "TST_the_leader"

    mod.update_country("TST", color=(11, 20, 30))
    mod.save(require_changes=True)

    assert not (tmp_path / "common/characters/TST_characters.txt").exists()
    reloaded = Mod(tmp_path)
    duplicates = [
        d.message for d in reloaded.load_diagnostics if d.error_type == "DuplicateIdentifierError"
    ]
    assert duplicates == []
    character = reloaded.get_character("TST_leader")
    assert character.name == "TST_the_leader"
    assert character.portraits[0].large == "GFX_portrait_TST_custom"
    assert reloaded.get_country("TST").leader is not None
    assert reloaded.get_country("TST").leader.name == "TST_the_leader"


# ── #221: non-finite colour channels return None ────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        "{ nan 0 0 }",
        "{ Infinity 0 0 }",
        "{ -inf 0 0 }",
        "{ 1e999 0 0 }",
    ],
)
def test_non_finite_channel_is_not_a_colour(value: str) -> None:
    assignment = parse(f"color = {value}").root.first("color")
    assert assignment is not None
    assert color_from_value(assignment.value) is None


def test_read_country_handles_non_finite_color_gracefully(tmp_path: Path) -> None:
    root = tmp_path / "mod"
    _setup_simple_country(
        root,
        def_text="color = { 1e999 0 0 }\n",
        history_text="capital = 3\n",
    )
    country = read_country(root, "ABC")
    assert country.color == (128, 128, 128)
    assert country.capital == 3
    assert country.definition_path == (root / "common/countries/ABC.txt").resolve()


# ── #299: create_country non-string name stages nothing ─────────────────────


@pytest.mark.parametrize("bad_name", [None, 123])
def test_create_country_with_non_string_name_stages_nothing(
    tmp_path: Path,
    bad_name: object,
) -> None:
    (tmp_path / "common/ideas").mkdir(parents=True)
    mod = Mod(tmp_path)

    with pytest.raises(TypeError, match=r"create_country\(\): name must be a string"):
        mod.create_country("TST", bad_name)  # type: ignore[arg-type]

    assert mod.preview() == ""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mod.save()
    assert not (tmp_path / "common/countries/TST.txt").exists()
    assert not (tmp_path / "history/countries/TST - TST.txt").exists()


# ── #313: legacy create_country_leader not replaced by unrecruited roster ───


def test_old_style_leader_is_not_replaced_by_unrecruited_roster_leader(tmp_path: Path) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _setup_simple_country(
        game,
        tag="POL",
        def_name="Poland.txt",
        def_text="color = { 197 92 106 }\n",
        history_name="POL - Poland.txt",
        history_text=(
            "capital = 10\n"
            "create_country_leader = {\n"
            '\tname = "Old Leader"\n'
            "\tideology = nazism\n"
            "}\n"
        ),
    )
    _write(
        game / "common/characters/POL_characters.txt",
        (
            "characters = {\n"
            "\tPOL_konstanty = {\n"
            "\t\tname = Konstanty\n"
            "\t\tportraits = { civilian = { large = GFX_portrait_POL_konstanty } }\n"
            "\t\tcountry_leader = { ideology = neutrality }\n"
            "\t}\n"
            "}\n"
        ),
    )

    mod = Mod(root, hoi4_install=game)
    leader = mod.get_country("POL").leader
    assert leader is not None
    assert (leader.name, leader.ideology, leader.character_id) == ("Old Leader", "nazism", "")


# ── #381 (and tags/countries subpath part of #353) ──────────────────────────


def test_unregistered_tag_named_file_is_not_country_definition(tmp_path: Path) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _setup_simple_country(
        game,
        tag="DNZ",
        def_name="Danzig.txt",
        def_text="graphical_culture = western_european_gfx\ncolor = { 10 20 30 }\n",
        history_name="DNZ - Danzig.txt",
        history_text="capital = 85\n",
    )
    unregistered = _write(
        root / "common/countries/DNZ.txt",
        "graphical_culture = asian_gfx\ncolor = { 40 50 60 }\n",
    )

    mod = Mod(root, hoi4_install=game)
    country = mod.get_country("DNZ")
    assert country.definition_path == (game / "common/countries/Danzig.txt").resolve()
    assert country.color == (10, 20, 30)
    assert country.graphical_culture == "western_european_gfx"

    mod.update_country("DNZ", color=(1, 2, 3))
    mod.save(require_changes=True)
    assert unregistered.read_text(encoding="utf-8") == (
        "graphical_culture = asian_gfx\ncolor = { 40 50 60 }\n"
    )
    assert "color = { 1 2 3 }" in (root / "common/countries/Danzig.txt").read_text(
        encoding="utf-8"
    )
    assert Mod(root, hoi4_install=game).get_country("DNZ").color == (1, 2, 3)


def test_tag_definition_subpath_under_common_is_resolved_for_countries(tmp_path: Path) -> None:
    _write(
        tmp_path / "common/country_tags/00_countries.txt",
        'ABC = "countries/europe/Authorland.txt"\n',
    )
    definition = _write(
        tmp_path / "common/countries/europe/Authorland.txt",
        (
            "graphical_culture = western_european_gfx\n"
            "graphical_culture_2d = western_european_2d\n"
            "color = { 42 84 168 }\n"
        ),
    )
    _write(tmp_path / "history/countries/ABC - Authorland.txt", "capital = 1\n")

    assert resolve_country_filename(tmp_path, "ABC") == definition
    mod = Mod(tmp_path)
    country = mod.get_country("ABC")
    assert country.definition_path is not None
    assert country.definition_path.resolve() == definition.resolve()
    assert country.color == (42, 84, 168)


# ── #108 / #225: inherited leader updates survive sibling character edits ───


@pytest.mark.parametrize(
    "roster_file",
    [
        "common/characters/POL.txt",
        "common/characters/POL_characters.txt",
    ],
)
def test_inherited_leader_update_survives_sibling_character_edit(
    tmp_path: Path,
    roster_file: str,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _setup_simple_country(
        game,
        tag="POL",
        def_name="Poland.txt",
        def_text="color = { 197 92 106 }\n",
        history_name="POL - Poland.txt",
        history_text=(
            "capital = 10\n"
            "recruit_character = POL_leader\n"
            "recruit_character = POL_general\n"
        ),
    )
    _write(
        game / roster_file,
        (
            "characters = {\n"
            "\t# keep roster comment\n"
            "\tPOL_leader = {\n"
            '\t\tname = "Ignacy Moscicki"\n'
            "\t\tportraits = {\n"
            "\t\t\tcivilian = {\n"
            '\t\t\t\tlarge = "GFX_portrait_POL_ignacy_moscicki"\n'
            "\t\t\t}\n"
            "\t\t}\n"
            "\t\tcountry_leader = {\n"
            "\t\t\tideology = oligarchism\n"
            "\t\t}\n"
            "\t}\n"
            "\tPOL_general = {\n"
            '\t\tname = "Edward Rydz-Smigly"\n'
            "\t\tcorps_commander = {\n"
            "\t\t\tskill = 3\n"
            "\t\t}\n"
            "\t}\n"
            "}\n"
        ),
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.update_country(
        "POL",
        leader_name="Wladyslaw Sikorski",
        leader_ideology="liberalism",
    )
    # #108: pending update_country() leader edits are visible via get_character()
    assert mod.get_character("POL_leader").name == "Wladyslaw Sikorski"

    # #108 / #225: editing another character in the same inherited file keeps the leader edit
    mod.update_character("POL_general", name="Wladyslaw Anders")
    result = mod.save(require_changes=True)
    assert result.written_files

    saved = (mod_root / roster_file).read_text(encoding="utf-8")
    assert "# keep roster comment" in saved
    assert 'name = "Wladyslaw Sikorski"' in saved
    assert 'name = "Wladyslaw Anders"' in saved

    reloaded = Mod(mod_root, hoi4_install=game)
    leader = reloaded.get_country("POL").leader
    assert leader is not None
    assert leader.name == "Wladyslaw Sikorski"
    assert leader.ideology == "liberalism"
    assert reloaded.get_character("POL_leader").name == "Wladyslaw Sikorski"
    assert reloaded.get_character("POL_general").name == "Wladyslaw Anders"


# ── #148: recruited_characters round-trip agrees with validation ────────────


def test_recruited_characters_update_survives_save_reload_and_matches_validation(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    mod = Mod(mod_root)
    mod.create_country("TST", "Test Realm")
    country = mod.update_country("TST", recruited_characters=[])
    assert country.recruited_characters == []
    assert country.leader is not None and country.leader.character_id

    before = list(country.recruited_characters)
    before_issues = [
        issue.code
        for issue in mod.validate()
        if issue.code in {"missing_country_leader", "undefined_recruited_character"}
    ]
    assert "missing_country_leader" in before_issues

    mod.save(require_changes=True)

    reloaded = Mod(mod_root)
    after = reloaded.get_country("TST").recruited_characters
    after_issues = [
        issue.code
        for issue in reloaded.validate()
        if issue.code in {"missing_country_leader", "undefined_recruited_character"}
    ]
    assert after == before == []
    assert after_issues == before_issues

    # Also verify clearing recruited_characters on an already-saved country.
    mod2_root = tmp_path / "mod2"
    mod2 = Mod(mod2_root)
    mod2.create_country("TST", "Test Realm")
    mod2.save(require_changes=True)
    mod2 = Mod(mod2_root)
    mod2.update_country("TST", recruited_characters=[])
    mod2.save(require_changes=True)
    assert Mod(mod2_root).get_country("TST").recruited_characters == []


# ── #227: recruiting another character keeps a conditional leader conditional


def test_recruiting_another_character_keeps_converted_leader_conditional(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _setup_simple_country(
        game,
        tag="POL",
        def_name="Poland.txt",
        def_text="color = { 197 92 106 }\n",
        history_name="POL - Poland.txt",
        history_text=(
            "capital = 10\n"
            'if = {\n\tlimit = { has_dlc = "X" }\n'
            '\tcreate_country_leader = {\n\t\tname = "Dlc Leader"\n\t\tideology = nazism\n\t}\n'
            "}\n"
        ),
    )

    mod = Mod(root, hoi4_install=game)
    mod.update_country("POL", leader_name="New Name")
    assert mod.save(require_changes=True).written_files

    history_path = root / "history/countries/POL - Poland.txt"
    history = history_path.read_text(encoding="utf-8")
    assert "create_country_leader" not in history
    assert history.count("recruit_character = POL_leader_1") == 1

    later = Mod(root, hoi4_install=game)
    later.create_character(
        "POL",
        Character(
            id="POL_advisor_1",
            name="Advisor",
            portraits=[CharacterPortrait(channel="civilian", large="GFX_portrait_POL_advisor_1")],
            roles=[AdvisorRole(slot="political_advisor")],
        ),
    )
    assert later.save(require_changes=True).written_files

    history = history_path.read_text(encoding="utf-8")
    unconditional = [
        span for span in top_level_assignments(history) if span.key == "recruit_character"
    ]
    assert [history[span.start : span.end].strip() for span in unconditional] == [
        "recruit_character = POL_advisor_1"
    ]
    assert history.count("recruit_character = POL_leader_1") == 1
    assert history.index("recruit_character = POL_leader_1") > history.index("if = {")

    reloaded = Mod(root, hoi4_install=game)
    leader = reloaded.get_country("POL").leader
    assert leader is not None and leader.name == "New Name"
    assert "undefined_recruited_character" not in {
        finding.code for finding in reloaded.validate()
    }


# ── #257: update_country(leader=Leader(...)) persists instead of dropping ───


def test_update_country_whole_leader_object_persists_and_rejects_invalid(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _setup_simple_country(
        game,
        tag="DNZ",
        def_name="Danzig.txt",
        def_text="color = { 78 129 151 }\n",
        history_name="DNZ - Danzig.txt",
        history_text=(
            "capital = 85\n\n"
            "set_politics = {\n"
            "\truling_party = fascism\n"
            '\tlast_election = "1935.4.7"\n'
            "\telection_frequency = 48\n"
            "\telections_allowed = no\n"
            "}\n\n"
            "create_country_leader = {\n"
            '\tname = "Albert Forster"\n'
            "\tideology = nazism\n"
            "}\n"
        ),
    )

    mod = Mod(root, hoi4_install=game)

    # Invalid leader= values fail before staging anything.
    with pytest.raises(ValueError, match="leader"):
        mod.update_country("DNZ", leader=None)
    assert mod.preview() == ""
    with pytest.raises(TypeError, match="Leader"):
        mod.update_country("DNZ", leader="Not a Leader")  # type: ignore[arg-type]
    assert mod.preview() == ""
    with pytest.raises(ValueError, match="not both"):
        mod.update_country("DNZ", leader=Leader(name="A"), leader_name="B")
    assert mod.preview() == ""
    with pytest.warns(RuntimeWarning), pytest.raises(SaveRefusedError):
        mod.save(require_changes=True)

    # Whole Leader object on a legacy-leader country converts and persists cleanly.
    updated = mod.update_country("DNZ", leader=Leader(name="New Leader"))
    assert updated.leader is not None
    assert updated.leader.name == "New Leader"
    assert updated.leader.ideology == "liberalism"
    assert updated.leader.character_id == "DNZ_leader_1"
    assert mod.preview() != ""
    mod.save(require_changes=True)

    fresh_mod = Mod(root, hoi4_install=game)
    fresh = fresh_mod.get_country("DNZ")
    assert fresh.leader is not None
    assert (fresh.leader.name, fresh.leader.ideology, fresh.leader.character_id) == (
        "New Leader",
        "liberalism",
        "DNZ_leader_1",
    )
    history = (root / "history/countries/DNZ - Danzig.txt").read_text(encoding="utf-8")
    assert "create_country_leader" not in history
    assert history.count("recruit_character = ") == 1

    # Whole Leader object on an existing character-backed leader persists too,
    # and changing character_id is rejected before staging anything.
    with pytest.raises(ValueError, match="immutable"):
        fresh_mod.update_country(
            "DNZ", leader=Leader(name="Bad", character_id="DNZ_other_id")
        )
    assert fresh_mod.preview() == ""

    fresh_mod.update_country(
        "DNZ",
        leader=Leader(name="Second Leader", ideology="conservatism", portrait_slug="second"),
    )
    fresh_mod.save(require_changes=True)

    reloaded = Mod(root, hoi4_install=game).get_country("DNZ")
    assert reloaded.leader is not None
    assert (
        reloaded.leader.name,
        reloaded.leader.ideology,
        reloaded.leader.portrait_slug,
        reloaded.leader.character_id,
    ) == ("Second Leader", "conservatism", "second", "DNZ_leader_1")


# ── #258: sort_generated_country_tags preserves Unicode separators in comments


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\x0c", "\x0b"])
def test_sort_generated_country_tags_preserves_unicode_line_separators(
    tmp_path: Path,
    sep: str,
) -> None:
    original = f'# note{sep}FAK = "countries/Fake.txt"\n'
    assert country_tag_entries(original) == []
    sorted_text = sort_generated_country_tags(original + 'ABC = "countries/ABC.txt"\n')
    assert original in sorted_text
    assert dict(country_tag_entries(sorted_text)) == {"ABC": "countries/ABC.txt"}

    path = tmp_path / "common/country_tags/00_generated_tags.txt"
    path.parent.mkdir(parents=True)
    path.write_text(original, encoding="utf-8")

    mod = Mod(tmp_path)
    mod.create_country("ABC", "Example")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert original in saved
    assert dict(country_tag_entries(saved)) == {"ABC": "countries/ABC.txt"}


# ── #312: converted conditional leader survives reload with inherited roster ─


def test_converted_conditional_leader_survives_reload_and_second_edit(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _setup_simple_country(
        game,
        tag="POL",
        def_name="Poland.txt",
        def_text="color = { 197 92 106 }\n",
        history_name="POL - Poland.txt",
        history_text=(
            "capital = 10\n"
            "if = {\n"
            '\tlimit = { has_dlc = "Some DLC" }\n'
            "\tcreate_country_leader = {\n"
            '\t\tname = "Dlc Leader"\n'
            "\t\tideology = nazism\n"
            "\t}\n"
            "}\n"
        ),
    )
    _write(
        game / "common/characters/POL_characters.txt",
        "characters = {\n\tPOL_general = { name = General }\n}\n",
    )

    mod = Mod(root, hoi4_install=game)
    before = mod.get_country("POL").leader
    assert before is not None and (before.name, before.character_id) == ("Dlc Leader", "")

    mod.update_country("POL", leader_name="New Leader")
    in_session = mod.get_country("POL").leader
    assert in_session is not None and in_session.character_id == "POL_leader_1"
    mod.save(require_changes=True)

    fresh = Mod(root, hoi4_install=game)
    reloaded = fresh.get_country("POL").leader
    assert reloaded is not None
    assert (reloaded.name, reloaded.character_id) == ("New Leader", "POL_leader_1")
    assert fresh.get_country("POL").recruited_characters == []

    # A second leader edit updates POL_leader_1 instead of creating POL_leader_2.
    fresh.update_country("POL", leader_name="Second Name")
    fresh.save(require_changes=True)

    history = (root / "history/countries/POL - Poland.txt").read_text(encoding="utf-8")
    assert history.count("recruit_character = ") == 1, history
    assert "POL_leader_2" not in history
    again = Mod(root, hoi4_install=game)
    assert [cid for cid in again.list_characters("POL") if cid.startswith("POL_leader_")] == [
        "POL_leader_1"
    ]
    assert again.get_country("POL").leader is not None
    assert again.get_country("POL").leader.name == "Second Name"


# ── #380: alternate roster file does not hide inherited country leader ──────


def test_alternate_mod_roster_file_does_not_hide_inherited_country_leader(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _setup_simple_country(
        game,
        tag="DNZ",
        def_name="Danzig.txt",
        def_text="color = { 78 129 151 }\n",
        history_name="DNZ - Danzig.txt",
        history_text="capital = 85\nrecruit_character = DNZ_old\n",
    )
    _write(
        game / "common/characters/DNZ.txt",
        (
            "characters = {\n"
            "\tDNZ_old = {\n"
            '\t\tname = "Old Leader"\n'
            "\t\tportraits = { civilian = { large = GFX_portrait_DNZ_old } }\n"
            "\t\tcountry_leader = {\n"
            "\t\t\tideology = nazism\n"
            '\t\t\texpire = "1965.1.1"\n'
            "\t\t}\n"
            "\t}\n"
            "}\n"
        ),
    )

    mod = Mod(root, hoi4_install=game)
    assert mod.get_country("DNZ").leader is not None
    assert mod.get_country("DNZ").leader.character_id == "DNZ_old"

    mod.create_character(
        "DNZ",
        Character(
            id="DNZ_advisor",
            country_tag="DNZ",
            name="Advisor",
            portraits=[CharacterPortrait(channel="civilian", large="GFX_l", small="GFX_s")],
            roles=[AdvisorRole(slot="political_advisor", idea_token="DNZ_advisor")],
        ),
    )
    mod.save(require_changes=True)

    fresh = Mod(root, hoi4_install=game)
    assert fresh.get_character("DNZ_old").name == "Old Leader"
    assert fresh.get_character("DNZ_advisor").name == "Advisor"
    leader = fresh.get_country("DNZ").leader
    assert leader is not None
    assert leader.character_id == "DNZ_old"

    # Renaming the country leader must edit DNZ_old in DNZ.txt, not DNZ_advisor.
    fresh.update_country("DNZ", leader_name="New Head")
    fresh.save(require_changes=True)

    reloaded = Mod(root, hoi4_install=game)
    assert reloaded.get_country("DNZ").leader is not None
    assert (reloaded.get_country("DNZ").leader.character_id, reloaded.get_country("DNZ").leader.name) == (
        "DNZ_old",
        "New Head",
    )
    assert reloaded.get_character("DNZ_old").name == "New Head"
    assert reloaded.get_character("DNZ_advisor").name == "Advisor"
