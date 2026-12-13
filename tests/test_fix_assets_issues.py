"""Regression tests for asset subsystem issues (#247, #286, #376, #396, #402)."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hoi4 import Mod
from hoi4.assets import (
    export_portrait_from_mod,
    find_portrait_path,
    import_flag_to_mod,
    import_icon_to_mod,
    plan_icon_asset,
)
from hoi4.gemini_images import GeminiImageGenerator

Image = pytest.importorskip("PIL.Image")


def _dxt5_supported() -> bool:
    buffer = io.BytesIO()
    try:
        Image.new("RGBA", (4, 4)).save(buffer, format="DDS", pixel_format="DXT5")
    except (KeyError, OSError, ValueError):
        return False
    return buffer.getvalue()[84:88] == b"DXT5"


requires_dxt5 = pytest.mark.skipif(not _dxt5_supported(), reason="Pillow cannot encode DXT5 DDS")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_image(
    path: Path,
    size: tuple[int, int] = (64, 40),
    color: tuple[int, int, int, int] = (200, 30, 40, 255),
) -> Path:
    Image.new("RGBA", size, color).save(path, format="PNG")
    return path


# ── Issue #247: Game / base-mod tag guard on Mod.import_flag_to_mod ───────────


class TestFlagVanillaTagGuard:
    def test_refuses_game_tag_without_overwrite_vanilla(self, tmp_path: Path) -> None:
        mod_root = tmp_path / "mod"
        install = tmp_path / "hoi4"
        _write(
            install / "common/country_tags/00_countries.txt",
            'SIC = "countries/SIC.txt"\n',
        )
        _write(install / "common/countries/SIC.txt", "color = { 1 2 3 }\n")
        source = _make_image(tmp_path / "flag.png")

        mod = Mod(mod_root, hoi4_install=install)

        with pytest.raises(ValueError, match="overwrite_vanilla"):
            mod.import_flag_to_mod("SIC", source)
        with pytest.raises(ValueError, match="overwrite_vanilla"):
            mod.import_flag_to_mod("sic", source)

        assert mod.preview() == ""

    def test_allows_game_tag_with_overwrite_vanilla_or_explicit_ideologies(
        self, tmp_path: Path
    ) -> None:
        install = tmp_path / "hoi4"
        _write(
            install / "common/country_tags/00_countries.txt",
            'SIC = "countries/SIC.txt"\n',
        )
        _write(install / "common/countries/SIC.txt", "color = { 1 2 3 }\n")
        source = _make_image(tmp_path / "flag.png")

        mod_all = Mod(tmp_path / "mod_all", hoi4_install=install)
        variants = mod_all.import_flag_to_mod("SIC", source, overwrite_vanilla=True)
        assert [item.ideology for item in variants] == [
            None,
            "neutrality",
            "democratic",
            "fascism",
            "communism",
        ]

        mod_one = Mod(tmp_path / "mod_one", hoi4_install=install)
        single = mod_one.import_flag_to_mod("SIC", source, ideologies=["fascism"])
        assert [item.ideology for item in single] == ["fascism"]
        assert "gfx/flags/SIC_fascism.tga" in mod_one.preview()

        with pytest.raises(ValueError, match="not both"):
            mod_one.import_flag_to_mod(
                "SIC", source, overwrite_vanilla=True, ideologies=["fascism"]
            )

    def test_refuses_base_mod_tag_without_overwrite_vanilla(self, tmp_path: Path) -> None:
        base_mod = tmp_path / "base_mod"
        _write(
            base_mod / "common/country_tags/base_countries.txt",
            'BAS = "countries/BAS.txt"\n',
        )
        _write(base_mod / "common/countries/BAS.txt", "color = { 10 20 30 }\n")
        source = _make_image(tmp_path / "flag.png")

        mod = Mod(tmp_path / "mod", base_mod_paths=[base_mod])

        with pytest.raises(ValueError, match="overwrite_vanilla"):
            mod.import_flag_to_mod("BAS", source)
        assert mod.preview() == ""

        variants = mod.import_flag_to_mod("BAS", source, overwrite_vanilla=True)
        assert len(variants) == 5

    def test_allows_custom_tag_with_install_configured(self, tmp_path: Path) -> None:
        install = tmp_path / "hoi4"
        _write(
            install / "common/country_tags/00_countries.txt",
            'SIC = "countries/SIC.txt"\n',
        )
        source = _make_image(tmp_path / "flag.png")

        mod = Mod(tmp_path / "mod", hoi4_install=install)
        result = mod.import_flag_to_mod("ZZZ", source)
        assert [item.ideology for item in result] == [None]


# ── Issue #286: Validate all portrait format preferences before matching ──────


class TestPortraitPreferenceValidation:
    def test_rejects_invalid_extension_after_match(self, tmp_path: Path) -> None:
        portrait = tmp_path / "gfx" / "leaders" / "TST" / "leader.dds"
        portrait.parent.mkdir(parents=True)
        portrait.write_bytes(b"DDS placeholder")

        with pytest.raises(ValueError, match="Unsupported portrait preference"):
            find_portrait_path(tmp_path, "TST", "leader", preference=("dds", "webp"))

        with pytest.raises(ValueError, match="Unsupported portrait preference"):
            find_portrait_path(
                tmp_path, "TST", "leader", preference=(ext for ext in ("dds", "bmp"))
            )

    def test_export_portrait_validates_all_preferences_before_writing(
        self, tmp_path: Path
    ) -> None:
        portrait = tmp_path / "gfx" / "leaders" / "TST" / "leader.dds"
        portrait.parent.mkdir(parents=True)
        portrait.write_bytes(b"DDS placeholder")
        destination = tmp_path / "exported.dds"

        with pytest.raises(ValueError, match="Unsupported portrait preference"):
            export_portrait_from_mod(
                tmp_path, "TST", "leader", destination, preference=("dds", "webp")
            )
        assert not destination.exists()

    def test_single_string_dot_prefix_and_bytes_preferences(self, tmp_path: Path) -> None:
        portrait = tmp_path / "gfx" / "leaders" / "TST" / "leader.dds"
        portrait.parent.mkdir(parents=True)
        portrait.write_bytes(b"DDS placeholder")

        assert find_portrait_path(tmp_path, "TST", "leader", preference="dds") == portrait
        assert find_portrait_path(tmp_path, "TST", "leader", preference=(".DDS", ".TGA")) == (
            portrait
        )
        with pytest.raises(ValueError, match="Unsupported portrait preference"):
            find_portrait_path(tmp_path, "TST", "leader", preference=("..dds",))
        with pytest.raises(TypeError, match="preference"):
            find_portrait_path(tmp_path, "TST", "leader", preference=b"dds")  # type: ignore[arg-type]


# ── Issue #376: Cross-file duplicate sprite check between goals and shine ─────


class TestFocusShineCrossFileCollision:
    @requires_dxt5
    def test_focus_shine_does_not_duplicate_staged_sprite(self, tmp_path: Path) -> None:
        source = _make_image(tmp_path / "icon.png", size=(20, 20))
        mod = Mod(tmp_path / "mod")
        mod.import_focus_icon("focus_example_shine", source, shine=False)
        before = mod.preview()

        with pytest.raises(ValueError, match=r"GFX_focus_example_shine.*mod_goals\.gfx"):
            mod.import_focus_icon("focus_example", source)

        assert mod.preview() == before

    @requires_dxt5
    def test_reverse_and_saved_cross_target_collisions_are_rejected(
        self, tmp_path: Path
    ) -> None:
        source = _make_image(tmp_path / "icon.png", size=(20, 20))

        # Reverse order: shine sprite staged first, then focus named *_shine without shine.
        mod_rev = Mod(tmp_path / "mod_rev")
        mod_rev.import_focus_icon("focus_example", source)
        before_rev = mod_rev.preview()
        with pytest.raises(ValueError, match=r"GFX_focus_example_shine.*mod_rev_goals_shine\.gfx"):
            mod_rev.import_focus_icon("focus_example_shine", source, shine=False)
        assert mod_rev.preview() == before_rev

        # Normal sprite already placed in the shine file.
        mod_swapped = Mod(tmp_path / "mod_swapped")
        mod_swapped.import_focus_icon(
            "focus_example",
            source,
            shine=False,
            gfx_file="interface/mod_swapped_goals_shine.gfx",
        )
        before_swapped = mod_swapped.preview()
        with pytest.raises(ValueError, match=r"GFX_focus_example.*mod_swapped_goals_shine\.gfx"):
            mod_swapped.import_focus_icon("focus_example", source)
        assert mod_swapped.preview() == before_swapped

        # Saved on disk, then reopened in a new Mod instance.
        saved_root = tmp_path / "mod_saved"
        mod_first = Mod(saved_root)
        mod_first.import_focus_icon("focus_example_shine", source, shine=False)
        mod_first.save(require_changes=True)

        reopened = Mod(saved_root)
        with pytest.raises(ValueError, match=r"GFX_focus_example_shine"):
            reopened.import_focus_icon("focus_example", source)
        assert reopened.preview() == ""

    @requires_dxt5
    def test_plan_icon_asset_checks_sibling_target_even_with_empty_declared_gfx(
        self, tmp_path: Path
    ) -> None:
        source = _make_image(tmp_path / "icon.png", size=(20, 20))
        root = tmp_path / "mod"
        import_icon_to_mod(root, "focus", "focus_example_shine", source, shine=False)

        with pytest.raises(ValueError, match=r"GFX_focus_example_shine"):
            plan_icon_asset(
                root,
                "focus",
                "focus_example",
                source,
                read=lambda path: path.read_bytes() if path.is_file() else None,
                shine=True,
                declared_gfx=(),
            )

        # Re-importing an ordinary focus with shine remains an idempotent no-op.
        mod = Mod(tmp_path / "idempotent")
        mod.import_focus_icon("focus_clean", source)
        mod.save(require_changes=True)
        reopened = Mod(tmp_path / "idempotent")
        assert reopened.import_focus_icon("focus_clean", source) == "GFX_focus_clean"
        assert reopened.preview() == ""


# ── Issue #396: Single ideology string must not split into character flags ────


class TestSingleStringIterableParameters:
    def test_single_ideology_name_produces_one_variant_standalone(self, tmp_path: Path) -> None:
        source = _make_image(tmp_path / "flag.png")
        mod_root = tmp_path / "mod"

        sets = import_flag_to_mod(mod_root, "ZZZ", source, ideologies="fascism")

        assert [item.ideology for item in sets] == ["fascism"]
        for subdir in ("", "medium", "small"):
            folder = mod_root / "gfx" / "flags" / subdir if subdir else mod_root / "gfx" / "flags"
            written = sorted(path.name for path in folder.iterdir() if path.is_file())
            assert written == ["ZZZ_fascism.tga"]

    def test_single_ideology_name_on_mod_and_invalid_inputs(self, tmp_path: Path) -> None:
        source = _make_image(tmp_path / "flag.png")
        mod = Mod(tmp_path / "mod")

        sets = mod.import_flag_to_mod("ZZZ", source, ideologies="fascism")
        assert [item.ideology for item in sets] == ["fascism"]
        saved = mod.save(require_changes=True)
        assert len(saved.written_files) == 3

        with pytest.raises(ValueError, match="flag ideology"):
            import_flag_to_mod(tmp_path / "empty_str", "ZZZ", source, ideologies="")
        with pytest.raises(TypeError, match="ideologies"):
            import_flag_to_mod(
                tmp_path / "bytes_arg",
                "ZZZ",
                source,
                ideologies=b"fascism",  # type: ignore[arg-type]
            )

    def test_gemini_reference_images_treats_single_path_as_one_entry(
        self, tmp_path: Path
    ) -> None:
        reference = _make_image(tmp_path / "ref.png", size=(48, 32))
        jpeg_buffer = io.BytesIO()
        Image.new("RGB", (768, 512), (40, 80, 120)).save(jpeg_buffer, format="JPEG")
        encoded_jpeg = base64.b64encode(jpeg_buffer.getvalue()).decode("ascii")
        recorded: list[dict[str, Any]] = []

        class _FakeInteractions:
            def create(self, **kwargs: Any) -> Any:
                recorded.append(kwargs)
                return SimpleNamespace(
                    output_image=SimpleNamespace(data=encoded_jpeg, mime_type="image/jpeg")
                )

        generator = GeminiImageGenerator(client=SimpleNamespace(interactions=_FakeInteractions()))
        generator.generate_flag_candidate(
            "Blue flag", tmp_path / "out_str.png", reference_images=str(reference)
        )
        generator.generate_flag_candidate(
            "Blue flag", tmp_path / "out_path.png", reference_images=reference
        )
        assert len(recorded) == 2
        for call in recorded:
            image_parts = [part for part in call["input"] if part["type"] == "image"]
            assert len(image_parts) == 1

        with pytest.raises(TypeError, match="reference_images"):
            generator.generate_flag_candidate(
                "Blue flag",
                tmp_path / "out_bytes.png",
                reference_images=b"ref.png",  # type: ignore[arg-type]
            )


# ── Issue #402: Atomic rollback on failed multi-file asset staging ────────────


def _existing_flag_targets(root: Path, tag: str = "TST") -> tuple[Path, Path, Path]:
    targets = (
        root / f"gfx/flags/{tag}.tga",
        root / f"gfx/flags/medium/{tag}.tga",
        root / f"gfx/flags/small/{tag}.tga",
    )
    for index, target in enumerate(targets):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"old-{tag}-{index}".encode())
    return targets


def _fail_reading(monkeypatch: pytest.MonkeyPatch, blocked: Path) -> None:
    real_read_bytes = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self == blocked:
            raise PermissionError(13, "Permission denied", str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


class TestAssetStagingAtomicity:
    def test_failed_flag_import_leaves_no_partial_asset_in_preview(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = _make_image(tmp_path / "flag.png", size=(320, 240))
        root = tmp_path / "mod"
        targets = _existing_flag_targets(root)
        mod = Mod(root)
        _fail_reading(monkeypatch, targets[1])

        with pytest.raises(PermissionError):
            mod.import_flag_to_mod("TST", source)

        assert mod.preview() == ""
        assert mod._pending_asset_writes == {}
        assert mod._pending_asset_baselines == {}
        assert "assets" not in mod._dirty

    def test_failed_flag_import_is_not_written_by_later_save(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = _make_image(tmp_path / "flag.png", size=(320, 240))
        root = tmp_path / "mod"
        targets = _existing_flag_targets(root)
        originals = {target: target.read_bytes() for target in targets}
        mod = Mod(root)
        _fail_reading(monkeypatch, targets[1])

        with pytest.raises(PermissionError):
            mod.import_flag_to_mod("TST", source)

        mod.set_loc("asset_import_rollback_probe", "probe")
        mod.save(require_changes=True)

        assert targets[0].read_bytes() == originals[targets[0]]
        assert targets[2].read_bytes() == originals[targets[2]]

    def test_failed_flag_import_preserves_earlier_staged_assets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = _make_image(tmp_path / "flag.png", size=(320, 240))
        root = tmp_path / "mod"
        tst_targets = _existing_flag_targets(root, "TST")
        mod = Mod(root)
        aaa_sets = mod.import_flag_to_mod("AAA", source)
        before_writes = dict(mod._pending_asset_writes)
        before_baselines = dict(mod._pending_asset_baselines)
        before_preview = mod.preview()

        _fail_reading(monkeypatch, tst_targets[1])
        with pytest.raises(PermissionError):
            mod.import_flag_to_mod("TST", source)

        assert mod._pending_asset_writes == before_writes
        assert mod._pending_asset_baselines == before_baselines
        assert mod.preview() == before_preview
        assert set(aaa_sets[0].paths) == set(mod._pending_asset_writes)

    def test_restaging_already_staged_asset_reuses_captured_baseline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first_source = _make_image(tmp_path / "red.png", color=(220, 20, 20, 255))
        second_source = _make_image(tmp_path / "blue.png", color=(20, 20, 220, 255))
        root = tmp_path / "mod"
        targets = _existing_flag_targets(root)
        original_first = targets[0].read_bytes()
        mod = Mod(root)

        mod.import_flag_to_mod("TST", first_source)
        _fail_reading(monkeypatch, targets[0])
        mod.import_flag_to_mod("TST", second_source)

        assert mod._pending_asset_baselines[targets[0]] == original_first
