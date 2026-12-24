from __future__ import annotations

# Optional map dependencies must be gated before importing hoi4.mapgen.
# ruff: noqa: E402

import csv
import struct
import time
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")
pytest.importorskip("scipy")

from hoi4 import Mod
from hoi4.localisation import parse_localization_files
from hoi4.map_editing import Railway, parse_map_buildings, parse_railways, parse_supply_nodes
from hoi4.map_topology import load_land_adjacency, load_province_grid
from hoi4.mapgen import (
    GenerationCancelled,
    MapAdjacency,
    MapGenerationConfig,
    MapRailway,
    TotalConversionProfile,
    compute_adjacencies,
    compute_coastal_provinces,
    compute_province_centroids,
    compute_world_normal,
    export_adjacencies_csv,
    export_all_map_files,
    export_continent_txt,
    export_definition_csv,
    export_from_province_mask,
    export_map_bitmaps,
    export_positions_txt,
    export_railways_txt,
    export_supply_nodes,
    generate_and_export_map,
)
from hoi4.mapgen.config import OCEAN_COLOR
from hoi4.mapgen.pipeline import export_from_province_mask as pipeline_export_from_province_mask
from hoi4.syntax import parse as parse_script


def _bmp_header_fields(path: Path) -> tuple[int, int, int, int, int]:
    """Return ``(width, height, bpp, clr_used, clr_important)`` from a BMP header."""
    raw = path.read_bytes()[:54]
    width, height, _planes, bpp, _comp, _imgsz, _xppm, _yppm, clr_used, clr_imp = (
        struct.unpack_from("<iiHHIIiiII", raw, 18)
    )
    return width, abs(height), bpp, clr_used, clr_imp


def _two_state_fixture() -> tuple[list[dict[str, object]], list[dict[str, object]], Image.Image]:
    """Create a 3-province (2 land + 1 sea) 12x6 test map."""
    pixels = np.zeros((6, 12, 3), dtype=np.uint8)
    pixels[:, 0:4] = (10, 20, 30)   # province 1: western land (state 1)
    pixels[:, 4:8] = (40, 50, 60)   # province 2: eastern land (state 2)
    pixels[:, 8:12] = (5, 25, 140)  # province 3: sea (region 3)
    provinces: list[dict[str, object]] = [
        {
            "province_id": 1,
            "province_type": "land",
            "province_terrain": "plains",
            "R": 10,
            "G": 20,
            "B": 30,
            "x": 2.0,
            "y": 3.0,
            "territory_id": 1,
        },
        {
            "province_id": 2,
            "province_type": "land",
            "province_terrain": "hills",
            "R": 40,
            "G": 50,
            "B": 60,
            "x": 6.0,
            "y": 3.0,
            "territory_id": 2,
        },
        {
            "province_id": 3,
            "province_type": "ocean",
            "province_terrain": "ocean",
            "R": 5,
            "G": 25,
            "B": 140,
            "x": 10.0,
            "y": 3.0,
            "territory_id": 3,
        },
    ]
    territories: list[dict[str, object]] = [
        {"territory_id": 1, "territory_type": "land", "province_ids": [1], "x": 2.0, "y": 3.0},
        {"territory_id": 2, "territory_type": "land", "province_ids": [2], "x": 6.0, "y": 3.0},
        {"territory_id": 3, "territory_type": "ocean", "province_ids": [3], "x": 10.0, "y": 3.0},
    ]
    return provinces, territories, Image.fromarray(pixels, mode="RGB")


