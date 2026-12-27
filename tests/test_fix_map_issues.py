"""Regression tests for map subsystem issues (#73, #100, #134, #143 map part,
#182 map part, #183, #211, #231, #260, #264, #273, #275, #280, #295, #351,
#353 map part, #365, #366).
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from hoi4 import Mod
from hoi4.localisation import parse_localization_files
from hoi4.map_editing import (
    StrategicRegion,
    list_ints,
    parse_map_buildings,
    parse_railways,
    parse_strategic_regions,
    parse_supply_nodes,
    split_province_buildings,
    validate_map_consistency,
)
from hoi4.map_render import (
    load_country_colors,
    load_map_state_data,
    render_political_map,
)
from hoi4.map_topology import load_province_grid


def _write(root: Path, relative: str, text: str) -> Path:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def _write_state(
    root: Path,
    state_id: int,
    provinces: tuple[int, ...],
    *,
    owner: str,
    victory_points: str = "",
) -> None:
    vp_line = f" victory_points = {{ {victory_points} }}\n" if victory_points else ""
    _write(
        root,
        f"history/states/{state_id}-State.txt",
        (
            "state = {\n"
            f" id = {state_id}\n"
            f' name = "STATE_{state_id}"\n'
            " state_category = rural\n"
            f" history = {{ owner = {owner} add_core_of = {owner}\n{vp_line} }}\n"
            f" provinces = {{ {' '.join(str(value) for value in provinces)} }}\n"
            "}\n"
        ),
    )


# ── Issue #73: unknown pixels exclude enclosed foreign components ────


@pytest.mark.parametrize("include_null_row", [False, True])
def test_issue_73_foreign_component_touching_unknown_pixel_is_not_enclosed(
    tmp_path: Path,
    include_null_row: bool,
) -> None:
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")

    colors = {
        1: (10, 10, 10),  # ABC land
        2: (20, 20, 20),  # DEF land
        5: (50, 50, 90),  # sea
    }
    unknown_rgb = (250, 240, 230)
    rows: list[str] = []
    if include_null_row:
        rows.append("0;0;0;0;land;false;unknown;0")
    rows.extend(
        [
            f"1;{colors[1][0]};{colors[1][1]};{colors[1][2]};land;false;plains;1",
            f"2;{colors[2][0]};{colors[2][1]};{colors[2][2]};land;false;plains;1",
            f"5;{colors[5][0]};{colors[5][1]};{colors[5][2]};sea;false;ocean;0",
        ]
    )
    _write(tmp_path, "map/definition.csv", "\n".join(rows) + "\n")

    image = Image.new("RGB", (9, 7), colors[5])
    pixels = image.load()
    assert pixels is not None
    for x in range(1, 7):
        for y in range(1, 6):
            pixels[x, y] = colors[1]
    pixels[3, 3] = colors[2]
    # Adjacent unrecognized color touches DEF province 2 on its eastern edge.
    pixels[4, 3] = unknown_rgb
    image.save(tmp_path / "map" / "provinces.bmp")

    _write_state(tmp_path, 1, (1,), owner="ABC")
    _write_state(tmp_path, 2, (2,), owner="DEF")

    mod = Mod(tmp_path)
    mod.create_country("ABC", "Topologia", capital=1)

    assert mod.find_enclosed_foreign_states("ABC") == ()

    # When the unknown pixel is replaced with ABC land, province 2 is enclosed.
    mod_closed = tmp_path / "closed"
    _write(mod_closed, "map/definition.csv", "\n".join(rows) + "\n")
    pixels[4, 3] = colors[1]
    image.save(mod_closed / "map" / "provinces.bmp")
    _write_state(mod_closed, 1, (1,), owner="ABC")
    _write_state(mod_closed, 2, (2,), owner="DEF")
    closed = Mod(mod_closed)
    closed.create_country("ABC", "Topologia", capital=1)
    assert [c.state_ids for c in closed.find_enclosed_foreign_states("ABC")] == [(2,)]

    # East-west seam contact with an unknown pixel also prevents enclosure.
    seam = tmp_path / "seam"
    _write(seam, "map/definition.csv", "\n".join(rows) + "\n")
    seam_img = Image.new("RGB", (5, 5), colors[5])
    sp = seam_img.load()
    assert sp is not None
    for x in range(5):
        for y in range(1, 4):
            sp[x, y] = colors[1]
    sp[0, 2] = colors[2]
    sp[4, 2] = unknown_rgb
    seam_img.save(seam / "map" / "provinces.bmp")
    _write_state(seam, 1, (1,), owner="ABC")
    _write_state(seam, 2, (2,), owner="DEF")
    seam_mod = Mod(seam)
    seam_mod.create_country("ABC", "Topologia", capital=1)
    assert seam_mod.find_enclosed_foreign_states("ABC") == ()


# ── Issue #183: lake adjacency is not coastal ────────────────────────


def test_issue_183_enclave_bordering_inland_lake_is_reported_enclosed(tmp_path: Path) -> None:
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")

    colors = {
        1: (10, 10, 10),   # land (ABC)
        2: (20, 20, 20),   # land (DEF, completely surrounded by ABC + inland lake)
        3: (30, 30, 100),  # inland lake surrounded by ABC + DEF
        4: (40, 40, 40),   # land (GHI, touches sea on outer edge)
        5: (50, 50, 90),   # sea
    }
    rows = [
        f"1;{colors[1][0]};{colors[1][1]};{colors[1][2]};land;false;plains;1",
        f"2;{colors[2][0]};{colors[2][1]};{colors[2][2]};land;false;plains;1",
        f"3;{colors[3][0]};{colors[3][1]};{colors[3][2]};lake;false;lakes;1",
        f"4;{colors[4][0]};{colors[4][1]};{colors[4][2]};land;false;plains;1",
        f"5;{colors[5][0]};{colors[5][1]};{colors[5][2]};sea;false;ocean;0",
    ]
    _write(tmp_path, "map/definition.csv", "\n".join(rows) + "\n")

    image = Image.new("RGB", (9, 7), colors[5])
    pixels = image.load()
    assert pixels is not None
    for x in range(1, 7):
        for y in range(1, 6):
            pixels[x, y] = colors[1]
    pixels[3, 3] = colors[2]
    pixels[4, 3] = colors[3]
    pixels[7, 3] = colors[4]
    image.save(tmp_path / "map" / "provinces.bmp")

    _write_state(tmp_path, 1, (1,), owner="ABC")
    _write_state(tmp_path, 2, (2,), owner="DEF")
    _write_state(tmp_path, 3, (4,), owner="GHI")

    mod = Mod(tmp_path)
    mod.create_country("ABC", "Topologia", capital=1)

    components = mod.find_enclosed_foreign_states("ABC")
    assert len(components) == 1
    assert components[0].state_ids == (2,)
    assert components[0].province_ids == (2,)
    assert components[0].land_province_count == 1


# ── Issue #264: split states do not bridge disconnected provinces ────


def test_issue_264_split_state_does_not_connect_other_states(tmp_path: Path) -> None:
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")

    colors = {i: (i * 20, i * 20, i * 20) for i in range(1, 6)}
    _write(
        tmp_path,
        "map/definition.csv",
        "\n".join(
            f"{i};{r};{g};{b};{'sea' if i == 5 else 'land'};false;plains;1"
            for i, (r, g, b) in colors.items()
        )
        + "\n",
    )
    image = Image.new("RGB", (10, 3), colors[5])
    for x, province in [(1, 1), (2, 2), (6, 3), (7, 4)]:
        image.putpixel((x, 1), colors[province])
    image.save(tmp_path / "map" / "provinces.bmp")

    _write_state(tmp_path, 1, (1,), owner="ABC")
    _write_state(tmp_path, 2, (2, 3), owner="ABC")
    _write_state(tmp_path, 3, (4,), owner="ABC")

    mod = Mod(tmp_path)
    mod.create_country("ABC", "Example", capital=1)

    components = mod.find_disconnected_states("ABC")
    assert [component.province_ids for component in components] == [(3, 4)]
    assert [component.state_ids for component in components] == [(2, 3)]


def test_issue_264_split_capital_state_anchors_on_victory_point(tmp_path: Path) -> None:
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")

    colors = {i: (i * 20, i * 20, i * 20) for i in range(1, 6)}
    _write(
        tmp_path,
        "map/definition.csv",
        "\n".join(
            f"{i};{r};{g};{b};{'sea' if i == 5 else 'land'};false;plains;1"
            for i, (r, g, b) in colors.items()
        )
        + "\n",
    )
    image = Image.new("RGB", (10, 3), colors[5])
    # Island A: province 1 (capital VP=10); Island B: provinces 2, 3, 4
    for x, province in [(1, 1), (5, 2), (6, 3), (7, 4)]:
        image.putpixel((x, 1), colors[province])
    image.save(tmp_path / "map" / "provinces.bmp")

    _write_state(tmp_path, 1, (1, 2, 3), owner="ABC", victory_points="1 10")
    _write_state(tmp_path, 2, (4,), owner="ABC")

    mod = Mod(tmp_path)
    mod.create_country("ABC", "Example", capital=1)

    components = mod.find_disconnected_states("ABC")
    assert [component.province_ids for component in components] == [(2, 3, 4)]
    assert [component.state_ids for component in components] == [(1, 2)]


# ── Issue #134: non-finite map building coordinates ──────────────────


def test_issue_134_parse_map_buildings_rejects_non_finite_coordinates(tmp_path: Path) -> None:
    text = (
        "1;infrastructure;100.00;200.00;50.00;0.00;0\n"
        "2;arms_factory;nan;nan;nan;0.00;0\n"
        "3;dockyard;inf;inf;inf;0.00;5\n"
        "4;bunker;1.0;2.0;3.0;-inf;0\n"
        "5;bunker;1e400;2.0;3.0;0.0;0\n"
    )
    buildings, malformed = parse_map_buildings(text)
    assert [entry.state_id for entry in buildings] == [1]
    assert malformed == [1, 2, 3, 4]

    mod_root = tmp_path / "mod"
    _write(mod_root, "descriptor.mod", 'name="Test"\n')
    _write(mod_root, "map/buildings.txt", text)
    mod = Mod(mod_root)

    assert [entry.state_id for entry in mod.list_map_buildings()] == [1]
    codes = {issue.code for issue in mod.validate()}
    assert "malformed_map_building" in codes

    # A file with only a non-finite row returns no removable entries.
    nan_only = tmp_path / "nan_only"
    _write(nan_only, "descriptor.mod", 'name="Test"\n')
    _write(nan_only, "map/buildings.txt", "2;arms_factory;nan;nan;nan;0.00;0\n")
    assert Mod(nan_only).list_map_buildings() == []


def test_issue_134_province_grid_handles_non_finite_coordinates(tmp_path: Path) -> None:
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")

    _write(tmp_path, "map/definition.csv", "1;10;20;30;land;false;plains;1\n")
    Image.new("RGB", (4, 4), (10, 20, 30)).save(tmp_path / "map" / "provinces.bmp")

    grid = load_province_grid(tmp_path, None)
    assert grid.province_at(float("nan"), 1.0) is None
    assert grid.province_at(1.0, float("inf")) is None
    assert grid.province_at(1.0, 1.0) == 1


# ── Issue #143 (map parser part): digit-like Unicode tokens ──────────


@pytest.mark.parametrize("token", ["\u00b2", "\u2082", "\u0661"])
def test_issue_143_map_parsers_handle_unicode_digit_like_tokens(
    tmp_path: Path, token: str
) -> None:
    railways, malformed = parse_railways(f"2 3 1 2 3\n{token} 2 1 2\n")
    assert [railway.level for railway in railways] == [2]
    assert malformed == [1]

    nodes = parse_supply_nodes(f"1 12\n1 {token}\n")
    assert nodes == [(0, 12)]

    assert list_ints(f"1 {token} 2") == [1, 2]
    kept, moved = split_province_buildings(f"{token} = {{ bunker = 1 }}\n1 = {{ bunker = 2 }}", [1])
    assert f"{token} = {{ bunker = 1 }}" in kept
    assert moved == [(1, "1 = { bunker = 2 }")]
    assert parse_strategic_regions(
        f'strategic_region = {{ id = {token} name = "X" provinces = {{ 1 }} }}', "x.txt"
    ) == []

    _write(tmp_path, "descriptor.mod", 'name = "test"\n')
    _write(tmp_path, "map/railways.txt", f"2 3 1 2 3\n{token} 2 1 2\n")
    _write(tmp_path, "map/supply_nodes.txt", f"1 12\n1 {token}\n")
    mod = Mod(tmp_path)
    assert [railway.level for railway in mod.list_railways()] == [2]
    assert mod.list_supply_nodes() == [12]
    with pytest.raises(ValueError, match="manpower"):
        mod.create_state([1], name="Bad", manpower=token)


# ── Issue #211: repeated province inside one state or region ─────────


def test_issue_211_repeated_province_in_one_state_or_region() -> None:
    issues_same_state = validate_map_consistency(
        province_types={1: "land", 2: "land"},
        state_provinces={1: [1, 1], 2: [2]},
        state_paths={1: "history/states/1-a.txt", 2: "history/states/2-b.txt"},
        regions=[StrategicRegion(1, "R1", (1, 1, 2), "map/strategicregions/1.txt")],
        supply_nodes=None,
        railways=None,
        buildings=None,
    )
    assert not [i for i in issues_same_state if i.code == "province_in_multiple_states"]
    assert not [
        i for i in issues_same_state if i.code == "province_in_multiple_strategic_regions"
    ]

    issues_two_states = validate_map_consistency(
        province_types={1: "land", 2: "land"},
        state_provinces={1: [1], 2: [1]},
        state_paths={1: "history/states/1-a.txt", 2: "history/states/2-b.txt"},
        regions=[
            StrategicRegion(1, "R1", (1,), "map/strategicregions/1.txt"),
            StrategicRegion(2, "R2", (1, 2), "map/strategicregions/2.txt"),
        ],
        supply_nodes=None,
        railways=None,
        buildings=None,
    )
    assert [i.code for i in issues_two_states if i.code == "province_in_multiple_states"] == [
        "province_in_multiple_states"
    ]
    assert [
        i.code for i in issues_two_states if i.code == "province_in_multiple_strategic_regions"
    ] == ["province_in_multiple_strategic_regions"]


# ── Issue #231: set_railway_level() no-op stages nothing ─────────────


def test_issue_231_set_railway_level_noop_does_not_override_inherited_file(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    _write(game, "map/railways.txt", "3 2 1 2\n")
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    mod = Mod(mod_root, hoi4_install=game)

    railway = mod.list_railways()[0]
    mod.set_railway_level(railway, railway.level)

    assert mod.preview() == ""
    result = mod.save()
    assert result.written_files == []
    assert not (mod_root / "map" / "railways.txt").exists()

    # Changing to a different level still stages and saves the override.
    mod.set_railway_level(railway, 4)
    assert mod.preview() != ""
    saved = mod.save(require_changes=True)
    assert len(saved.written_files) == 1
    assert (mod_root / "map" / "railways.txt").read_text(encoding="utf-8") == "4 2 1 2\n"

    # A no-op on a mod-owned railways.txt also stages nothing.
    fresh = Mod(mod_root, hoi4_install=game)
    mod_railway = fresh.list_railways()[0]
    fresh.set_railway_level(mod_railway, mod_railway.level)
    assert fresh.preview() == ""
    assert not fresh._dirty


# ── Issues #260 & #280: political map country colors precedence ──────


def test_issue_260_load_country_colors_respects_mod_definition_override_without_tag_file(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    _write(game, "common/country_tags/00_tags.txt", 'POL = "countries/Poland.txt"\n')
    _write(
        game,
        "common/countries/Poland.txt",
        "graphical_culture = western_european_gfx\n"
        "graphical_culture_2d = western_european_2d\n"
        "color = { 10 20 30 }\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.update_country("POL", color=(9, 9, 9))
    mod.save(require_changes=True)

    assert Mod(mod_root, hoi4_install=game).get_country("POL").color == (9, 9, 9)
    assert load_country_colors(mod_root, game)["POL"] == (9, 9, 9)


def test_issue_280_load_country_colors_precedence_and_replace_path(tmp_path: Path) -> None:
    vanilla = tmp_path / "game"
    mod_root = tmp_path / "mod"
    _write(
        vanilla,
        "common/country_tags/00_tags.txt",
        'ABC = "countries/ABC.txt"\nDEF = "countries/DEF.txt"\n',
    )
    _write(vanilla, "common/countries/ABC.txt", "color = { 1 2 3 }\n")
    _write(vanilla, "common/countries/DEF.txt", "color = { 14 15 16 }\n")
    _write(
        vanilla,
        "common/countries/colors.txt",
        "ABC = { color = rgb { 4 5 6 } }\nDEF = { color = rgb { 7 8 9 } }\n",
    )

    # Case 1: Mod overrides definition without replacing colors.txt; vanilla colors.txt wins.
    _write(mod_root, "common/country_tags/00_mod_tags.txt", 'ABC = "countries/ABC.txt"\n')
    _write(mod_root, "common/countries/ABC.txt", "color = { 10 20 30 }\n")
    mod = Mod(mod_root, hoi4_install=vanilla)
    assert load_country_colors(mod_root, vanilla)["ABC"] == mod.get_country("ABC").color == (4, 5, 6)

    # Case 2: Mod ships partial colors.txt omitting DEF; DEF falls back to DEF.txt.
    _write(mod_root, "common/countries/colors.txt", "ABC = { color = rgb { 11 22 33 } }\n")
    mod = Mod(mod_root, hoi4_install=vanilla)
    assert load_country_colors(mod_root, vanilla)["DEF"] == mod.get_country("DEF").color == (
        14,
        15,
        16,
    )
    assert load_country_colors(mod_root, vanilla)["ABC"] == (11, 22, 33)

    # Case 3: replace_path = "common/countries" hides vanilla definitions and colors.txt.
    replaced = tmp_path / "mod_replaced"
    _write(replaced, "descriptor.mod", 'replace_path = "common/countries"\n')
    assert "ABC" not in load_country_colors(replaced, vanilla)
    assert "DEF" not in load_country_colors(replaced, vanilla)

    # Case 4: Same-named mod tag file shadows vanilla tag file.
    shadowed = tmp_path / "mod_shadowed"
    _write(shadowed, "common/country_tags/00_tags.txt", 'ABC = "countries/ABC.txt"\n')
    _write(shadowed, "common/countries/colors.txt", "")
    colors = load_country_colors(shadowed, vanilla)
    assert colors == {"ABC": (1, 2, 3)}


# ── Issue #295: shadowed deleted states in map_render ────────────────


def test_issue_295_shadowed_deleted_state_removed_from_state_data_and_render(
    tmp_path: Path,
) -> None:
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")

    vanilla = tmp_path / "game"
    mod = tmp_path / "mod"
    _write(
        vanilla,
        "history/states/1-Alpha.txt",
        'state = { id = 1 name = "STATE_1" provinces = { 1 } history = { owner = AAA } }\n',
    )
    _write(
        vanilla,
        "history/states/2-Beta.txt",
        'state = { id = 2 name = "STATE_2" provinces = { 2 } history = { owner = BBB } }\n',
    )
    _write(
        mod,
        "history/states/1-Alpha.txt",
        "# State 1 was removed by hoi4-agent-sdk map editing.\n"
        "# This empty file shadows the inherited definition.\n",
    )

    data = load_map_state_data(mod, vanilla)
    assert 0 not in data.names
    assert 0 not in data.owners
    assert 1 not in data.owners
    assert 1 not in data.names
    assert 1 not in data.province_to_state
    assert data.owners == {2: "BBB"}
    assert data.names == {2: "STATE_2"}
    assert data.province_to_state == {2: 2}

    _write(
        mod,
        "common/countries/colors.txt",
        "AAA = { color = rgb { 12 34 56 } }\nBBB = { color = rgb { 65 43 21 } }\n",
    )
    definition = _write(mod, "definition.csv", "1;10;20;30;land;false\n2;40;50;60;land;false\n")
    bitmap = mod / "provinces.bmp"
    Image.fromarray(np.array([[[10, 20, 30], [40, 50, 60]]], dtype=np.uint8)).save(bitmap)

    result = render_political_map(bitmap, definition, mod, hoi4_install=vanilla, draw_borders=False)
    assert result.state_count == 1
    assert result.country_count == 1
    assert result.pixels[0, 0].tolist() == [30, 80, 160]
    assert result.pixels[0, 1].tolist() == [65, 43, 21]

    # End-to-end with SDK state deletion via move_provinces(..., delete_empty_states=True).
    mod2 = tmp_path / "mod2"
    mod2.mkdir()
    editor = Mod(mod2, hoi4_install=vanilla)
    editor.move_provinces([1], 2, delete_empty_states=True, reassign_map_buildings=False)
    editor.save(require_changes=True)
    reloaded_data = load_map_state_data(mod2, vanilla)
    assert reloaded_data.owners == {2: "BBB"}
    assert reloaded_data.province_to_state == {1: 2, 2: 2}
    assert 1 not in reloaded_data.names


# ── Issue #351: repeated province building blocks preserved ──────────


def test_issue_351_move_provinces_keeps_all_repeated_building_blocks(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "history/states/1-source.txt",
        "state = { id = 1 name = STATE_1 provinces = { 1 2 } "
        "history = { owner = ABC buildings = { "
        "1 = { naval_base = 2 } 1 = { coastal_bunker = 3 } } } }\n",
    )
    _write(
        tmp_path,
        "history/states/2-target.txt",
        "state = { id = 2 name = STATE_2 provinces = { 3 } "
        "history = { owner = ABC } }\n",
    )
    mod = Mod(tmp_path)
    report = mod.move_provinces([1], 2, reassign_map_buildings=False)
    assert report.moved_province_buildings == (1,)
    mod.save(require_changes=True)

    fresh = Mod(tmp_path)
    source = fresh.get_state(1)
    target = fresh.get_state(2)
    assert source.provinces == [2]
    assert target.provinces == [3, 1]
    assert "naval_base = 2" in target.buildings
    assert "coastal_bunker = 3" in target.buildings
    assert target.buildings.index("naval_base = 2") < target.buildings.index("coastal_bunker = 3")


# ── Issues #100, #273, #366: generated map buildings.txt ─────────────


def test_issue_100_273_366_generated_map_buildings_pass_validation(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("scipy")

    from hoi4.mapgen import (
        OCEAN_COLOR,
        MapGenerationConfig,
        TotalConversionProfile,
        generate_and_export_map,
    )

    array = np.full((32, 64, 3), 200, dtype=np.uint8)
    array[:16] = OCEAN_COLOR
    mod_root = tmp_path / "generated_map"
    generate_and_export_map(
        Image.fromarray(array, mode="RGB"),
        mod_root,
        config=MapGenerationConfig(
            land_territories=3,
            ocean_territories=2,
            land_provinces=8,
            ocean_provinces=4,
            seed=44,
        ),
    )

    mod = Mod(mod_root)
    building_errors = [
        issue
        for issue in mod.validate(stage="build")
        if issue.code in {
            "malformed_map_building",
            "map_building_unknown_state",
            "map_building_unknown_province",
        }
    ]
    assert building_errors == []

    province_types: dict[int, str] = {}
    with (mod_root / "map" / "definition.csv").open(encoding="utf-8") as handle:
        for row in csv.reader(handle, delimiter=";"):
            if row and row[0].isdigit():
                province_types[int(row[0])] = row[4]

    buildings, malformed = parse_map_buildings(
        (mod_root / "map" / "buildings.txt").read_text(encoding="utf-8")
    )
    assert malformed == []
    assert buildings
    naval_spawns = [entry for entry in buildings if entry.building == "naval_base_spawn"]
    assert naval_spawns
    for entry in buildings:
        if entry.building in {
            "arms_factory",
            "industrial_complex",
            "air_base",
            "rocket_site_spawn",
            "coastal_bunker",
        }:
            assert entry.adjacent_sea_province == 0
        else:
            assert entry.building == "naval_base_spawn"
            assert entry.adjacent_sea_province > 0
            assert province_types.get(entry.adjacent_sea_province) == "sea"

    # Also verify exact #366 total-conversion setup produces zero build-stage errors.
    tc_root = tmp_path / "tc_map"
    land_image = Image.new("RGB", (64, 32), OCEAN_COLOR)
    for y in range(4, 28):
        for x in range(4, 36):
            land_image.putpixel((x, y), (255, 255, 255))
    generate_and_export_map(
        land_image,
        tc_root,
        config=MapGenerationConfig(
            land_territories=3,
            ocean_territories=2,
            land_provinces=6,
            ocean_provinces=4,
            seed=1,
        ),
        total_conversion=TotalConversionProfile(),
    )
    tc_errors = [issue for issue in Mod(tc_root).validate(stage="build") if issue.severity == "error"]
    assert tc_errors == []


# ── Issue #275: generated state and supply area localisation ─────────


def test_issue_275_generated_states_and_supply_area_are_localised(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("scipy")

    from hoi4.mapgen import OCEAN_COLOR, MapGenerationConfig, generate_and_export_map

    array = np.full((32, 64, 3), 200, dtype=np.uint8)
    array[:16] = OCEAN_COLOR
    generate_and_export_map(
        Image.fromarray(array, mode="RGB"),
        tmp_path,
        config=MapGenerationConfig(
            land_territories=3,
            ocean_territories=2,
            land_provinces=8,
            ocean_provinces=4,
            seed=44,
        ),
    )

    state_ids = [int(path.stem) for path in sorted((tmp_path / "history" / "states").glob("*.txt"))]
    assert state_ids

    entries, _ = parse_localization_files(sorted((tmp_path / "localisation").rglob("*.yml")))
    missing = [f"STATE_{state_id}" for state_id in state_ids if f"STATE_{state_id}" not in entries]
    assert missing == []
    assert "SUPPLYAREA_1" in entries

    mod = Mod(tmp_path)
    name_map = mod.get_state_name_map()
    for state_id in state_ids:
        assert name_map[state_id] != f"STATE_{state_id}"


# ── Issue #365: generated supply nodes and centers avoid lakes ───────


def test_issue_365_generated_centers_and_supply_nodes_stay_on_land(tmp_path: Path) -> None:
    Image = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")
    pytest.importorskip("scipy")

    from hoi4.mapgen import (
        LAKE_COLOR,
        MapGenerationConfig,
        export_buildings_txt,
        export_railways_txt,
        export_states,
        export_supply_nodes,
        generate_and_export_map,
    )

    source = Image.new("RGB", (32, 32), (200, 200, 200))
    for x in range(15, 17):
        for y in range(15, 17):
            source.putpixel((x, y), LAKE_COLOR)

    generated = generate_and_export_map(
        source,
        tmp_path,
        config=MapGenerationConfig(
            land_territories=1,
            ocean_territories=0,
            land_provinces=3,
            ocean_provinces=0,
            seed=7,
        ),
    )
    province_types = {
        int(province["province_id"].removeprefix("PRV")): province["province_type"]
        for province in generated.provinces.metadata
    }
    nodes = (tmp_path / "map" / "supply_nodes.txt").read_text(encoding="utf-8").splitlines()
    assert [province_types[int(line.split()[1])] for line in nodes] == ["land"]

    mod = Mod(tmp_path)
    state = mod.get_state(1)
    vp_province = int(state.victory_points.split()[0])
    assert province_types[vp_province] == "land"
    errors = [issue for issue in mod.validate(stage="build") if issue.severity == "error"]
    assert errors == []

    # Direct exporter calls also skip lake provinces even when listed first.
    direct = tmp_path / "direct"
    provinces = [
        {"province_id": 1, "province_type": "lake", "x": 5.0, "y": 5.0},
        {"province_id": 2, "province_type": "land", "x": 10.0, "y": 10.0},
        {"province_id": 3, "province_type": "land", "x": 20.0, "y": 10.0},
    ]
    territories = [
        {"territory_id": 1, "territory_type": "land", "province_ids": [1, 2]},
        {"territory_id": 2, "territory_type": "land", "province_ids": [3]},
    ]
    export_supply_nodes(provinces, territories, direct / "supply_nodes.txt")
    assert (direct / "supply_nodes.txt").read_text(encoding="utf-8") == "1 2\n1 3\n"
    state_paths = export_states(territories, direct, province_data=provinces)
    assert "victory_points = { 2 1 }" in state_paths[0].read_text(encoding="utf-8")
    export_buildings_txt(provinces, territories, direct / "buildings.txt")
    assert "1;arms_factory;10.00;10.00;10.00;0.00;0" in (
        direct / "buildings.txt"
    ).read_text(encoding="utf-8")
    export_railways_txt(direct / "railways.txt", provinces, territories, {(1, 2), (2, 3)})
    assert (direct / "railways.txt").read_text(encoding="utf-8") == "1 2 2 3\n"


# ── Issue #353: country tag registration subpaths under common/ ──────


def test_issue_353_load_country_colors_preserves_subpaths_under_common(
    tmp_path: Path,
) -> None:
    vanilla = tmp_path / "game"
    mod_root = tmp_path / "mod"

    _write(
        vanilla,
        "common/country_tags/00_countries.txt",
        (
            'ABC = "countries/europe/Authorland.txt"\n'
            'WIN = "countries\\europe\\Backslash.txt"\n'
            'ALT = "custom_countries/Alt.txt"\n'
            'ESC = "../outside.txt"\n'
        ),
    )
    # Wrong flat file with the same basename must not be picked up.
    _write(vanilla, "common/countries/Authorland.txt", "color = { 1 1 1 }\n")
    _write(vanilla, "common/countries/europe/Authorland.txt", "color = { 42 84 168 }\n")
    _write(vanilla, "common/countries/europe/Backslash.txt", "color = { 10 20 30 }\n")
    _write(vanilla, "common/custom_countries/Alt.txt", "color = { 70 80 90 }\n")
    _write(vanilla, "outside.txt", "color = { 255 0 0 }\n")

    colors = load_country_colors(vanilla)
    assert colors == {
        "ABC": (42, 84, 168),
        "WIN": (10, 20, 30),
        "ALT": (70, 80, 90),
    }

    # Mod overrides inherited subdirectory definition without shipping its own tag file.
    _write(mod_root, "common/countries/europe/Authorland.txt", "color = { 99 88 77 }\n")
    merged = load_country_colors(mod_root, vanilla)
    assert merged["ABC"] == (99, 88, 77)
    assert merged["WIN"] == (10, 20, 30)
    assert merged["ALT"] == (70, 80, 90)

    # replace_path on the subdirectory hides vanilla definitions in that directory only.
    replaced = tmp_path / "mod_replaced"
    _write(replaced, "descriptor.mod", 'replace_path = "common/countries/europe"\n')
    replaced_colors = load_country_colors(replaced, vanilla)
    assert "ABC" not in replaced_colors
    assert "WIN" not in replaced_colors
    assert replaced_colors["ALT"] == (70, 80, 90)


# ── Issue #182 (_map.py half): _state_ids & index cache invalidation ─


def test_issue_182_create_split_and_move_update_state_ids_and_clear_index_cache(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "map/definition.csv",
        (
            "1;1;1;1;land;false;plains;1\n"
            "2;2;2;2;land;false;plains;1\n"
            "3;3;3;3;land;false;plains;1\n"
            "4;4;4;4;land;false;plains;1\n"
        ),
    )
    setup = Mod(tmp_path)
    setup.create_state([1, 2], owner="TST", cores=["TST"], name="Core Land")
    setup.create_country("TST", "Testland", capital=1)
    setup.save(require_changes=True)

    mod = Mod(tmp_path)
    # Warm state_index cache for both include_vanilla values.
    assert [entry["id"] for entry in mod.state_index(include_vanilla=True)] == [1]
    assert [entry["id"] for entry in mod.state_index(include_vanilla=False)] == [1]
    assert True in mod._state_index_cache and False in mod._state_index_cache

    with mod.transaction():
        created = mod.create_state([3], owner="TST", cores=["TST"], name="New Bavaria")
        assert created.id in mod._state_ids
        assert created.id in mod.list_states()
        assert mod._state_index_cache == {}

        # Warm cache again, then split_state should also update _state_ids and clear cache.
        mod.state_index(include_vanilla=True)
        assert mod._state_index_cache != {}
        split = mod.split_state(1, [2], name="Split Capital")
        assert split.id in mod._state_ids
        assert split.id in mod.list_states()
        assert mod._state_index_cache == {}

        # Warm cache again, then move_provinces should also clear cache.
        mod.state_index(include_vanilla=True)
        assert mod._state_index_cache != {}
        mod.move_provinces([4], created.id, reassign_map_buildings=False)
        assert mod._state_index_cache == {}

    # Transaction rollback restores _state_ids cleanly.
    assert mod._state_ids == [1]
    assert mod.list_states() == [1]
