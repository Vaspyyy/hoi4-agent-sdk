"""Regression tests for OOBs & equipment batch issues.

Covers GitHub issues:
#102, #118, #122, #165, #172, #176, #189, #192, #193, #223, #248, #249,
#263, #281, #293, #294, #303, #304, #322, #329, #330, #370, #384, #399.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from hoi4 import (
    AlreadyExistsError,
    Battalion,
    DivisionTemplate,
    DivisionUnit,
    EquipmentVariant,
    Fleet,
    Mod,
    NotFoundError,
    ParseError,
    ReadOnlyError,
    TaskForce,
)
from hoi4.oob import (
    AirWing,
    conditional_history_effect,
    find_equipment_variants,
    find_oob_references,
    remove_oob_reference,
    serialize_oob,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_country(root: Path, tag: str, history: str) -> None:
    _write(root / "common/country_tags/00_countries.txt", f'{tag} = "countries/{tag}.txt"\n')
    _write(root / f"common/countries/{tag}.txt", "color = { 10 20 30 }\n")
    _write(root / f"history/countries/{tag} - {tag}.txt", history)


# ── Issue #102: Rejected OOB updates leave mutations and inherited overrides ──


def test_issue_102_update_oob_failure_leaves_mod_oob_and_save_state_unchanged(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    _write_country(mod_root, "ABC", 'capital = 1\noob = "ABC_1936"\n')
    _write(
        mod_root / "history/units/ABC_1936.txt",
        'division_template = { name = "Infantry" regiments = { infantry = { x = 0 y = 0 } } }\n',
    )
    _write(
        mod_root / "history/units/ABC_alt.txt",
        'division_template = { name = "Original Alt" regiments = { infantry = { x = 0 y = 0 } } }\n',
    )
    mod = Mod(mod_root)
    original_templates = [t.name for t in mod.get_oob("ABC_alt").templates]
    new_template = DivisionTemplate(
        name="Rejected Template",
        battalions=[Battalion("infantry", 0, 0)],
    )

    with pytest.raises(ValueError, match="already assigns"):
        mod.update_oob("ABC_alt", templates=[new_template], assign=True)

    assert [t.name for t in mod.get_oob("ABC_alt").templates] == original_templates
    assert mod.preview() == ""

    with pytest.raises(ValueError, match="both required and excluded"):
        mod.update_oob(
            "ABC_alt",
            templates=[new_template],
            required_dlc=["Man the Guns"],
            excluded_dlc=["Man the Guns"],
        )

    assert [t.name for t in mod.get_oob("ABC_alt").templates] == original_templates
    assert mod.get_oob("ABC_alt").required_dlc == ()
    assert mod.get_oob("ABC_alt").excluded_dlc == ()

    with pytest.raises(ValueError):
        mod.update_oob("ABC_alt", templates=[new_template], country_tag="bad_tag")

    assert [t.name for t in mod.get_oob("ABC_alt").templates] == original_templates

    mod.update_oob(
        "ABC_1936",
        templates=[DivisionTemplate(name="Kept", battalions=[Battalion("infantry", 0, 0)])],
    )
    mod.save(require_changes=True)
    alt_text = (mod_root / "history/units/ABC_alt.txt").read_text(encoding="utf-8")
    assert "Rejected Template" not in alt_text
    assert "Original Alt" in alt_text


def test_issue_102_update_oob_failure_does_not_materialize_inherited_oob(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    _write_country(game_root, "ABC", 'capital = 1\noob = "ABC_1936"\n')
    _write(
        game_root / "history/units/ABC_1936.txt",
        'division_template = { name = "Infantry" regiments = { infantry = { x = 0 y = 0 } } }\n',
    )
    _write(
        game_root / "history/units/ABC_alt.txt",
        'division_template = { name = "Game Alt" regiments = { infantry = { x = 0 y = 0 } } }\n',
    )
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    mod = Mod(mod_root, hoi4_install=game_root)

    with pytest.raises(ValueError, match="already assigns"):
        mod.update_oob(
            "ABC_alt",
            templates=[DivisionTemplate(name="Rejected", battalions=[Battalion("infantry", 0, 0)])],
            country_tag="ABC",
            assign=True,
        )

    assert mod.list_oobs() == []
    assert [t.name for t in mod.get_oob("ABC_alt").templates] == ["Game Alt"]
    assert mod.preview() == ""


# ── Issue #118: Rejected equipment variant creation materializes vanilla country ──


def _make_vanilla_country_with_variant(game_root: Path) -> None:
    _write(game_root / "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(game_root / "common/countries/Germany.txt", "color = { 10 20 30 }\n")
    _write(
        game_root / "history/countries/GER - Germany.txt",
        'capital = 64\ncreate_equipment_variant = {\n\tname = "Panzer I"\n\ttype = light_tank_equipment_1\n}\n',
    )


def test_issue_118_rejected_duplicate_variant_does_not_materialize_vanilla_country(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    game_root = tmp_path / "game"
    _make_vanilla_country_with_variant(game_root)
    mod = Mod(mod_root, hoi4_install=game_root)

    with pytest.raises(AlreadyExistsError):
        mod.create_equipment_variant(
            "GER",
            EquipmentVariant(name="Panzer I", equipment_type="light_tank_equipment_1"),
        )

    assert mod.list_countries() == []
    assert mod.country_tag_conflicts("GER") == ["vanilla: GER (GER)"]
    history_path = mod.get_country("GER").history_path
    assert history_path is not None and history_path.is_relative_to(game_root)
    with pytest.raises(ReadOnlyError):
        mod.delete_country("GER")


def test_issue_118_rejected_malformed_variant_does_not_materialize_vanilla_country(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    game_root = tmp_path / "game"
    _make_vanilla_country_with_variant(game_root)
    mod = Mod(mod_root, hoi4_install=game_root)

    with pytest.raises(ParseError):
        mod.create_equipment_variant(
            "GER",
            EquipmentVariant(
                name="Panzer II",
                equipment_type="light_tank_equipment_1",
                upgrades={"bad key": 1},
            ),
        )

    assert mod.list_countries() == []
    assert mod.country_tag_conflicts("GER") == ["vanilla: GER (GER)"]
    history_path = mod.get_country("GER").history_path
    assert history_path is not None and history_path.is_relative_to(game_root)
    with pytest.raises(ReadOnlyError):
        mod.delete_country("GER")


# ── Issues #122, #248, #399: Bare string DLC conditions must not split into chars ──


def test_issues_122_248_399_bare_string_dlc_conditions_not_split(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland", capital=1)
    mod.update_country("TST", technologies={"early_ship_hull_light": 1})

    oob = mod.create_oob(
        "TST_naval",
        "TST",
        kind="naval",
        required_dlc="Man the Guns",
    )
    assert oob.required_dlc == ("Man the Guns",)
    preview = mod.preview()
    assert 'has_dlc = "Man the Guns"' in preview
    assert 'has_dlc = "M"' not in preview

    oob2 = mod.create_oob(
        "TST_naval_legacy",
        "TST",
        kind="naval",
        required_dlc="Man the Guns",
        excluded_dlc="By Blood Alone",
    )
    assert oob2.required_dlc == ("Man the Guns",)
    assert oob2.excluded_dlc == ("By Blood Alone",)

    mod.update_oob(
        "TST_naval_legacy",
        required_dlc="No Step Back",
        excluded_dlc="Man the Guns",
        assign=True,
    )
    assert mod.get_oob("TST_naval_legacy").required_dlc == ("No Step Back",)
    assert mod.get_oob("TST_naval_legacy").excluded_dlc == ("Man the Guns",)

    mod.unassign_country_oob(
        "TST",
        "TST_naval",
        kind="naval",
        required_dlc="Man the Guns",
    )
    mod.assign_country_oob(
        "TST",
        "TST_naval",
        kind="naval",
        required_dlc="Man the Guns",
    )
    refs = mod._country_oob_references(mod.get_country("TST"))
    assert any(ref.name == "TST_naval" and ref.required_dlc == ("Man the Guns",) for ref in refs)

    variant = EquipmentVariant(
        name="Test Destroyer",
        equipment_type="ship_hull_light_1",
        modules={"fixed_ship_battery_slot": "ship_light_battery_1"},
        required_dlc="Man the Guns",  # type: ignore[arg-type]
    )
    assert variant.required_dlc == ("Man the Guns",)
    mod.create_equipment_variant("TST", variant)
    preview = mod.preview()
    assert 'has_dlc = "M"' not in preview
    assert 'has_dlc = "Man the Guns"' in preview

    effect = conditional_history_effect("log = ok", required_dlc="Man the Guns")
    assert 'has_dlc = "Man the Guns"' in effect
    assert 'has_dlc = "M"' not in effect

    with pytest.raises(TypeError):
        mod.create_oob("TST_bad_bytes", "TST", required_dlc=b"Man the Guns")  # type: ignore[arg-type]


# ── Issue #165: Pending OOB deletion is not undone by a lookup before save ──


def _create_mod_with_oob(tmp_path: Path, *, with_state: bool = False) -> tuple[Path, Path]:
    mod_dir = tmp_path / "mod"
    mod = Mod(mod_dir)
    mod.create_country("TST", "Testland", capital=1)
    if with_state:
        _write(
            mod_dir / "history/states/1-State.txt",
            "state = {\n\tid = 1\n\tname = \"STATE_1\"\n\tprovinces = { 1 }\n"
            "\thistory = {\n\t\towner = TST\n\t\tadd_core_of = TST\n\t}\n}\n",
        )
    mod.create_oob(
        "TST_1936",
        "TST",
        kind="land",
        templates=[
            DivisionTemplate(
                name="Infantry",
                battalions=[Battalion("infantry", x=0, y=0)],
            ),
        ],
        divisions=[
            DivisionUnit(
                name="First Division",
                location=1,
                division_template="Infantry",
            ),
        ],
        assign=True,
    )
    mod.save(require_changes=True)
    oob_path = mod_dir / "history/units/TST_1936.txt"
    assert oob_path.is_file()
    return mod_dir, oob_path


def test_issue_165_delete_oob_before_save_is_not_resurrected_by_get_oob(tmp_path: Path) -> None:
    mod_dir, oob_path = _create_mod_with_oob(tmp_path)

    mod = Mod(mod_dir)
    mod.delete_oob("TST_1936")
    assert "TST_1936" not in mod.list_oobs()
    assert mod.get_oob("TST_1936", default=None) is None

    mod.save(require_changes=True)
    assert not oob_path.exists()


@pytest.mark.parametrize(
    ("with_state", "expected_code"),
    [
        (True, "missing_oob_reference"),
        (False, "unloaded_missing_oob_reference"),
    ],
)
def test_issue_165_delete_oob_unassign_false_reports_missing_before_save(
    tmp_path: Path,
    with_state: bool,
    expected_code: str,
) -> None:
    mod_dir, oob_path = _create_mod_with_oob(tmp_path, with_state=with_state)

    mod = Mod(mod_dir)
    mod.delete_oob("TST_1936", unassign=False)

    issues = mod.validate(stage="build")
    assert any(issue.code == expected_code for issue in issues)

    mod.validate_country_package("TST")
    mod.save(require_changes=True)
    assert not oob_path.exists()


# ── Issue #172: Multiple top-level units and air_wings blocks ──


def test_issue_172_oob_loads_and_roundtrips_multiple_units_and_air_wings_blocks(
    tmp_path: Path,
) -> None:
    source = (
        "division_template = {\r\n"
        '\tname = "Infantry"\r\n'
        "\tregiments = {\r\n"
        "\t\tinfantry = { x = 0 y = 0 }\r\n"
        "\t}\r\n"
        "}\r\n\r\n"
        "units = {\r\n"
        "\t# First units block\r\n"
        "\tdivision = {\r\n"
        '\t\tname = "1st Division"\r\n'
        "\t\tlocation = 10\r\n"
        '\t\tdivision_template = "Infantry"\r\n'
        "\t}\r\n"
        "}\r\n\r\n"
        "units = {\r\n"
        "\t# Second units block\r\n"
        "\tdivision = {\r\n"
        '\t\tname = "2nd Division"\r\n'
        "\t\tlocation = 20\r\n"
        '\t\tdivision_template = "Infantry"\r\n'
        "\t}\r\n"
        "\tfleet = {\r\n"
        '\t\tname = "Home Fleet"\r\n'
        "\t\tnaval_base = 30\r\n"
        "\t\ttask_force = {\r\n"
        '\t\t\tname = "1st Squadron"\r\n'
        "\t\t\tlocation = 30\r\n"
        "\t\t\tship = {\r\n"
        '\t\t\t\tname = "TST Destroyer"\r\n'
        "\t\t\t\tdefinition = destroyer\r\n"
        "\t\t\t\tequipment = {\r\n"
        "\t\t\t\t\tship_hull_light_1 = { amount = 1 owner = TST }\r\n"
        "\t\t\t\t}\r\n"
        "\t\t\t}\r\n"
        "\t\t}\r\n"
        "\t}\r\n"
        "}\r\n\r\n"
        "air_wings = {\r\n"
        "\t10 = {\r\n"
        '\t\tfighter_equipment_0 = { owner = "TST" amount = 24 }\r\n'
        "\t}\r\n"
        "}\r\n\r\n"
        "air_wings = {\r\n"
        "\t20 = {\r\n"
        '\t\ttac_bomber_equipment_0 = { owner = "TST" amount = 12 }\r\n'
        "\t}\r\n"
        "}\r\n"
    )
    oob_path = tmp_path / "history/units/TST_1936.txt"
    oob_path.parent.mkdir(parents=True, exist_ok=True)
    oob_path.write_bytes(b"\xef\xbb\xbf" + source.encode("utf-8"))

    mod = Mod(tmp_path)
    oob = mod.get_oob("TST_1936")

    # Unchanged serialization is identical to the loaded text (textio normalizes CRLF in memory
    # and restores BOM + CRLF on save).
    assert serialize_oob(oob) == source.replace("\r\n", "\n")
    assert [division.name for division in oob.divisions] == ["1st Division", "2nd Division"]
    assert [fleet.name for fleet in oob.fleets] == ["Home Fleet"]
    assert [(wing.location, wing.amount) for wing in oob.air_wings] == [(10, 24), (20, 12)]

    divisions = copy.deepcopy(oob.divisions)
    divisions[1].location = 25
    wings = copy.deepcopy(oob.air_wings)
    wings[1].amount = 36

    mod.update_oob("TST_1936", divisions=divisions, air_wings=wings)
    mod.save(require_changes=True)

    raw_bytes = oob_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw_bytes

    saved = raw_bytes.decode("utf-8-sig")
    assert "# First units block" in saved
    assert "# Second units block" in saved
    assert "Home Fleet" in saved

    reloaded = Mod(tmp_path).get_oob("TST_1936")
    assert [(d.name, d.location) for d in reloaded.divisions] == [
        ("1st Division", 10),
        ("2nd Division", 25),
    ]
    assert [fleet.name for fleet in reloaded.fleets] == ["Home Fleet"]
    assert [(w.location, w.amount) for w in reloaded.air_wings] == [(10, 24), (20, 36)]

    # Removing all divisions and air wings across both blocks keeps fleets and comments intact.
    mod2 = Mod(tmp_path)
    mod2.update_oob("TST_1936", divisions=[], air_wings=[])
    mod2.save(require_changes=True)
    reloaded2 = Mod(tmp_path).get_oob("TST_1936")
    assert reloaded2.divisions == []
    assert reloaded2.air_wings == []
    assert [fleet.name for fleet in reloaded2.fleets] == ["Home Fleet"]
    saved2 = oob_path.read_bytes().decode("utf-8-sig")
    assert "# First units block" in saved2
    assert "# Second units block" in saved2


# ── Issue #176: Updating an air wing rejects invalid equipment keys ──


@pytest.mark.parametrize(
    "bad_type",
    [
        "fighter_equipment # renamed",
        " fighter_equipment ",
        "a = 1 }",
    ],
)
def test_issue_176_updated_air_wing_equipment_type_rejects_invalid_key(
    tmp_path: Path,
    bad_type: str,
) -> None:
    source = (
        "air_wings = {\n"
        "\t7 = {\n"
        "\t\tfighter_equipment = { amount = 12 owner = GER }\n"
        "\t}\n"
        "}\n"
    )
    oob_path = _write(tmp_path / "history/units/air_test.txt", source)

    mod = Mod(tmp_path)
    mod.update_oob(
        "air_test",
        air_wings=[
            AirWing(location=7, equipment_type=bad_type, amount=12, owner="GER"),
        ],
    )
    with pytest.raises(ParseError):
        mod.save()
    assert oob_path.read_text(encoding="utf-8") == source

    # Also check appending a new wing at an existing location and at a new location.
    mod2 = Mod(tmp_path)
    existing = copy.deepcopy(mod2.get_oob("air_test").air_wings)
    mod2.update_oob(
        "air_test",
        air_wings=[
            *existing,
            AirWing(location=7, equipment_type=bad_type, amount=6, owner="GER"),
        ],
    )
    with pytest.raises(ParseError):
        mod2.save()
    assert oob_path.read_text(encoding="utf-8") == source

    mod3 = Mod(tmp_path)
    existing3 = copy.deepcopy(mod3.get_oob("air_test").air_wings)
    mod3.update_oob(
        "air_test",
        air_wings=[
            *existing3,
            AirWing(location=99, equipment_type=bad_type, amount=6, owner="GER"),
        ],
    )
    with pytest.raises(ParseError):
        mod3.save()
    assert oob_path.read_text(encoding="utf-8") == source


# ── Issue #189: Moving or copying loaded OOB items preserves them ──


_NAVAL_OOB_189 = """units = {
\tfleet = {
\t\tname = "Home Fleet"
\t\tnaval_base = 100
\t\ttask_force = {
\t\t\tname = "First Squadron"
\t\t\tlocation = 100
\t\t\tship = { name = "Destroyer One" definition = destroyer custom_tag = keep_one equipment = { destroyer_1 = { amount = 1 owner = ABC } } }
\t\t\tship = { name = "Cruiser Two" definition = light_cruiser equipment = { light_cruiser_1 = { amount = 1 owner = ABC } } }
\t\t}
\t\ttask_force = {
\t\t\tname = "Second Squadron"
\t\t\tlocation = 100
\t\t\tship = { name = "Submarine Alpha" definition = submarine custom_tag = keep_alpha equipment = { submarine_1 = { amount = 1 owner = ABC } } }
\t\t}
\t}
}
"""

_LAND_OOB_189 = """division_template = {
\tname = "Infantry"
\tregiments = {
\t\tinfantry = { x = 0 y = 0 }
\t}
}