class TestRealBitmapIngestionAndSobelNormals:
    def test_sobel_world_normal_flat_and_ramps(self) -> None:
        flat = Image.new("L", (32, 16), 120)
        flat_normal = compute_world_normal(flat)
        assert flat_normal.mode == "RGB"
        assert flat_normal.size == (16, 8)
        flat_arr = np.asarray(flat_normal)
        assert np.all(flat_arr == np.array([128, 128, 255], dtype=np.uint8))

        # East-rising ramp: dh/dx > 0 -> nx < 0 -> R < 128, G == 128, B in (128, 255)
        ramp_x = np.tile(np.linspace(0, 240, 64, dtype=np.uint8), (32, 1))
        normal_x = np.asarray(compute_world_normal(Image.fromarray(ramp_x, mode="L")))
        assert normal_x.shape == (16, 32, 3)
        center_x = normal_x[4:12, 6:26]
        assert np.all(center_x[..., 0] < 128)
        assert np.all(center_x[..., 1] == 128)
        assert np.all((center_x[..., 2] > 128) & (center_x[..., 2] < 255))

        # South-rising ramp: dh/dy > 0 -> ny > 0 -> R == 128, G > 128, B in (128, 255)
        ramp_y = np.tile(np.linspace(0, 240, 32, dtype=np.uint8)[:, None], (1, 64))
        normal_y = np.asarray(compute_world_normal(Image.fromarray(ramp_y, mode="L")))
        center_y = normal_y[4:12, 6:26]
        assert np.all(center_y[..., 0] == 128)
        assert np.all(center_y[..., 1] > 128)
        assert np.all((center_y[..., 2] > 128) & (center_y[..., 2] < 255))

    def test_sobel_world_normal_gaussian_peak_symmetry_and_options(self) -> None:
        yy, xx = np.mgrid[0:64, 0:64].astype(np.float32)
        peak = 90.0 + 150.0 * np.exp(-(((xx - 31.5) ** 2 + (yy - 31.5) ** 2) / 140.0))
        normal = np.asarray(compute_world_normal(Image.fromarray(peak.astype(np.uint8), mode="L")))
        assert normal.shape == (32, 32, 3)
        # West slope rises east -> R < 128; east slope falls east -> R > 128.
        assert int(normal[16, 10, 0]) < 120
        assert int(normal[16, 22, 0]) > 136
        # North slope rises south -> G > 128; south slope falls south -> G < 128.
        assert int(normal[10, 16, 1]) > 136
        assert int(normal[22, 16, 1]) < 120

        # Zero strength produces flat (128, 128, 255); I;16 is supported.
        zero_strength = np.asarray(
            compute_world_normal(Image.fromarray(peak.astype(np.uint8), mode="L"), strength=0.0)
        )
        assert np.all(zero_strength == np.array([128, 128, 255], dtype=np.uint8))

        peak16 = Image.fromarray((peak * 256.0).astype(np.uint16))
        normal16 = compute_world_normal(peak16, target_size=(16, 16))
        assert normal16.size == (16, 16)

        with pytest.raises(ValueError, match="strength"):
            compute_world_normal(Image.new("L", (8, 8), 100), strength=-0.1)
        with pytest.raises(ValueError, match="target_size"):
            compute_world_normal(Image.new("L", (8, 8), 100), target_size=(0, 4))

    def test_real_bitmaps_and_dds_colormaps_exported(self, tmp_path: Path) -> None:
        provinces, territories, prov_img = _two_state_fixture()
        width, height = prov_img.size  # 12x6

        hm_arr = np.tile(np.linspace(60, 220, width, dtype=np.uint8), (height, 1))
        heightmap = Image.fromarray(hm_arr, mode="L")

        rivers = Image.new("P", (width, height), 255)
        rivers.putpalette([c for i in range(256) for c in (i, 255 - i, i // 2)])
        rivers.putpixel((2, 2), 0)
        rivers.putpixel((2, 3), 3)

        terrain_l = Image.new("L", (width, height), 4)
        terrain_l.putpixel((5, 2), 7)

        cities_rgb = Image.new("RGB", (width, height), (0, 0, 0))
        cities_rgb.putpixel((1, 1), (10, 10, 10))

        trees = Image.new("P", (4, 2), 0)
        trees.putpalette([c for i in range(256) for c in (0, i, 0)])
        trees.putpixel((1, 1), 6)

        cm_rgb = Image.new("RGBA", (6, 3), (45, 90, 35, 180))
        cm_water0 = Image.new("RGBA", (6, 3), (12, 48, 110, 255))

        export_all_map_files(
            provinces,
            prov_img,
            territories,
            tmp_path,
            heightmap_image=heightmap,
            rivers_image=rivers,
            terrain_bmp_image=terrain_l,
            cities_image=cities_rgb,
            trees_image=trees,
            colormap_rgb_image=cm_rgb,
            colormap_water_images=cm_water0,
        )

        # Every indexed/grayscale raster must be 8-bit uncompressed BMP with clrused=0.
        for name, expected_size in (
            ("heightmap.bmp", (width, height)),
            ("rivers.bmp", (width, height)),
            ("terrain.bmp", (width, height)),
            ("cities.bmp", (width, height)),
            ("trees.bmp", (4, 2)),
        ):
            w, h, bpp, clr_used, clr_imp = _bmp_header_fields(tmp_path / "map" / name)
            assert (w, h) == expected_size
            assert bpp == 8
            assert (clr_used, clr_imp) == (0, 0)

        assert np.array_equal(np.asarray(Image.open(tmp_path / "map/heightmap.bmp")), hm_arr)
        rivers_out = np.asarray(Image.open(tmp_path / "map/rivers.bmp"))
        assert int(rivers_out[2, 2]) == 0
        assert int(rivers_out[3, 2]) == 3
        assert int(rivers_out[0, 0]) == 255
        terrain_out = np.asarray(Image.open(tmp_path / "map/terrain.bmp"))
        assert int(terrain_out[2, 5]) == 7
        cities_out = np.asarray(Image.open(tmp_path / "map/cities.bmp"))
        assert int(cities_out[1, 1]) == 10
        trees_out = np.asarray(Image.open(tmp_path / "map/trees.bmp"))
        assert int(trees_out[1, 1]) == 6

        # world_normal.bmp was auto-computed from heightmap_image (non-flat east slope).
        wn = Image.open(tmp_path / "map/world_normal.bmp")
        assert wn.mode == "RGB"
        assert wn.size == (width // 2, height // 2)
        wn_arr = np.asarray(wn)
        assert int(wn_arr[1, 3, 0]) < 128

        # DDS colormaps preserve RGBA pixels and auto-downsampled water levels.
        dds_rgb = Image.open(tmp_path / "map/terrain/colormap_rgb_cityemissivemask_a.dds")
        assert dds_rgb.size == (6, 3)
        assert dds_rgb.getpixel((0, 0)) == (45, 90, 35, 180)
        w0 = Image.open(tmp_path / "map/terrain/colormap_water_0.dds")
        w1 = Image.open(tmp_path / "map/terrain/colormap_water_1.dds")
        w2 = Image.open(tmp_path / "map/terrain/colormap_water_2.dds")
        assert (w0.size, w1.size, w2.size) == ((6, 3), (3, 1), (1, 1))
        assert w0.getpixel((0, 0)) == (12, 48, 110, 255)
        assert w1.getpixel((0, 0)) == (12, 48, 110, 255)

    def test_water_colormap_sequence_and_mapping_and_errors(self, tmp_path: Path) -> None:
        provinces, territories, prov_img = _two_state_fixture()
        seq = (
            Image.new("RGBA", (12, 6), (10, 20, 100, 255)),
            Image.new("RGBA", (6, 3), (15, 30, 120, 255)),
            Image.new("RGBA", (3, 1), (20, 40, 140, 255)),
        )
        out_seq = tmp_path / "seq"
        export_all_map_files(provinces, prov_img, territories, out_seq, colormap_water_images=seq)
        assert Image.open(out_seq / "map/terrain/colormap_water_2.dds").getpixel((0, 0)) == (
            20,
            40,
            140,
            255,
        )

        out_map = tmp_path / "mapping"
        export_all_map_files(
            provinces,
            prov_img,
            territories,
            out_map,
            colormap_water_images={0: seq[0], 2: seq[2]},
        )
        assert Image.open(out_map / "map/terrain/colormap_water_1.dds").size == (6, 3)
        assert Image.open(out_map / "map/terrain/colormap_water_2.dds").getpixel((0, 0)) == (
            20,
            40,
            140,
            255,
        )

        with pytest.raises(ValueError, match="heightmap_image"):
            export_map_bitmaps((12, 6), tmp_path / "bad_hm", heightmap_image=Image.new("L", (4, 4)))
        with pytest.raises(ValueError, match="at most 3"):
            export_all_map_files(
                provinces, prov_img, territories, tmp_path / "bad_seq", colormap_water_images=[seq[0]] * 4
            )
        with pytest.raises(ValueError, match="mapping keys"):
            export_all_map_files(
                provinces, prov_img, territories, tmp_path / "bad_key", colormap_water_images={5: seq[0]}
            )

    def test_explicit_world_normal_and_pipeline_forwarding(self, tmp_path: Path) -> None:
        custom_normal = Image.new("RGB", (32, 16), (200, 100, 240))
        array = np.full((32, 64, 3), 200, dtype=np.uint8)
        array[:16] = OCEAN_COLOR
        hm = Image.fromarray(
            np.tile(np.linspace(50, 200, 64, dtype=np.uint8), (32, 1)), mode="L"
        )
        generate_and_export_map(
            Image.fromarray(array, mode="RGB"),
            tmp_path,
            config=MapGenerationConfig(
                land_territories=2, ocean_territories=1, land_provinces=4, ocean_provinces=2, seed=5
            ),
            heightmap_image=hm,
            world_normal_image=custom_normal,
            continents=("levant", "egypt"),
            generate_positions=True,
        )
        assert Image.open(tmp_path / "map/world_normal.bmp").getpixel((0, 0)) == (200, 100, 240)
        assert "levant" in (tmp_path / "map/continent.txt").read_text(encoding="utf-8")
        assert (tmp_path / "map/positions.txt").read_text(encoding="utf-8").strip() != ""

    def test_16bit_heightmap_scales_full_ramp_into_8bit_bmp(self, tmp_path: Path) -> None:
        # 16-bit ramp across 0..65280 (exact multiples of 256 -> 0..255).
        ramp16 = np.tile(np.linspace(0, 65280, 64, dtype=np.uint16), (16, 1))
        hm16 = Image.fromarray(ramp16)
        assert hm16.mode == "I;16"

        export_map_bitmaps((64, 16), tmp_path, heightmap_image=hm16)

        w, h, bpp, clr_used, clr_imp = _bmp_header_fields(tmp_path / "heightmap.bmp")
        assert (w, h, bpp, clr_used, clr_imp) == (64, 16, 8, 0, 0)
        exported = np.asarray(Image.open(tmp_path / "heightmap.bmp"))
        expected = np.rint(ramp16.astype(np.float32) / 256.0).astype(np.uint8)
        assert np.array_equal(exported, expected)
        assert len(np.unique(exported)) == 64

        wn = np.asarray(Image.open(tmp_path / "world_normal.bmp"))
        assert wn.shape == (8, 32, 3)
        assert np.all(wn[2:6, 4:28, 0] < 128)

    def test_cities_bmp_uses_install_cities_palette_not_terrain_palette(
        self, tmp_path: Path
    ) -> None:
        install = tmp_path / "game"
        map_in = install / "map"
        map_in.mkdir(parents=True)

        terrain_pal = [0] * 768
        terrain_pal[0:3] = [10, 10, 10]
        terrain_pal[6 * 3 : 7 * 3] = [250, 0, 0]  # red at index 6 in terrain.bmp
        terrain_ref = Image.new("P", (4, 4), 0)
        terrain_ref.putpalette(terrain_pal)
        terrain_ref.save(map_in / "terrain.bmp", format="BMP")

        cities_pal = [0] * 768
        cities_pal[0:3] = [10, 10, 10]
        cities_pal[6 * 3 : 7 * 3] = [0, 240, 120]  # distinct teal at index 6 in cities.bmp
        cities_pal[8 * 3 : 9 * 3] = [250, 0, 0]    # red is index 8 in cities.bmp
        cities_ref = Image.new("P", (4, 4), 0)
        cities_ref.putpalette(cities_pal)
        cities_ref.save(map_in / "cities.bmp", format="BMP")

        out = tmp_path / "out_map"
        cities_rgb = Image.new("RGB", (8, 4), (10, 10, 10))
        cities_rgb.putpixel((2, 1), (0, 240, 120))  # matches cities.bmp index 6
        cities_rgb.putpixel((5, 2), (250, 0, 0))    # matches cities.bmp index 8 (NOT index 6!)

        export_map_bitmaps((8, 4), out, hoi4_install=install, cities_image=cities_rgb)

        cities_out = Image.open(out / "cities.bmp")
        arr = np.asarray(cities_out)
        assert int(arr[1, 2]) == 6
        assert int(arr[2, 5]) == 8
        out_pal = cities_out.getpalette()
        assert out_pal is not None
        assert out_pal[6 * 3 : 7 * 3] == [0, 240, 120]
        assert out_pal[8 * 3 : 9 * 3] == [250, 0, 0]


class TestAdjacenciesAndRules:
    def test_map_adjacency_validation(self) -> None:
        adj = MapAdjacency(from_province=1, to_province=2, kind=" CANAL ", through_province=9)
        assert adj.kind == "canal"

        with pytest.raises(ValueError, match="positive"):
            MapAdjacency(from_province=0, to_province=2)
        with pytest.raises(ValueError, match="itself"):
            MapAdjacency(from_province=5, to_province=5)
        with pytest.raises(ValueError, match="Unsupported MapAdjacency kind"):
            MapAdjacency(from_province=1, to_province=2, kind="wormhole")

    def test_straits_canals_rules_topology_and_impassable_railways(self, tmp_path: Path) -> None:
        # Layout: land 1 | sea 10 | land 2 | land 3 (no east-west wrap)
        pixels = np.zeros((4, 16, 3), dtype=np.uint8)
        pixels[:, 0:4] = (20, 100, 20)   # 1: Cairo (state 1)
        pixels[:, 4:8] = (10, 40, 160)   # 10: Suez Canal water (region 10)
        pixels[:, 8:12] = (140, 120, 40)  # 2: Sinai (state 2)
        pixels[:, 12:16] = (180, 90, 50)  # 3: Negev (state 3)
        provinces = [
            {"province_id": 1, "province_type": "land", "R": 20, "G": 100, "B": 20, "x": 2.0, "y": 2.0, "territory_id": 1},
            {"province_id": 10, "province_type": "sea", "R": 10, "G": 40, "B": 160, "x": 6.0, "y": 2.0, "territory_id": 10},
            {"province_id": 2, "province_type": "land", "R": 140, "G": 120, "B": 40, "x": 10.0, "y": 2.0, "territory_id": 2},
            {"province_id": 3, "province_type": "land", "R": 180, "G": 90, "B": 50, "x": 14.0, "y": 2.0, "territory_id": 3},
        ]
        territories = [
            {"territory_id": 1, "territory_type": "land", "province_ids": [1]},
            {"territory_id": 2, "territory_type": "land", "province_ids": [2]},
            {"territory_id": 3, "territory_type": "land", "province_ids": [3]},
            {"territory_id": 10, "territory_type": "ocean", "province_ids": [10]},
        ]
        custom_adj = [
            MapAdjacency(
                from_province=1,
                to_province=2,
                kind="sea",
                through_province=10,
                start_x=3,
                start_y=2,
                stop_x=8,
                stop_y=2,
                rule_name="SUEZ_CANAL",
                comment="Suez Canal",
            ),
            MapAdjacency(
                from_province=2,
                to_province=3,
                kind="impassable",
                comment="Wadi Araba Cliff",
            ),
        ]
        rules = (
            'adjacency_rule = {\n'
            '\tname = "SUEZ_CANAL"\n'
            '\tcontested = { army = no navy = no submarine = no trade = no }\n'
            '\tenemy = { army = no navy = no submarine = no trade = no }\n'
            '\tfriend = { army = yes navy = yes submarine = yes trade = yes }\n'
            '\tneutral = { army = yes navy = yes submarine = yes trade = yes }\n'
            '}\n'
        )
        report = export_all_map_files(
            provinces,
            Image.fromarray(pixels, mode="RGB"),
            territories,
            tmp_path,
            custom_adjacencies=custom_adj,
            adjacency_rules_text=rules,
            wrap_east_west=False,
        )
        assert report["adjacencies.csv"] == "2 custom"
        assert (tmp_path / "map/adjacency_rules.txt").read_text(encoding="utf-8") == rules

        rows = list(
            csv.reader((tmp_path / "map/adjacencies.csv").read_text(encoding="utf-8").splitlines(), delimiter=";")
        )
        assert rows[0] == [
            "From", "To", "Type", "Through", "start_x", "start_y", "stop_x", "stop_y",
            "adjacency_rule_name", "Comment",
        ]
        assert rows[1] == ["1", "2", "sea", "10", "3", "2", "8", "2", "SUEZ_CANAL", "Suez Canal"]
        assert rows[2] == ["2", "3", "impassable", "-1", "-1", "-1", "-1", "-1", "", "Wadi Araba Cliff"]
        assert rows[3][:2] == ["-1", "-1"]

        # map_topology recognizes the explicit Suez sea crossing between land 1 and land 2.
        land_graph = load_land_adjacency(tmp_path, None)
        assert 2 in land_graph[1]
        assert 1 in land_graph[2]

        # Auto-railways excluded the impassable border (2, 3), so no railway connects 2 and 3.
        assert (tmp_path / "map/railways.txt").read_text(encoding="utf-8") == ""

    def test_standalone_export_adjacencies_csv(self, tmp_path: Path) -> None:
        out = tmp_path / "adjacencies.csv"
        export_adjacencies_csv(
            [MapAdjacency(from_province=100, to_province=200, kind="canal", through_province=300, rule_name="HORMUZ")],
            out,
        )
        lines = out.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3
        assert lines[1] == "100;200;canal;300;-1;-1;-1;-1;HORMUZ;"


class TestCustomContinents:
    def test_custom_continents_and_per_province_indices(self, tmp_path: Path) -> None:
        provinces, territories, prov_img = _two_state_fixture()
        provinces[0]["continent"] = "levant"
        provinces[1]["continent"] = 2  # mesopotamia

        export_all_map_files(
            provinces,
            prov_img,
            territories,
            tmp_path,
            continents=("levant", "mesopotamia", "egypt"),
        )
        continent_text = (tmp_path / "map/continent.txt").read_text(encoding="utf-8")
        assert continent_text == "continents = {\n\tlevant\n\tmesopotamia\n\tegypt\n}\n"
        # Parses cleanly with the SDK's Clausewitz syntax parser.
        doc = parse_script(continent_text)
        assert doc.problems == []
        assert len(doc.root.items) == 1

        rows = {
            int(row[0]): row
            for row in csv.reader(
                (tmp_path / "map/definition.csv").read_text(encoding="utf-8").splitlines(),
                delimiter=";",
            )
        }
        assert rows[1][7] == "1"  # levant
        assert rows[2][7] == "2"  # mesopotamia
        assert rows[3][7] == "0"  # ocean defaults to 0

        # province_continents kwarg overrides per-record value.
        out2 = tmp_path / "override"
        export_definition_csv(
            provinces,
            out2 / "definition.csv",
            continents=("levant", "mesopotamia", "egypt"),
            province_continents={1: "egypt", 2: 1},
        )
        rows2 = {
            int(row[0]): row
            for row in csv.reader((out2 / "definition.csv").read_text(encoding="utf-8").splitlines(), delimiter=";")
        }
        assert rows2[1][7] == "3"
        assert rows2[2][7] == "1"

    def test_continent_validation_errors(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="at least one"):
            export_continent_txt((), tmp_path / "c.txt")
        with pytest.raises(ValueError, match="Invalid HOI4 continent"):
            export_continent_txt(("middle east",), tmp_path / "c.txt")
        with pytest.raises(ValueError, match="Duplicate continent"):
            export_continent_txt(("levant", "levant"), tmp_path / "c.txt")

        provinces = [{"province_id": 1, "R": 10, "G": 20, "B": 30, "province_type": "land"}]
        with pytest.raises(ValueError, match="Unknown continent name"):
            export_definition_csv(
                provinces, tmp_path / "d1.csv", continents=("levant",), province_continents={1: "mars"}
            )
        with pytest.raises(ValueError, match="exceeds defined continent count"):
            export_definition_csv(
                provinces, tmp_path / "d2.csv", continents=("levant",), province_continents={1: 3}
            )
        with pytest.raises(ValueError, match="boolean"):
            export_definition_csv(
                provinces, tmp_path / "d3.csv", continents=("levant",), province_continents={1: True}  # type: ignore[dict-item]
            )


class TestPositionsAndCentroids:
    def test_concave_c_shaped_and_corner_centroids_always_land_inside_province(
        self, tmp_path: Path
    ) -> None:
        # 20x20 map containing:
        # - province 1: concave C-shape wrapping around province 2 (its mean falls inside province 2!)
        # - province 2: inner block sitting at the arithmetic center of province 1
        # - provinces 3, 4, 5, 6: 1-pixel corner provinces at all four image corners
        pixels = np.full((20, 20, 3), (10, 40, 160), dtype=np.uint8)  # province 7: sea background
        # Draw C-shape for province 1: left bar + top bar + bottom bar
        pixels[3:17, 3:6] = (200, 40, 40)
        pixels[3:6, 3:16] = (200, 40, 40)
        pixels[14:17, 3:16] = (200, 40, 40)
        # Draw inner block for province 2 right in the hollow center of the C
        pixels[6:14, 6:16] = (40, 200, 40)
        # Four 1-pixel corner provinces
        pixels[0, 0] = (250, 200, 10)
        pixels[0, 19] = (250, 150, 10)
        pixels[19, 0] = (250, 100, 10)
        pixels[19, 19] = (250, 50, 10)

        provinces = [
            {"province_id": 1, "R": 200, "G": 40, "B": 40, "province_type": "land", "territory_id": 1},
            {"province_id": 2, "R": 40, "G": 200, "B": 40, "province_type": "land", "territory_id": 1},
            {"province_id": 3, "R": 250, "G": 200, "B": 10, "province_type": "land", "territory_id": 1},
            {"province_id": 4, "R": 250, "G": 150, "B": 10, "province_type": "land", "territory_id": 1},
            {"province_id": 5, "R": 250, "G": 100, "B": 10, "province_type": "land", "territory_id": 1},
            {"province_id": 6, "R": 250, "G": 50, "B": 10, "province_type": "land", "territory_id": 1},
            {"province_id": 7, "R": 10, "G": 40, "B": 160, "province_type": "ocean", "territory_id": 2},
        ]
        territories = [
            {"territory_id": 1, "territory_type": "land", "province_ids": [1, 2, 3, 4, 5, 6]},
            {"territory_id": 2, "territory_type": "ocean", "province_ids": [7]},
        ]
        image = Image.fromarray(pixels, mode="RGB")

        report = export_all_map_files(
            provinces, image, territories, tmp_path, generate_positions=True
        )
        assert report["positions.txt"] == "7 entries"

        # Every centroid MUST map back to its exact province via HOI4 ProvinceGrid!
        grid = load_province_grid(tmp_path, None)
        centroids = compute_province_centroids(provinces, image, hoi4_coords=True)
        assert set(centroids) == {1, 2, 3, 4, 5, 6, 7}
        for pid, (x, z) in centroids.items():
            assert grid.province_at(x, z) == pid, f"Province {pid} centroid ({x}, {z}) landed outside!"

        # Check top-left image coordinates mode too.
        img_centroids = compute_province_centroids(provinces, image, hoi4_coords=False)
        assert img_centroids[3] == (0.5, 0.5)
        assert img_centroids[6] == (19.5, 19.5)

        # Verify positions.txt is valid Clausewitz syntax with 7 slots per province.
        positions_text = (tmp_path / "map/positions.txt").read_text(encoding="utf-8")
        doc = parse_script(positions_text)
        assert doc.problems == []
        assert len(doc.root.items) == 7
        first_entry = doc.root.items[0]
        assert first_entry.key.value == "1"
        subblocks = {item.key.value: item.value for item in first_entry.value.items}
        assert len(subblocks["position"].items) == 14
        assert len(subblocks["rotation"].items) == 7
        assert len(subblocks["height"].items) == 7

    def test_positions_default_disabled_and_standalone_helper(self, tmp_path: Path) -> None:
        provinces, territories, image = _two_state_fixture()
        export_all_map_files(provinces, image, territories, tmp_path)
        assert (tmp_path / "map/positions.txt").read_text(encoding="utf-8") == ""

        out = tmp_path / "standalone_positions.txt"
        result = export_positions_txt(provinces, image, out)
        assert set(result) == {1, 2, 3}
        parsed = parse_script(out.read_text(encoding="utf-8"))
        assert parsed.problems == []
        assert len(parsed.root.items) == 3


class TestCustomRailwaysAndSupplyNodes:
    def test_custom_railways_and_supply_nodes_variants(self, tmp_path: Path) -> None:
        provinces, territories, image = _two_state_fixture()
        export_all_map_files(
            provinces,
            image,
            territories,
            tmp_path,
            custom_railways=[
                MapRailway(level=3, provinces=(1, 2)),
                Railway(level=2, provinces=(2, 1), index=0),
                (4, [1, 2]),
                [1, 2],
                {"level": 5, "provinces": [2, 1]},
            ],
            custom_supply_nodes=[2, (1, 1), 2],  # duplicate 2 deduplicated
        )
        railways_text = (tmp_path / "map/railways.txt").read_text(encoding="utf-8")
        parsed_railways, malformed = parse_railways(railways_text)
        assert malformed == []
        assert [(r.level, r.provinces) for r in parsed_railways] == [
            (3, (1, 2)),
            (2, (2, 1)),
            (4, (1, 2)),
            (1, (1, 2)),
            (5, (2, 1)),
        ]
        supply_text = (tmp_path / "map/supply_nodes.txt").read_text(encoding="utf-8")
        assert supply_text == "1 2\n1 1\n"
        assert [pid for _, pid in parse_supply_nodes(supply_text)] == [2, 1]

        # Validation passes with 0 errors against the exported mod.
        errors = [issue for issue in Mod(tmp_path).validate(stage="build") if issue.severity == "error"]
        assert errors == []

        # Explicit empty lists override auto-generation with empty files.
        empty_mod = tmp_path / "empty_overrides"
        export_all_map_files(
            provinces,
            image,
            territories,
            empty_mod,
            custom_railways=[],
            custom_supply_nodes=[],
        )
        assert (empty_mod / "map/railways.txt").read_text(encoding="utf-8") == ""
        assert (empty_mod / "map/supply_nodes.txt").read_text(encoding="utf-8") == ""

    def test_invalid_railway_and_supply_node_inputs(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="between 1 and 5"):
            MapRailway(level=6, provinces=(1, 2))
        with pytest.raises(ValueError, match="at least two"):
            MapRailway(level=1, provinces=(1,))
        with pytest.raises(ValueError, match="positive"):
            MapRailway(level=1, provinces=(1, 0))
        with pytest.raises(ValueError, match="provinces"):
            export_railways_txt(tmp_path / "r.txt", custom_railways=[{"level": 2}])
        with pytest.raises(ValueError, match="level"):
            export_supply_nodes([], [], tmp_path / "s.txt", custom_supply_nodes=[(0, 1)])
        with pytest.raises(ValueError, match="positive"):
            export_supply_nodes([], [], tmp_path / "s.txt", custom_supply_nodes=[-3])


class TestPrebakedProvinceMaskExport:
    def test_regional_levant_mask_export_end_to_end(self, tmp_path: Path) -> None:
        assert export_from_province_mask is pipeline_export_from_province_mask

        # 24x12 mini-Levant mask (no east-west wrap):
        # West (x=0..5): Mediterranean Sea (prov 100)
        # Center-west (x=6..11): Tel Aviv (1, top) & Gaza/Sinai (2, bottom) -> State 1 ("Coastal Plain")
        # Center-east (x=12..17): Jerusalem (3, top) & Dead Sea lake (4, middle) & Negev (5, bottom) -> State 2 ("Judea")
        # East (x=18..23): Amman (6, full height) -> State 3 ("Transjordan")
        pixels = np.zeros((12, 24, 3), dtype=np.uint8)
        pixels[:, 0:6] = (15, 50, 150)     # 100: Med Sea
        pixels[0:6, 6:12] = (120, 180, 70)   # 1: Tel Aviv
        pixels[6:12, 6:12] = (200, 170, 90)  # 2: Sinai
        pixels[0:4, 12:18] = (180, 150, 110) # 3: Jerusalem
        pixels[4:8, 12:18] = (40, 160, 210)  # 4: Dead Sea (lake)
        pixels[8:12, 12:18] = (215, 190, 120)# 5: Negev
        pixels[:, 18:24] = (175, 130, 85)    # 6: Amman (inland on eastern edge!)

        province_metadata = [
            {"province_id": 1, "color": (120, 180, 70), "type": "land", "terrain": "urban", "state_id": 1, "continent": "levant", "name": "Tel Aviv"},
            {"province_id": 2, "rgb": (200, 170, 90), "type": "land", "terrain": "desert", "state_id": 1, "continent": "egypt", "name": "Sinai"},
            {"province_id": 3, "R": 180, "G": 150, "B": 110, "province_type": "land", "province_terrain": "hills", "state_id": 2, "continent": "levant", "name": "Jerusalem"},
            {"province_id": 4, "R": 40, "G": 160, "B": 210, "province_type": "lake", "state_id": 2, "name": "Dead Sea"},
            {"province_id": 5, "R": 215, "G": 190, "B": 120, "province_type": "land", "province_terrain": "desert", "state_id": 2, "continent": "levant", "name": "Negev"},
            {"province_id": 6, "R": 175, "G": 130, "B": 85, "province_type": "land", "province_terrain": "desert", "state_id": 3, "continent": "arabia", "name": "Amman"},
            {"province_id": 100, "color": (15, 50, 150), "type": "sea", "name": "Eastern Mediterranean"},
        ]
        state_metadata = [
            {
                "state_id": 1,
                "name": "Coastal Plain",
                "manpower": 3_200_000,
                "state_category": "metropolis",
                "victory_points": {1: 25, 2: 5},
                "resources": {"oil": 6, "steel": 4},
                "infrastructure": 4,
            },
            {
                "state_id": 2,
                "name": "Judea and Negev",
                "manpower": 1_800_000,
                "state_category": "city",
                "victory_points": [(3, 20)],
            },
            {
                "state_id": 3,
                "name": "Transjordan",
                "manpower": 1_100_000,
                "state_category": "town",
                "victory_points": {6: 10},
            },
        ]

        # Terrain heightmap rising eastward toward Judean hills / Transjordan.
        hm = Image.fromarray(
            np.tile(np.linspace(40, 210, 24, dtype=np.uint8), (12, 1)), mode="L"
        )
        progress_log: list[int] = []
        event_log = []
        report = export_from_province_mask(
            Image.fromarray(pixels, mode="RGB"),
            province_metadata,
            tmp_path,
            state_metadata=state_metadata,
            total_conversion=TotalConversionProfile(),
            heightmap_image=hm,
            colormap_rgb_image=Image.new("RGBA", (12, 6), (160, 145, 95, 255)),
            colormap_water_images=Image.new("RGBA", (12, 6), (15, 55, 130, 255)),
            custom_adjacencies=[
                MapAdjacency(
                    from_province=2,
                    to_province=5,
                    kind="canal",
                    through_province=100,
                    rule_name="SUEZ_CANAL",
                    comment="Suez Corridor",
                ),
            ],
            adjacency_rules_text='adjacency_rule = {\n\tname = "SUEZ_CANAL"\n}\n',
            continents=("levant", "egypt", "arabia"),
            generate_positions=True,
            custom_railways=[MapRailway(level=3, provinces=(1, 3, 6))],
            custom_supply_nodes=[1, 3, 6],
            wrap_east_west=False,
            strict_colors=True,
            progress_fn=progress_log.append,
            event_progress=event_log.append,
        )

        assert report["states"] == "3 files"
        assert report["strategicregions"] == "4 files"  # 3 land + 1 auto-created sea region!
        assert report["positions.txt"] == "7 entries"
        assert progress_log[0] == 0 and progress_log[-1] == 100
        assert event_log[0].phase == "mask_decode" and event_log[-1].phase == "done"

        # HOI4 always wraps provinces.bmp East-West (x=W-1 <-> x=0) for coastal
        # flags and port spawns even when wrap_east_west=False disables wrapping
        # for regional land railways/topology. Thus Amman (6) on x=23 wraps into
        # Med Sea (100) on x=0 and must be coastal, while Jerusalem (3) and
        # Negev (5) stay strictly inland.
        defs = {
            int(row[0]): row
            for row in csv.reader(
                (tmp_path / "map/definition.csv").read_text(encoding="utf-8").splitlines(),
                delimiter=";",
            )
        }
        assert defs[1][5] == "true" and defs[1][7] == "1"   # Tel Aviv: direct coast, levant
        assert defs[2][5] == "true" and defs[2][7] == "2"   # Sinai: direct coast, egypt
        assert defs[3][5] == "false" and defs[3][7] == "1"  # Jerusalem: inland, levant
        assert defs[5][5] == "false" and defs[5][7] == "1"  # Negev: inland, levant
        assert defs[6][5] == "true" and defs[6][7] == "3"   # Amman: E-W seam coast, arabia
        assert defs[100][4] == "sea" and defs[100][7] == "0"

        # State files carry custom manpower, VPs, resources, infrastructure.
        state1_text = (tmp_path / "history/states/1.txt").read_text(encoding="utf-8")
        assert "manpower = 3200000" in state1_text
        assert "state_category = metropolis" in state1_text
        assert "victory_points = { 1 25 }" in state1_text
        assert "victory_points = { 2 5 }" in state1_text
        assert "oil=6" in state1_text and "steel=4" in state1_text
        assert "infrastructure = 4" in state1_text

        # Custom names flow into English localisation.
        loc_entries, _ = parse_localization_files(sorted((tmp_path / "localisation").rglob("*.yml")))
        assert loc_entries["STATE_1"] == "Coastal Plain"
        assert loc_entries["PROV3"] == "Jerusalem"

        # Every building coordinate in buildings.txt falls inside its own province on ProvinceGrid!
        grid = load_province_grid(tmp_path, None)
        buildings, malformed = parse_map_buildings(
            (tmp_path / "map/buildings.txt").read_text(encoding="utf-8")
        )
        assert malformed == []
        state_provs = {1: {1, 2}, 2: {3, 4, 5}, 3: {6}}
        for entry in buildings:
            pid = grid.province_at(entry.x, entry.z)
            assert pid in state_provs[entry.state_id]
        spawns_by_state = {
            entry.state_id: entry.adjacent_sea_province
            for entry in buildings
            if entry.building == "naval_base_spawn"
        }
        assert spawns_by_state == {1: 100, 3: 100}

        # Full SDK build-stage validation passes with ZERO errors and ZERO map warnings!
        issues = Mod(tmp_path).validate(stage="build")
        assert [issue for issue in issues if issue.severity == "error"] == []
        assert [issue for issue in issues if issue.code != "missing_state_owner"] == []

    def test_state_owner_cores_and_impassable_flags(self, tmp_path: Path) -> None:
        pixels = np.zeros((4, 8, 3), dtype=np.uint8)
        pixels[:, 0:4] = (30, 140, 60)
        pixels[:, 4:8] = (200, 170, 110)
        provinces = [
            {"province_id": 1, "color": (30, 140, 60), "state_id": 1},
            {"province_id": 2, "color": (200, 170, 110), "state_id": 2},
        ]
        states = [
            {"state_id": 1, "owner": "ISR", "cores": ["ISR", "PAL"], "province_ids": [1]},
            {"state_id": 2, "impassable": True, "province_ids": [2]},
        ]
        export_from_province_mask(
            Image.fromarray(pixels, mode="RGB"),
            provinces,
            tmp_path,
            state_metadata=states,
            wrap_east_west=False,
        )
        s1 = (tmp_path / "history/states/1.txt").read_text(encoding="utf-8")
        s2 = (tmp_path / "history/states/2.txt").read_text(encoding="utf-8")
        assert "owner = ISR" in s1
        assert "add_core_of = ISR" in s1 and "add_core_of = PAL" in s1
        assert "impassable = yes" in s2

    def test_mask_export_auto_territories_and_error_guards(self, tmp_path: Path) -> None:
        # Without state_metadata, territories are synthesized from province state_id + unassigned water.
        pixels = np.zeros((4, 8, 3), dtype=np.uint8)
        pixels[:, 0:4] = (10, 120, 30)
        pixels[:, 4:6] = (40, 180, 200)
        pixels[:, 6:8] = (10, 30, 140)
        provinces = [
            {"province_id": 1, "color": (10, 120, 30), "type": "land", "state_id": 10},
            {"province_id": 2, "color": (40, 180, 200), "type": "lake"},
            {"province_id": 3, "color": (10, 30, 140), "type": "sea"},
        ]
        img = Image.fromarray(pixels, mode="RGB")
        out = tmp_path / "auto"
        report = export_from_province_mask(img, provinces, out, wrap_east_west=False)
        assert report["states"] == "1 files"
        assert report["strategicregions"] == "3 files"
        assert [i for i in Mod(out).validate(stage="build") if i.severity == "error"] == []

        # Guard: strict_colors rejects unmapped pixels
        img_unmapped = img.copy()
        img_unmapped.putpixel((0, 0), (255, 0, 255))
        with pytest.raises(ValueError, match="missing from province_metadata"):
            export_from_province_mask(img_unmapped, provinces, tmp_path / "strict", strict_colors=True)

        # Guard: duplicate province_id
        with pytest.raises(ValueError, match="Duplicate province_id"):
            export_from_province_mask(
                img,
                [
                    {"province_id": 1, "color": (10, 20, 30)},
                    {"province_id": 1, "color": (40, 50, 60)},
                ],
                tmp_path / "dup_id",
            )

        # Guard: duplicate RGB color
        with pytest.raises(ValueError, match="Duplicate RGB color"):
            export_from_province_mask(
                img,
                [
                    {"province_id": 1, "color": (10, 20, 30)},
                    {"province_id": 2, "color": (10, 20, 30)},
                ],
                tmp_path / "dup_rgb",
            )

        # Guard: reserved black (0, 0, 0)
        with pytest.raises(ValueError, match="reserved black"):
            export_from_province_mask(
                img, [{"province_id": 1, "color": (0, 0, 0)}], tmp_path / "black"
            )

        # Guard: conflicting state_id vs state_metadata.province_ids
        with pytest.raises(ValueError, match="conflicting territories"):
            export_from_province_mask(
                img,
                [{"province_id": 1, "color": (10, 120, 30), "state_id": 1}],
                tmp_path / "conflict",
                state_metadata=[{"state_id": 2, "province_ids": [1]}],
            )

        # Guard: mixed land and sea in one state
        with pytest.raises(ValueError, match="cannot mix"):
            export_from_province_mask(
                img,
                [
                    {"province_id": 1, "color": (10, 120, 30), "type": "land", "state_id": 1},
                    {"province_id": 3, "color": (10, 30, 140), "type": "sea", "state_id": 1},
                ],
                tmp_path / "mixed",
            )

        # Guard: both state_metadata and territory_metadata passed
        with pytest.raises(ValueError, match="only one"):
            export_from_province_mask(
                img,
                provinces,
                tmp_path / "both",
                state_metadata=[],
                territory_metadata=[],
            )

        # Guard: cancellation does not touch destination
        dest = tmp_path / "cancel_dest"
        dest.mkdir()
        (dest / "keep.txt").write_text("intact", encoding="utf-8")
        with pytest.raises(GenerationCancelled):
            export_from_province_mask(img, provinces, dest, cancel_fn=lambda: True)
        assert (dest / "keep.txt").read_text(encoding="utf-8") == "intact"
        assert not (dest / "map").exists()

    def test_multi_hundred_province_synthetic_mask_smoke_benchmark(self, tmp_path: Path) -> None:
        # 600 provinces (30x20 grid) across a 480x320 RGB mask + real heightmap.
        # Columns 0..4 (100 provinces) are sea; columns 5..29 (500 provinces) are 25 land states.
        n_rows, n_cols = 20, 30
        width, height = 480, 320
        cell_w, cell_h = width // n_cols, height // n_rows  # 16x16 per province

        pixels = np.zeros((height, width, 3), dtype=np.uint8)
        province_metadata: list[dict[str, object]] = []
        state_provinces: dict[int, list[int]] = {}
        sea_provinces: list[int] = []

        pid = 1
        for r in range(n_rows):
            for c in range(n_cols):
                # Deterministic unique non-black RGB color per province
                red = 1 + (pid % 251)
                green = 1 + ((pid // 251) % 251)
                blue = 1 + ((pid * 37) % 250)
                pixels[r * cell_h : (r + 1) * cell_h, c * cell_w : (c + 1) * cell_w] = (
                    red,
                    green,
                    blue,
                )
                if c < 5:
                    province_metadata.append(
                        {
                            "province_id": pid,
                            "R": red,
                            "G": green,
                            "B": blue,
                            "province_type": "sea",
                            "territory_id": 26,
                        }
                    )
                    sea_provinces.append(pid)
                else:
                    # 5x5 grid of 25 land states (each 4 rows x 5 cols = 20 provinces)
                    state_id = (r // 4) * 5 + ((c - 5) // 5) + 1
                    continent = "levant" if c < 15 else "mesopotamia"
                    province_metadata.append(
                        {
                            "province_id": pid,
                            "R": red,
                            "G": green,
                            "B": blue,
                            "province_type": "land",
                            "province_terrain": "plains" if r < 10 else "desert",
                            "state_id": state_id,
                            "continent": continent,
                        }
                    )
                    state_provinces.setdefault(state_id, []).append(pid)
                pid += 1

        state_metadata = [
            {"state_id": sid, "territory_type": "land", "province_ids": pids}
            for sid, pids in sorted(state_provinces.items())
        ] + [{"state_id": 26, "territory_type": "ocean", "province_ids": sea_provinces}]

        yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
        hm_arr = np.clip(90.0 + 70.0 * np.sin(xx / 45.0) * np.cos(yy / 35.0), 10, 245).astype(
            np.uint8
        )
        provinces_image = Image.fromarray(pixels, mode="RGB")
        heightmap_image = Image.fromarray(hm_arr, mode="L")

        t0 = time.perf_counter()
        report = export_from_province_mask(
            provinces_image,
            province_metadata,
            tmp_path,
            state_metadata=state_metadata,
            heightmap_image=heightmap_image,
            continents=("levant", "mesopotamia"),
            generate_positions=True,
            wrap_east_west=False,
            strict_colors=True,
        )
        elapsed = time.perf_counter() - t0

        assert elapsed < 5.0, f"600-province mask export took too long: {elapsed:.2f}s"
        assert report["states"] == "25 files"
        assert report["strategicregions"] == "26 files"
        assert report["positions.txt"] == "600 entries"

        def_rows = list(
            csv.reader((tmp_path / "map/definition.csv").read_text(encoding="utf-8").splitlines(), delimiter=";")
        )
        assert len(def_rows) == 601  # null row + 600 provinces
        # HOI4 always wraps provinces.bmp East-West cylindrically when evaluating
        # coastal flags and port spawns, so both column 5 (bordering sea col 4)
        # and east-edge column 29 (wrapping to sea col 0) are exported as coastal
        # (40 total) even with wrap_east_west=False for regional railways/topology.
        coastal_rows = [row for row in def_rows[1:] if row[5] == "true"]
        assert len(coastal_rows) == 40

        # world_normal.bmp is half resolution and non-flat.
        wn = np.asarray(Image.open(tmp_path / "map/world_normal.bmp"))
        assert wn.shape == (height // 2, width // 2, 3)
        assert int(wn[..., 0].min()) < 120 and int(wn[..., 0].max()) > 136

        # Wrap-free adjacencies vs wrapped adjacencies behave as expected.
        no_wrap_edges = compute_adjacencies(province_metadata, provinces_image, wrap_east_west=False)
        wrap_edges = compute_adjacencies(province_metadata, provinces_image, wrap_east_west=True)
        assert len(wrap_edges) == len(no_wrap_edges) + n_rows
        no_wrap_coastal = compute_coastal_provinces(province_metadata, provinces_image, wrap_east_west=False)
        wrap_coastal = compute_coastal_provinces(province_metadata, provinces_image, wrap_east_west=True)
        assert len(no_wrap_coastal) == 20
        assert len(wrap_coastal) == 40  # east column 29 also touches west sea column 0 when wrapped!

        # Exported 600-province map passes SDK build validation with zero errors!
        errors = [issue for issue in Mod(tmp_path).validate(stage="build") if issue.severity == "error"]
        assert errors == []


def test_new_mapgen_public_exports() -> None:
    import hoi4.mapgen as mapgen

    expected = {
        "MapAdjacency",
        "MapRailway",
        "compute_province_centroids",
        "compute_world_normal",
        "export_adjacencies_csv",
        "export_continent_txt",
        "export_from_province_mask",
        "export_map_bitmaps",
        "export_positions_txt",
        "find_fractioned_naval_regions",
        "find_oversized_province_boxes",
        "find_x_crossings",
        "repair_fractioned_naval_regions",
        "repair_x_crossings",
    }
    assert expected <= set(mapgen.__all__)
    for name in expected:
        assert hasattr(mapgen, name)


def test_export_buildings_txt_has_no_trailing_newline(tmp_path: Path) -> None:
    from hoi4.mapgen import export_buildings_txt

    provinces = [
        {"province_id": 1, "province_type": "land", "territory_id": 1, "x": 10.0, "y": 20.0},
        {"province_id": 2, "province_type": "ocean", "territory_id": 2, "x": 30.0, "y": 20.0},
    ]
    territories = [
        {"territory_id": 1, "territory_type": "land", "province_ids": [1]},
        {"territory_id": 2, "territory_type": "ocean", "province_ids": [2]},
    ]
    out = tmp_path / "buildings.txt"
    export_buildings_txt(provinces, territories, out, coastal={1}, adjacent_sea={1: 2})
    raw = out.read_text(encoding="utf-8")
    assert raw != ""
    assert not raw.endswith("\n"), "HOI4 parses trailing newline in buildings.txt as invalid row"
    lines = raw.splitlines()
    assert len(lines) == 6
    assert any(";air_base;" in line for line in lines)
    assert any(";rocket_site_spawn;" in line for line in lines)


def test_x_crossing_detection_and_deterministic_repair(tmp_path: Path) -> None:
    from hoi4.mapgen import (
        export_from_province_mask,
        find_x_crossings,
        repair_x_crossings,
    )

    c1, c2, c3, c4 = (200, 10, 10), (10, 200, 10), (10, 10, 200), (200, 200, 10)
    arr = np.zeros((8, 8, 3), dtype=np.uint8)
    arr[:4, :4] = c1
    arr[:4, 4:] = c2
    arr[4:, :4] = c3
    arr[4:, 4:] = c4
    img = Image.fromarray(arr, mode="RGB")

    assert find_x_crossings(img, wrap_east_west=False) == [(3, 3)]
    assert find_x_crossings(img, wrap_east_west=True) == [(3, 3), (7, 3)]

    repaired1, changed1 = repair_x_crossings(img, wrap_east_west=False)
    repaired2, changed2 = repair_x_crossings(img, wrap_east_west=False)
    assert changed1 == 1 and changed2 == 1
    assert np.array_equal(np.asarray(repaired1), np.asarray(repaired2))
    assert find_x_crossings(repaired1, wrap_east_west=False) == []
    surviving = {tuple(int(v) for v in row) for row in np.asarray(repaired1).reshape(-1, 3)}
    assert surviving == {c1, c2, c3, c4}

    chk = np.zeros((6, 6, 3), dtype=np.uint8)
    chk[:3, :3] = c1
    chk[:3, 3:] = c2
    chk[3:, :3] = c2
    chk[3:, 3:] = c1
    chk_img = Image.fromarray(chk, mode="RGB")
    assert find_x_crossings(chk_img) == [(2, 2)]
    chk_rep, chk_changed = repair_x_crossings(chk_img)
    assert chk_changed >= 1
    assert find_x_crossings(chk_rep) == []

    province_metadata = [
        {"province_id": 1, "rgb": c1, "type": "land", "territory_id": 1},
        {"province_id": 2, "rgb": c2, "type": "land", "territory_id": 1},
        {"province_id": 3, "rgb": c3, "type": "land", "territory_id": 1},
        {"province_id": 4, "rgb": c4, "type": "ocean", "territory_id": 2},
    ]
    export_from_province_mask(
        img,
        province_metadata,
        tmp_path / "mod_repaired",
        wrap_east_west=False,
        repair_crossings=True,
    )
    exported_bmp = Image.open(tmp_path / "mod_repaired" / "map" / "provinces.bmp")
    assert find_x_crossings(exported_bmp, wrap_east_west=False) == []

    # Coastal 2x2 corner [[land1(small), land2(large)], [sea1(small), sea2(large)]]:
    # passing province_data must preserve the land/sea coastline without flipping land <-> sea!
    coast = np.zeros((10, 12, 3), dtype=np.uint8)
    coast[:5, :3] = c1  # small land1 (15 px)
    coast[:5, 3:] = c2  # large land2 (45 px)
    coast[5:, :3] = c3  # small sea1 (15 px)
    coast[5:, 3:] = c4  # large sea2 (45 px)
    coast_meta = [
        {"province_id": 1, "rgb": c1, "type": "land", "territory_id": 1},
        {"province_id": 2, "rgb": c2, "type": "land", "territory_id": 1},
        {"province_id": 3, "rgb": c3, "type": "ocean", "territory_id": 2},
        {"province_id": 4, "rgb": c4, "type": "ocean", "territory_id": 2},
    ]
    coast_rep, coast_changed = repair_x_crossings(
        Image.fromarray(coast, mode="RGB"),
        province_data=coast_meta,
        wrap_east_west=False,
    )
    assert coast_changed == 1
    assert find_x_crossings(coast_rep, wrap_east_west=False) == []
    rep_arr = np.asarray(coast_rep)
    land_colors = {c1, c2}
    sea_colors = {c3, c4}
    # Top half stays 100% land; bottom half stays 100% sea!
    assert all(tuple(int(v) for v in px) in land_colors for px in rep_arr[:5].reshape(-1, 3))
    assert all(tuple(int(v) for v in px) in sea_colors for px in rep_arr[5:].reshape(-1, 3))


def test_province_box_size_validation(tmp_path: Path) -> None:
    from hoi4.mapgen import export_from_province_mask, find_oversized_province_boxes

    # 128x64 canvas -> default HOI4 limits: max_w = 128//8 - 2 = 14, max_h = 64//8 - 2 = 6.
    c_ok, c_tall, c_fill = (20, 120, 20), (20, 40, 200), (140, 140, 140)
    arr = np.full((64, 128, 3), c_fill, dtype=np.uint8)
    arr[0:6, 0:14] = c_ok
    arr[10:17, 20:25] = c_tall
    img = Image.fromarray(arr, mode="RGB")
    provinces = [
        {"province_id": 1, "rgb": c_ok, "type": "land", "territory_id": 1},
        {"province_id": 2, "rgb": c_tall, "type": "ocean", "territory_id": 2},
        {"province_id": 3, "rgb": c_fill, "type": "ocean", "territory_id": 2},
    ]
    oversized = find_oversized_province_boxes(provinces, img)
    oversized_ids = [item["province_id"] for item in oversized]
    assert 1 not in oversized_ids
    assert 2 in oversized_ids
    tall_info = next(item for item in oversized if item["province_id"] == 2)
    assert (tall_info["width"], tall_info["height"]) == (5, 7)
    assert (tall_info["max_width"], tall_info["max_height"]) == (14, 6)

    with pytest.raises(ValueError, match="Province bounding box exceeds HOI4 engine limits"):
        export_from_province_mask(
            img,
            provinces,
            tmp_path / "mod_oversized",
            wrap_east_west=False,
            validate_province_boxes=True,
        )


def test_fractioned_naval_region_detection_and_auto_repair() -> None:
    from hoi4.mapgen import (
        find_fractioned_naval_regions,
        repair_fractioned_naval_regions,
    )

    provinces = [
        {"province_id": 10, "province_type": "ocean", "territory_id": 100},
        {"province_id": 11, "province_type": "ocean", "territory_id": 100},
        {"province_id": 12, "province_type": "ocean", "territory_id": 100},
        {"province_id": 13, "province_type": "ocean", "territory_id": 101},
        {"province_id": 14, "province_type": "ocean", "territory_id": 101},
        {"province_id": 15, "province_type": "ocean", "territory_id": 100},
    ]
    territories = [
        {"territory_id": 100, "territory_type": "ocean", "province_ids": [10, 11, 12, 15]},
        {"territory_id": 101, "territory_type": "ocean", "province_ids": [13, 14]},
    ]
    adjacencies = {(10, 11), (12, 13), (13, 14)}

    findings = find_fractioned_naval_regions(territories, provinces, adjacencies)
    assert len(findings) == 1
    assert findings[0]["territory_id"] == 100
    assert findings[0]["detached_provinces"] == [12, 15]

    rep_territories, rep_provinces, moved = repair_fractioned_naval_regions(
        territories, provinces, adjacencies
    )
    assert moved == 2
    assert find_fractioned_naval_regions(rep_territories, rep_provinces, adjacencies) == []
    by_pid = {p["province_id"]: p["territory_id"] for p in rep_provinces}
    assert by_pid[10] == 100 and by_pid[11] == 100
    assert by_pid[12] == 101
    assert by_pid[15] == 102
    assert any(t["territory_id"] == 102 and t["province_ids"] == [15] for t in rep_territories)


def test_map_localization_keys_count_as_used_in_release_liveness(tmp_path: Path) -> None:
    map_dir = tmp_path / "map"
    (map_dir / "supplyareas").mkdir(parents=True)
    (map_dir / "continent.txt").write_text(
        "continents = {\n\tlevant\n\tarabia\n}\n",
        encoding="utf-8",
    )
    (map_dir / "adjacency_rules.txt").write_text(
        """adjacency_rule = {
    name = "BAB_EL_MANDEB_STRAIT"
    is_disabled = {
        has_global_flag = bab_el_mandeb_closed
        tooltip = bab_el_mandeb_closed_tt
    }
    icon = 1
}
""",
        encoding="utf-8",
    )
    (map_dir / "supplyareas" / "1-Levant.txt").write_text(
        'supply_area = {\n\tid = 1\n\tname = "CUSTOM_SUPPLY_AREA_NAME"\n\tstates = { 1 }\n}\n',
        encoding="utf-8",
    )
    mod = Mod(tmp_path)
    for key, text in {
        "PROV1": "Jerusalem",
        "PROV2048": "Haifa",
        "SUPPLYAREA_1": "Levant Supply Area",
        "CUSTOM_SUPPLY_AREA_NAME": "Levant Supply Area",
        "levant": "Levant",
        "levant_adj": "Levantine",
        "arabia": "Arabia",
        "arabia_adj": "Arabian",
        "BAB_EL_MANDEB_STRAIT": "Bab el-Mandeb",
        "bab_el_mandeb_closed_tt": "Closed by blockade",
        "PROV_NOT_A_PROVINCE": "Unused bogus key",
        "UNRELATED_UNUSED_KEY": "Unused key",
    }.items():
        mod.set_loc(key, text)

    report = mod.analyze_content_liveness()
    for used_key in (
        "PROV1",
        "PROV2048",
        "SUPPLYAREA_1",
        "CUSTOM_SUPPLY_AREA_NAME",
        "levant",
        "levant_adj",
        "arabia",
        "arabia_adj",
        "BAB_EL_MANDEB_STRAIT",
        "bab_el_mandeb_closed_tt",
    ):
        assert used_key not in report.unused_localization, used_key
    assert "PROV_NOT_A_PROVINCE" in report.unused_localization
    assert "UNRELATED_UNUSED_KEY" in report.unused_localization


def test_unowned_impassable_margin_state_skips_missing_state_owner_warning(
    tmp_path: Path,
) -> None:
    states_dir = tmp_path / "history" / "states"
    states_dir.mkdir(parents=True)
    (states_dir / "1-Margin.txt").write_text(
        "state = {\n"
        "\tid = 1\n"
        '\tname = "STATE_1"\n'
        "\tmanpower = 1000\n"
        "\tstate_category = wasteland\n"
        "\timpassable = yes\n"
        "\thistory = { }\n"
        "\tprovinces = { 1 }\n"
        "}\n",
        encoding="utf-8",
    )
    (states_dir / "2-Playable.txt").write_text(
        "state = {\n"
        "\tid = 2\n"
        '\tname = "STATE_2"\n'
        "\tmanpower = 1000\n"
        "\tstate_category = rural\n"
        "\thistory = { }\n"
        "\tprovinces = { 2 }\n"
        "}\n",
        encoding="utf-8",
    )
    mod = Mod(tmp_path)
    missing_owner_states = [
        issue.state_id
        for issue in mod.validate(stage="build")
        if issue.code == "missing_state_owner"
    ]
    assert missing_owner_states == [2]


def test_east_west_wrap_seam_coastal_and_port_spawn_with_non_wrapping_railways(
    tmp_path: Path,
) -> None:
    from hoi4.map_editing import parse_map_buildings
    from hoi4.mapgen import export_from_province_mask

    # 32x16 regional map (wrap_east_west=False):
    # Top band (y=0..7):
    #   x=0..7:   prov 1 (ocean, SR 5)
    #   x=8..15:  prov 2 (land, state 1)  -> direct coast to sea 1
    #   x=16..23: prov 3 (land, state 1)  -> inland (only borders land + lake)
    #   x=24..31: prov 4 (land, state 2)  -> touches sea 1 ONLY across x=31 <-> x=0
    # Bottom band (y=8..15):
    #   x=0..7:   prov 5 (land, state 3)  -> touches sea 1 at y=7|8, and touches
    #                                        prov 6 ONLY across x=0 <-> x=31
    #   x=8..23:  prov 7 (lake, SR 6)     -> separates prov 5 from inland states
    #   x=24..31: prov 6 (land, state 4)  -> inland, touches prov 4 above and
    #                                        prov 5 only across the E-W wrap seam
    c_sea = (10, 40, 180)
    c_lake = (40, 170, 210)
    c_p2 = (180, 60, 40)
    c_p3 = (60, 180, 60)
    c_p4 = (180, 160, 40)
    c_p5 = (160, 80, 180)
    c_p6 = (200, 120, 70)
    arr = np.zeros((16, 32, 3), dtype=np.uint8)
    arr[0:8, 0:8] = c_sea
    arr[0:8, 8:16] = c_p2
    arr[0:8, 16:24] = c_p3
    arr[0:8, 24:32] = c_p4
    arr[8:16, 0:8] = c_p5
    arr[8:16, 8:24] = c_lake
    arr[8:16, 24:32] = c_p6
    img = Image.fromarray(arr, mode="RGB")

    provinces = [
        {"province_id": 1, "rgb": c_sea, "type": "ocean", "territory_id": 5},
        {"province_id": 2, "rgb": c_p2, "type": "land", "territory_id": 1},
        {"province_id": 3, "rgb": c_p3, "type": "land", "territory_id": 1},
        {"province_id": 4, "rgb": c_p4, "type": "land", "territory_id": 2},
        {"province_id": 5, "rgb": c_p5, "type": "land", "territory_id": 3},
        {"province_id": 6, "rgb": c_p6, "type": "land", "territory_id": 4},
        {"province_id": 7, "rgb": c_lake, "type": "lake", "territory_id": 6},
    ]
    states = [
        {"state_id": 1, "territory_type": "land", "province_ids": [2, 3]},
        {"state_id": 2, "territory_type": "land", "province_ids": [4]},
        {"state_id": 3, "territory_type": "land", "province_ids": [5]},
        {"state_id": 4, "territory_type": "land", "province_ids": [6]},
        {"state_id": 5, "territory_type": "ocean", "province_ids": [1]},
        {"state_id": 6, "territory_type": "lake", "province_ids": [7]},
    ]
    export_from_province_mask(
        img,
        provinces,
        tmp_path,
        state_metadata=states,
        wrap_east_west=False,
    )

    def_rows = {
        int(row[0]): row
        for row in csv.reader(
            (tmp_path / "map/definition.csv").read_text(encoding="utf-8").splitlines(),
            delimiter=";",
        )
        if row and row[0].isdigit()
    }
    # Direct coasts (2, 5) AND E-W wrap-seam coast (4) must be coastal; inland (3, 6) stay false.
    assert def_rows[2][5] == "true"
    assert def_rows[3][5] == "false"
    assert def_rows[4][5] == "true"
    assert def_rows[5][5] == "true"
    assert def_rows[6][5] == "false"

    buildings, malformed = parse_map_buildings(
        (tmp_path / "map/buildings.txt").read_text(encoding="utf-8")
    )
    assert malformed == []
    spawns_by_state = {
        entry.state_id: entry.adjacent_sea_province
        for entry in buildings
        if entry.building == "naval_base_spawn"
    }
    assert spawns_by_state == {1: 1, 2: 1, 3: 1}

    # Railways MUST still respect wrap_east_west=False: interior states 1-2-4 connect,
    # while state 3 (prov 5) does NOT connect to state 4 (prov 6) across x=0 <-> x=31.
    railways_lines = [
        line.strip()
        for line in (tmp_path / "map/railways.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    railway_paths = [
        tuple(int(tok) for tok in line.split()[2:])
        for line in railways_lines
    ]
    assert railway_paths, "expected interior railways between states 1, 2, and 4"
    assert all(5 not in path for path in railway_paths), railway_paths
    assert [
        issue for issue in Mod(tmp_path).validate(stage="build") if issue.severity == "error"
    ] == []


def test_position_rounding_boundary_rechecks_province_membership(tmp_path: Path) -> None:
    from hoi4.map_topology import ProvinceGrid
    from hoi4.mapgen.hoi4_export import compute_province_centroids, export_positions_txt

    # Construct a province whose arithmetic centroid lies in col=0 before rounding
    # (x = 0.9995005...) so 3-decimal formatting ("1.000") would cross into col=1
    # (province 2)!
    # 2001 pixels of prov 1 in col=0 (rows 0..2000) + 1 pixel at (row=0, col=1000)
    # -> mean_col = 1000 / 2002 = 0.4995004995 -> cand_x = 0.9995004995 -> "1.000"!
    width, height = 1001, 2001
    c_p1 = (180, 40, 40)
    c_p2 = (40, 140, 180)
    arr = np.empty((height, width, 3), dtype=np.uint8)
    arr[:, :] = c_p2
    arr[:, 0] = c_p1
    arr[0, 1000] = c_p1
    img = Image.fromarray(arr, mode="RGB")

    provinces = [
        {"province_id": 1, "rgb": c_p1, "type": "land", "territory_id": 1},
        {"province_id": 2, "rgb": c_p2, "type": "land", "territory_id": 2},
    ]

    centroids = compute_province_centroids(provinces, img, hoi4_coords=True)
    pos_path = tmp_path / "positions.txt"
    written = export_positions_txt(provinces, img, pos_path, centroids=centroids)

    grid_arr = np.full((height, width), 2, dtype=np.int32)
    grid_arr[:, 0] = 1
    grid_arr[0, 1000] = 1
    grid = ProvinceGrid(width=width, height=height, grid=grid_arr)

    # Every formatted 3-decimal coordinate written to positions.txt MUST resolve
    # back to its owning province on ProvinceGrid.
    for pid, (x, z) in written.items():
        rx = float(f"{x:.3f}")
        rz = float(f"{z:.3f}")
        assert grid.province_at(rx, rz) == pid, (pid, (x, z), (rx, rz))
    # Province 1 snapped to an interior pixel center in col=0 (x=0.5), NOT 1.000!
    assert f"{written[1][0]:.3f}" == "0.500"
    assert "0.500 " in pos_path.read_text(encoding="utf-8")

    # Also verify export_positions_txt catches and snaps an explicitly supplied
    # boundary-crossing centroid like (0.9997501, 500.5) as well as a vertical
    # boundary-crossing centroid near the top edge (z = 2000.9998 -> 2001.000).
    small_arr = np.empty((10, 4, 3), dtype=np.uint8)
    small_arr[:, :] = c_p2
    small_arr[:, 0] = c_p1
    small_img = Image.fromarray(small_arr, mode="RGB")
    small_grid_arr = np.full((10, 4), 2, dtype=np.int32)
    small_grid_arr[:, 0] = 1
    small_grid = ProvinceGrid(width=4, height=10, grid=small_grid_arr)

    explicit_out = tmp_path / "explicit_positions.txt"
    reconciled = export_positions_txt(
        provinces,
        small_img,
        explicit_out,
        centroids={
            1: (0.9997501, 5.5),
            2: (2.5, 9.9998),
        },
    )
    for pid, (x, z) in reconciled.items():
        assert small_grid.province_at(float(f"{x:.3f}"), float(f"{z:.3f}")) == pid
    assert f"{reconciled[1][0]:.3f}" == "0.500"
    assert f"{reconciled[2][1]:.3f}" == "9.500"


def test_repair_x_crossings_rejects_connectivity_breaking_candidates() -> None:
    from collections import deque

    from hoi4.mapgen import find_x_crossings, repair_x_crossings

    # Every candidate replacement at the central crossing (1, 1) removes an
    # articulation pixel from provinces 1..4; repair_x_crossings must reject all
    # connectivity-breaking moves rather than splitting a province.
    matrix = [
        [5, 1, 2, 6],
        [1, 1, 2, 2],
        [3, 3, 4, 4],
        [7, 3, 4, 8],
    ]
    palette = {pid: (pid * 25, 40 + pid * 15, 220 - pid * 20) for pid in range(1, 9)}
    arr = np.array([[palette[pid] for pid in row] for row in matrix], dtype=np.uint8)
    img = Image.fromarray(arr, mode="RGB")

    assert find_x_crossings(img, wrap_east_west=False) == [(1, 1)]
    repaired, changed = repair_x_crossings(img, wrap_east_west=False)
    assert changed == 0
    out_arr = np.asarray(repaired)
    assert np.array_equal(out_arr, arr)
    assert find_x_crossings(repaired, wrap_east_west=False) == [(1, 1)]

    # Verify every province 1..4 remains a single 4-connected component.
    for pid in (1, 2, 3, 4):
        coords = {
            (int(r), int(c))
            for r, c in np.argwhere(np.all(out_arr == np.array(palette[pid]), axis=-1))
        }
        assert len(coords) == 3
        start = next(iter(coords))
        seen = {start}
        q = deque([start])
        while q:
            r, c = q.popleft()
            for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
                if (nr, nc) in coords and (nr, nc) not in seen:
                    seen.add((nr, nc))
                    q.append((nr, nc))
        assert seen == coords, f"province {pid} was disconnected: {coords}"