units = {
\tdivision = {
\t\tname = "First Division"
\t\tlocation = 100
\t\tdivision_template = "Infantry"
\t}
\tdivision = {
\t\tname = "Second Division"
\t\tlocation = 101
\t\tdivision_template = "Infantry"
\t}
}
"""


def _setup_mod_189(tmp_path: Path, oob_text: str, *, naval: bool = False) -> Mod:
    mod_dir = tmp_path / "mod"
    oob_name = "ABC_1936_naval" if naval else "ABC_1936"
    history_stmt = f'set_naval_oob = "{oob_name}"\n' if naval else f'oob = "{oob_name}"\n'
    _write_country(mod_dir, "ABC", f"capital = 1\n{history_stmt}")
    _write(mod_dir / f"history/units/{oob_name}.txt", oob_text)
    return Mod(mod_dir)


def test_issue_189_moving_loaded_ship_to_new_task_force_preserves_ship(tmp_path: Path) -> None:
    mod = _setup_mod_189(tmp_path, _NAVAL_OOB_189, naval=True)
    fleets = copy.deepcopy(mod.get_oob("ABC_1936_naval").fleets)

    moved_ship = fleets[0].task_forces[0].ships.pop(1)
    assert moved_ship.name == "Cruiser Two"
    fleets[0].task_forces.append(
        TaskForce(name="Escort Group", location=100, ships=[moved_ship])
    )

    mod.update_oob("ABC_1936_naval", fleets=fleets)
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path / "mod").get_oob("ABC_1936_naval")
    tf_by_name = {tf.name: tf for tf in reloaded.fleets[0].task_forces}
    assert [s.name for s in tf_by_name["First Squadron"].ships] == ["Destroyer One"]
    assert [s.name for s in tf_by_name["Escort Group"].ships] == ["Cruiser Two"]


def test_issue_189_moving_loaded_ship_to_smaller_existing_task_force_preserves_ship(
    tmp_path: Path,
) -> None:
    mod = _setup_mod_189(tmp_path, _NAVAL_OOB_189, naval=True)
    fleets = copy.deepcopy(mod.get_oob("ABC_1936_naval").fleets)

    moved_ship = fleets[0].task_forces[0].ships.pop(1)
    fleets[0].task_forces[1].ships.append(moved_ship)

    mod.update_oob("ABC_1936_naval", fleets=fleets)
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path / "mod").get_oob("ABC_1936_naval")
    second_ships = [s.name for s in reloaded.fleets[0].task_forces[1].ships]
    assert second_ships == ["Submarine Alpha", "Cruiser Two"]


def test_issue_189_moving_loaded_task_force_to_new_fleet_preserves_task_force(
    tmp_path: Path,
) -> None:
    mod = _setup_mod_189(tmp_path, _NAVAL_OOB_189, naval=True)
    fleets = copy.deepcopy(mod.get_oob("ABC_1936_naval").fleets)

    moved_tf = fleets[0].task_forces.pop(1)
    fleets.append(Fleet(name="Reserve Fleet", naval_base=101, task_forces=[moved_tf]))

    mod.update_oob("ABC_1936_naval", fleets=fleets)
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path / "mod").get_oob("ABC_1936_naval")
    fleet_by_name = {f.name: f for f in reloaded.fleets}
    assert [tf.name for tf in fleet_by_name["Reserve Fleet"].task_forces] == ["Second Squadron"]
    assert [s.name for s in fleet_by_name["Reserve Fleet"].task_forces[0].ships] == [
        "Submarine Alpha"
    ]


def test_issue_189_copying_loaded_division_to_smaller_existing_oob_preserves_it(
    tmp_path: Path,
) -> None:
    mod_dir = tmp_path / "mod"
    _write_country(mod_dir, "ABC", 'capital = 1\noob = "ABC_source"\n')
    _write(mod_dir / "history/units/ABC_source.txt", _LAND_OOB_189)
    _write(
        mod_dir / "history/units/ABC_target.txt",
        """division_template = {
\tname = "Infantry"
\tregiments = {
\t\tinfantry = { x = 0 y = 0 }
\t}
}

units = {
\tdivision = {
\t\tname = "Target Guard"
\t\tlocation = 200
\t\tdivision_template = "Infantry"
\t}
}
""",
    )
    mod = Mod(mod_dir)
    source_oob = mod.get_oob("ABC_source")
    target_oob = mod.get_oob("ABC_target")

    target_divisions = [*target_oob.divisions, copy.deepcopy(source_oob.divisions[1])]
    mod.update_oob("ABC_target", divisions=target_divisions)
    mod.save(require_changes=True)

    reloaded = Mod(mod_dir).get_oob("ABC_target")
    assert [d.name for d in reloaded.divisions] == ["Target Guard", "Second Division"]


def test_issue_189_moving_index_zero_ship_between_task_forces_keeps_own_metadata(
    tmp_path: Path,
) -> None:
    mod = _setup_mod_189(tmp_path, _NAVAL_OOB_189, naval=True)
    fleets = copy.deepcopy(mod.get_oob("ABC_1936_naval").fleets)

    # Move index-0 Destroyer One into Second Squadron before Submarine Alpha.
    moved = fleets[0].task_forces[0].ships.pop(0)
    fleets[0].task_forces[1].ships.insert(0, moved)

    mod.update_oob("ABC_1936_naval", fleets=fleets)
    mod.save(require_changes=True)

    saved = (tmp_path / "mod/history/units/ABC_1936_naval.txt").read_text(encoding="utf-8")
    assert "custom_tag = keep_one" in saved
    assert "custom_tag = keep_alpha" in saved
    reloaded = Mod(tmp_path / "mod").get_oob("ABC_1936_naval")
    names = {s.name for s in reloaded.fleets[0].task_forces[1].ships}
    assert names == {"Submarine Alpha", "Destroyer One"}


# ── Issue #192: create_oob(path=...) rejects mismatched stem or folder ──


@pytest.mark.parametrize(
    "bad_path",
    [
        "history/units/extra.txt",
        "common/ABC_new.txt",
        "history/units/ABC_new.bak",
    ],
)
def test_issue_192_create_oob_rejects_mismatched_path(tmp_path: Path, bad_path: str) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Test Country")
    mod.save(require_changes=True)
    mod = Mod(tmp_path)

    with pytest.raises(ValueError):
        mod.create_oob(
            "ABC_new",
            "ABC",
            path=bad_path,
            templates=[DivisionTemplate("Infantry", battalions=[Battalion("infantry", 0, 0)])],
            divisions=[DivisionUnit(name="First", location=1, division_template="Infantry")],
        )

    assert mod.get_oob("ABC_new", default=None) is None
    assert "ABC_new" not in mod.list_oobs()
    assert mod.preview() == ""


# ── Issue #193: Rejected create_oob kind stages nothing ──


@pytest.mark.parametrize("kind", ["mixed", "bogus"])
def test_issue_193_rejected_oob_kind_stages_nothing(tmp_path: Path, kind: str) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Test Country")
    mod.save(require_changes=True)
    mod = Mod(tmp_path)
    mod.set_loc("unrelated", "Keep pending work")

    with pytest.raises(ValueError, match="Invalid OOB kind"):
        mod.create_oob("ABC_ghost", "ABC", kind=kind)  # type: ignore[arg-type]

    assert "ABC_ghost" not in mod.list_oobs()
    assert mod.get_oob("ABC_ghost", default=None) is None

    mod.save(require_changes=True)
    assert not (tmp_path / "history/units/ABC_ghost.txt").exists()
    assert mod.get_loc("unrelated") == "Keep pending work"


def test_issue_193_invalid_kind_rejected_on_update_and_assignment(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Test Country")
    mod.create_oob("ABC_1936", "ABC")

    with pytest.raises(ValueError, match="Invalid OOB kind"):
        mod.update_oob("ABC_1936", kind="mixed")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid OOB kind"):
        mod.assign_country_oob("ABC", "ABC_1936", kind="bogus")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid OOB kind"):
        mod.unassign_country_oob("ABC", "ABC_1936", kind="bogus")  # type: ignore[arg-type]


# ── Issue #223: Equivalent DLC conditions in different order conflict/match ──


def test_issue_223_same_dlc_conditions_in_another_order_conflict(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abcland")
    mod.create_oob("ABC_land", "ABC", kind="land", assign=False)
    mod.create_oob("ABC_other", "ABC", kind="land", assign=False)

    mod.assign_country_oob(
        "ABC", "ABC_land", required_dlc=("Man the Guns", "By Blood Alone")
    )

    with pytest.raises(ValueError, match="already assigns"):
        mod.assign_country_oob(
            "ABC",
            "ABC_other",
            required_dlc=("By Blood Alone", "Man the Guns"),
        )

    # Re-assigning the same OOB with reversed DLC order is an idempotent no-op.
    before = mod.get_country("ABC").raw_history
    mod.assign_country_oob(
        "ABC", "ABC_land", required_dlc=("By Blood Alone", "Man the Guns")
    )
    assert mod.get_country("ABC").raw_history == before

    # Unassigning with reversed DLC order succeeds and removes the assignment.
    mod.unassign_country_oob(
        "ABC", "ABC_land", required_dlc=("By Blood Alone", "Man the Guns")
    )
    assert mod._country_oob_references(mod.get_country("ABC")) == ()


# ── Issue #249: Uppercase technology / variant / project effects ──


def test_issue_249_uppercase_history_effects_are_recognized(tmp_path: Path) -> None:
    _write(
        tmp_path / "common/technologies/test.txt",
        "technologies = { basic_hull = { enable_equipments = { ship_hull_light_1 } } }\n",
    )
    _write(
        tmp_path / "common/special_projects/projects/naval.txt",
        "sp_sub = { PROJECT_OUTPUT = { ENABLE_EQUIPMENTS = { ship_hull_cruiser_submarine } } }\n",
    )
    mod = Mod(tmp_path)
    country = mod.create_country("ABC", "Test Country")
    country.raw_history = (
        "SET_TECHNOLOGY = { basic_hull = 1 }\n"
        'CREATE_EQUIPMENT_VARIANT = { name = "Early" type = ship_hull_light_1 }\n'
        "COMPLETE_SPECIAL_PROJECT = { PROJECT = sp:sp_sub }\n"
        'CREATE_EQUIPMENT_VARIANT = { name = "Sub" type = ship_hull_cruiser_submarine }\n'
    )

    assert len(find_equipment_variants(country.raw_history)) == 2
    assert mod._validate_equipment_variant_unlocks(country) == []
    assert "equipment_variant_chassis_not_unlocked" not in {
        finding.code for finding in mod.validate()
    }


# ── Issue #263: Updating an assigned OOB's kind replaces stale reference ──


def test_issue_263_update_oob_kind_replaces_existing_assignment(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland")
    mod.create_oob("TST_1936", "TST", templates=[DivisionTemplate("Infantry")])
    mod.save(require_changes=True)

    mod = Mod(tmp_path)
    mod.update_oob(
        "TST_1936",
        templates=[],
        fleets=[Fleet("Fleet", 100, [TaskForce("Force", 100)])],
        kind="naval",
        assign=True,
    )
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    references = [
        reference
        for reference in reloaded._country_oob_references(reloaded.get_country("TST"))
        if reference.name == "TST_1936"
    ]
    assert [reference.kind for reference in references] == ["naval"]
    assert reloaded.get_oob("TST_1936").kind == "naval"
    assert [
        issue
        for issue in reloaded.validate(stage="build")
        if issue.code == "oob_kind_mismatch"
    ] == []


# ── Issues #281 & #384: create_equipment_variant agrees with validator ──


def test_issues_281_384_create_equipment_variant_accepts_special_project_unlock(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path / "common/special_projects/projects/naval.txt",
        (
            "sp_cruiser_sub = { project_output = { enable_equipments = {\n"
            '    limit = { has_dlc = "Man the Guns" } ship_hull_cruiser_submarine } } }\n'
        ),
    )
    _write(
        tmp_path / "common/technologies/subs.txt",
        "technologies = { cruiser_subs = { enable_equipments = { ship_hull_cruiser_submarine } } }\n",
    )
    _write(
        tmp_path / "common/units/equipment/naval.txt",
        "ship_hull_cruiser_submarine = { }\n",
    )
    _write_country(
        tmp_path,
        "ABC",
        "capital = 1\ncomplete_special_project = { project = sp:sp_cruiser_sub }\n",
    )

    mod = Mod(tmp_path)
    created = mod.create_equipment_variant(
        "ABC",
        EquipmentVariant("Surcouf", "ship_hull_cruiser_submarine"),
    )
    assert created.name == "Surcouf"
    assert mod._validate_equipment_variant_unlocks(mod.get_country("ABC")) == []


def test_issues_281_384_create_equipment_variant_rejects_locked_special_project_only_chassis(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path / "common/special_projects/projects/naval.txt",
        (
            "sp_nuclear_sub = { project_output = { enable_equipments = {\n"
            '    limit = { has_dlc = "Man the Guns" } ship_hull_nuclear } } }\n'
        ),
    )
    _write(tmp_path / "common/units/equipment/subs.txt", "ship_hull_nuclear = { }\n")
    _write_country(tmp_path, "ABC", "capital = 1\n")

    mod = Mod(tmp_path)
    with pytest.raises(ValueError, match="unlocked"):
        mod.create_equipment_variant(
            "ABC",
            EquipmentVariant("Nautilus", "ship_hull_nuclear"),
        )


def test_issues_281_384_create_equipment_variant_matches_validator_on_dlc_gated_tech(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path / "common/technologies/naval.txt",
        "technologies = { basic_hull = { enable_equipments = { ship_hull_light_1 } } }\n",
    )
    _write(tmp_path / "common/units/equipment/naval.txt", "ship_hull_light_1 = { }\n")
    _write_country(
        tmp_path,
        "ABC",
        'capital = 1\nif = { limit = { has_dlc = "Man the Guns" } set_technology = { basic_hull = 1 } }\n',
    )

    mod = Mod(tmp_path)
    created = mod.create_equipment_variant(
        "ABC",
        EquipmentVariant("Everywhere", "ship_hull_light_1"),
    )
    assert created.name == "Everywhere"
    assert mod._validate_equipment_variant_unlocks(mod.get_country("ABC")) == []


# ── Issue #293: Editing battalions or support preserves unknown fields ──


def test_issue_293_editing_template_battalions_and_support_preserves_metadata(
    tmp_path: Path,
) -> None:
    source = (
        "division_template = {\n"
        '    name = "Infantry"\n'
        "    regiments = {\n"
        "        # Do not discard this note\n"
        "        infantry = { x = 0 y = 0 custom_training = veteran }\n"
        "    }\n"
        "    support = {\n"
        "        # Support comment\n"
        "        engineer = { x = 0 y = 0 custom_gear = heavy }\n"
        "    }\n"
        "}\n"
    )
    path = _write(tmp_path / "history/units/ABC_1936.txt", source)
    mod = Mod(tmp_path)
    templates = copy.deepcopy(mod.get_oob("ABC_1936").templates)
    templates[0].battalions.append(Battalion("infantry", 0, 1))
    templates[0].support.append(Battalion("recon", 0, 1))
    mod.update_oob("ABC_1936", templates=templates)
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert "custom_training = veteran" in saved
    assert "# Do not discard this note" in saved
    assert "custom_gear = heavy" in saved
    assert "# Support comment" in saved
    reloaded = Mod(tmp_path).get_oob("ABC_1936").templates[0]
    assert reloaded.battalions == [Battalion("infantry", 0, 0), Battalion("infantry", 0, 1)]
    assert reloaded.support == [Battalion("engineer", 0, 0), Battalion("recon", 0, 1)]

    # Moving a battalion and changing a support unit type also preserve unmodeled fields.
    mod2 = Mod(tmp_path)
    templates2 = copy.deepcopy(mod2.get_oob("ABC_1936").templates)
    templates2[0].battalions[0] = Battalion("infantry", 1, 0)
    templates2[0].support[0] = Battalion("artillery", 0, 0)
    mod2.update_oob("ABC_1936", templates=templates2)
    mod2.save(require_changes=True)
    saved2 = path.read_text(encoding="utf-8")
    assert "custom_training = veteran" in saved2
    assert "custom_gear = heavy" in saved2
    reloaded2 = Mod(tmp_path).get_oob("ABC_1936").templates[0]
    assert reloaded2.battalions == [Battalion("infantry", 1, 0), Battalion("infantry", 0, 1)]
    assert reloaded2.support == [Battalion("artillery", 0, 0), Battalion("recon", 0, 1)]


# ── Issue #294: Clearing DivisionUnit.name_order preserves division_name metadata ──


def test_issue_294_clearing_name_order_preserves_other_division_name_content(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path / "history/units/ABC_1936.txt",
        """units = {
    division = {
        location = 100
        division_template = "Infantry"
        division_name = {
            is_name_ordered = yes
            name_order = 2
            # Important mod-specific name metadata
            custom_name_metadata = keep
        }
    }
    division = {
        location = 101
        division_template = "Infantry"
        division_name = {
            is_name_ordered = yes
            name_order = 3
        }
    }
}
""",
    )
    mod = Mod(tmp_path)
    divisions = copy.deepcopy(mod.get_oob("ABC_1936").divisions)
    assert [d.name_order for d in divisions] == [2, 3]
    divisions[0].name_order = None
    divisions[1].name_order = None
    mod.update_oob("ABC_1936", divisions=divisions)
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert "custom_name_metadata = keep" in saved
    assert "# Important mod-specific name metadata" in saved
    assert "name_order" not in saved
    assert "is_name_ordered" not in saved
    # The second division had only modeled fields, so its division_name block was removed.
    assert saved.count("division_name") == 1
    assert [d.name_order for d in Mod(tmp_path).get_oob("ABC_1936").divisions] == [None, None]


# ── Issues #303 & #304: create_oob(overwrite=True, path=...) retires old file ──


def test_issue_303_create_oob_overwrite_with_new_path_retires_old_file(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abcland", capital=1)
    old_path = tmp_path / "history/units/ABC_1936.txt"
    new_path = tmp_path / "history/units/sub/ABC_1936.txt"
    mod.create_oob(
        "ABC_1936",
        "ABC",
        templates=[DivisionTemplate(name="Old", battalions=[Battalion("infantry", 0, 0)])],
        divisions=[DivisionUnit(name="Old Division", location=1, division_template="Old")],
    )
    mod.save(require_changes=True)
    assert old_path.is_file()
    mod.discard()

    mod.create_oob(
        "ABC_1936",
        "ABC",
        templates=[DivisionTemplate(name="New", battalions=[Battalion("infantry", 0, 0)])],
        divisions=[DivisionUnit(name="New Division", location=1, division_template="New")],
        overwrite=True,
        path="history/units/sub/ABC_1936.txt",
    )
    mod.save(require_changes=True)

    assert not old_path.exists()
    assert new_path.is_file()
    assert "New" in new_path.read_text(encoding="utf-8")


def test_issue_304_create_oob_overwrite_with_mismatched_stem_rejected(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abcland", capital=1)
    mod.create_oob("ABC_new", "ABC", templates=[DivisionTemplate(name="Old")])
    mod.save(require_changes=True)

    with pytest.raises(ValueError, match="does not match OOB name"):
        mod.create_oob(
            "ABC_new",
            "ABC",
            templates=[DivisionTemplate(name="New")],
            overwrite=True,
            path="history/units/extra.txt",
        )

    assert [t.name for t in Mod(tmp_path).get_oob("ABC_new").templates] == ["Old"]
    assert not (tmp_path / "history/units/extra.txt").exists()


# ── Issue #322: replace_path hides vanilla OOBs everywhere without base mods ──


def test_issue_322_replace_path_history_units_hides_vanilla_oobs_everywhere(
    tmp_path: Path,
) -> None:
    hoi4_install = tmp_path / "hoi4"
    mod_dir = tmp_path / "mod"

    (hoi4_install / "common").mkdir(parents=True)
    _write(
        hoi4_install / "history/units/GER_1936.txt",
        'division_template = {\n    name = "Infantry"\n    regiments = {\n'
        "        infantry = { x = 0 y = 0 }\n    }\n}\n"
        'units = {\n    division = {\n        name = "1. Division"\n'
        '        location = 1\n        division_template = "Infantry"\n    }\n}\n',
    )
    _write(
        mod_dir / "descriptor.mod",
        'name = "Total Conversion"\nreplace_path = "history/units"\n',
    )
    _write_country(mod_dir, "TST", 'capital = 1\noob = "GER_1936"\n')
    _write(
        mod_dir / "history/states/1-State.txt",
        'state = {\n    id = 1\n    name = "STATE_1"\n    provinces = { 1 }\n'
        "    history = {\n        owner = TST\n        add_core_of = TST\n    }\n}\n",
    )

    mod = Mod(mod_dir, hoi4_install=hoi4_install)

    assert mod.list_oobs(include_vanilla=True) == []
    with pytest.raises(NotFoundError):
        mod.get_oob("GER_1936")

    issues = mod.validate()
    assert any(
        issue.code == "missing_oob_reference" and issue.country_tag == "TST"
        for issue in issues
    )

    with pytest.raises(NotFoundError):
        mod.delete_oob("GER_1936")

    with pytest.raises(NotFoundError):
        mod.assign_country_oob("TST", "GER_1936", kind="naval")


# ── Issue #329: Chassis unlock validation honors limit on else branches ──


def _unlock_findings(tmp_path: Path, history: str) -> list[str]:
    _write(
        tmp_path / "common/technologies/test.txt",
        "technologies = { basic_hull = { enable_equipments = { ship_hull_light_1 } } }\n",
    )
    mod = Mod(tmp_path)
    country = mod.create_country("ABC", "Test Country")
    country.raw_history = history
    return [finding.code for finding in mod._validate_equipment_variant_unlocks(country)]


def test_issue_329_else_limit_gates_its_grants_like_else_if(tmp_path: Path) -> None:
    nested = """if = {{
    limit = {{ NOT = {{ has_dlc = "Man the Guns" }} }}
    set_country_flag = legacy_navy
    {branch} = {{
        limit = {{ has_dlc = "By Blood Alone" }}
        set_technology = {{ basic_hull = 1 }}
    }}
}}
create_equipment_variant = {{ name = "Split Class" type = ship_hull_light_1 }}
"""
    as_else_if = _unlock_findings(tmp_path / "else_if", nested.format(branch="else_if"))
    as_else = _unlock_findings(tmp_path / "else", nested.format(branch="else"))

    assert as_else_if == ["equipment_variant_chassis_not_unlocked"]
    assert as_else == as_else_if

    sibling = """if = {
    limit = { NOT = { has_dlc = "Man the Guns" } }
    set_country_flag = legacy_navy
}
else = {
    limit = { has_dlc = "By Blood Alone" }
    set_technology = { basic_hull = 1 }
}
create_equipment_variant = { name = "Split Class" type = ship_hull_light_1 }
"""
    assert _unlock_findings(tmp_path / "sibling", sibling) == [
        "equipment_variant_chassis_not_unlocked"
    ]

    without_limit = """if = {
    limit = { NOT = { has_dlc = "Man the Guns" } }
    set_country_flag = legacy_navy
    else = {
        set_technology = { basic_hull = 1 }
    }
}
create_equipment_variant = { name = "Split Class" type = ship_hull_light_1 }
"""
    assert _unlock_findings(tmp_path / "no_limit", without_limit) == []


# ── Issue #370: Deleting an OOB with repeated identical references ──


def test_issue_370_delete_oob_removes_every_identical_reference(tmp_path: Path) -> None:
    _write_country(
        tmp_path,
        "ABC",
        "capital = 1\n"
        "if = {\n"
        "\tlimit = { has_war = yes }\n"
        '\toob = "ABC_1936"\n'
        "}\n"
        "if = {\n"
        "\tlimit = { has_war = no }\n"
        '\toob = "ABC_1936"\n'
        "}\n",
    )
    _write(
        tmp_path / "history/units/ABC_1936.txt",
        'units = {\n\tdivision = {\n\t\tname = "First"\n'
        "\t\tlocation = 1\n"
        '\t\tdivision_template = "Infantry"\n'
        "\t}\n}\n",
    )

    mod = Mod(tmp_path)
    country = mod.get_country("ABC")
    assert [ref.name for ref in mod._country_oob_references(country)] == [
        "ABC_1936",
        "ABC_1936",
    ]

    mod.delete_oob("ABC_1936")

    assert [
        ref for ref in mod._country_oob_references(country) if ref.name == "ABC_1936"
    ] == []
    mod.save(require_changes=True)
    assert not (tmp_path / "history/units/ABC_1936.txt").exists()
    reloaded = Mod(tmp_path)
    assert [
        ref
        for ref in reloaded._country_oob_references(reloaded.get_country("ABC"))
        if ref.name == "ABC_1936"
    ] == []


# ── Issue #330: Nested else block limit DLC conditions in OOB/variant walkers ──


def test_issue_330_nested_else_limit_adds_dlc_conditions_for_variants_and_oobs() -> None:
    variant_history = """if = {
    limit = { NOT = { has_dlc = "Man the Guns" } }
    set_country_flag = legacy_navy
    else = {
        limit = { has_dlc = "By Blood Alone" }
        create_equipment_variant = { name = "Split Class" type = destroyer_1 }
    }
}
"""
    variants = find_equipment_variants(variant_history)
    assert len(variants) == 1
    assert set(variants[0].required_dlc) == {"Man the Guns", "By Blood Alone"}
    assert variants[0].excluded_dlc == ()

    oob_history = """if = {
    limit = { NOT = { has_dlc = "Man the Guns" } }
    set_country_flag = legacy_navy
    else = {
        limit = { has_dlc = "By Blood Alone" }
        set_naval_oob = "ABC_naval_bba"
    }
}
"""
    references = [
        ref for ref in find_oob_references(oob_history) if ref.name == "ABC_naval_bba"
    ]
    assert len(references) == 1
    assert set(references[0].required_dlc) == {"Man the Guns", "By Blood Alone"}
    assert references[0].excluded_dlc == ()

    updated, removed = remove_oob_reference(oob_history, references[0])
    assert removed is True
    assert find_oob_references(updated) == ()

    plain_else_history = """if = {
    limit = { NOT = { has_dlc = "Man the Guns" } }
    set_country_flag = legacy_navy
    else = {
        create_equipment_variant = { name = "Split Class" type = destroyer_1 }
    }
}
"""
    plain_variants = find_equipment_variants(plain_else_history)
    assert len(plain_variants) == 1
    assert plain_variants[0].required_dlc == ("Man the Guns",)
    assert plain_variants[0].excluded_dlc == ()

    chained_history = """if = {
    limit = { NOT = { has_dlc = "Man the Guns" } }
    set_naval_oob = "ABC_legacy"
    else = {
        limit = { has_dlc = "By Blood Alone" }
        set_naval_oob = "ABC_mtg_bba"
        else = {
            set_naval_oob = "ABC_mtg_only"
        }
    }
}
"""
    by_name = {ref.name: ref for ref in find_oob_references(chained_history)}
    assert by_name["ABC_legacy"].required_dlc == ()
    assert by_name["ABC_legacy"].excluded_dlc == ("Man the Guns",)
    assert set(by_name["ABC_mtg_bba"].required_dlc) == {
        "Man the Guns",
        "By Blood Alone",
    }
    assert by_name["ABC_mtg_bba"].excluded_dlc == ()
    assert by_name["ABC_mtg_only"].required_dlc == ("Man the Guns",)
    assert by_name["ABC_mtg_only"].excluded_dlc == ("By Blood Alone",)

    sibling_history = """if = {
    limit = { NOT = { has_dlc = "Man the Guns" } }
    set_country_flag = legacy_navy
}
else = {
    limit = { has_dlc = "By Blood Alone" }
    create_equipment_variant = { name = "Sibling Split" type = destroyer_1 }
}
"""
    sibling_variants = find_equipment_variants(sibling_history)
    assert len(sibling_variants) == 1
    assert set(sibling_variants[0].required_dlc) == {
        "Man the Guns",
        "By Blood Alone",
    }
    assert sibling_variants[0].excluded_dlc == ()
