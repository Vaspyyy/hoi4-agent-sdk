"""Tests for HOI4 ``interface/*.gui`` authoring, validation, and general UI ``.gfx`` sprites."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from hoi4 import (
    AlreadyExistsError,
    GuiElement,
    GuiWindow,
    Mod,
    NotFoundError,
    ReadOnlyError,
    gui_background,
    gui_button,
    gui_container,
    gui_gridbox,
    gui_icon,
    gui_overlapping_box,
    gui_text,
)
from hoi4.assets import render_sprite_type
from hoi4.gui import (
    load_gui_windows_file,
    load_gui_windows_text,
    serialize_gui_file,
    serialize_gui_window,
)
from hoi4.syntax import parse

Image = pytest.importorskip("PIL.Image")


def _dxt5_supported() -> bool:
    buffer = io.BytesIO()
    try:
        Image.new("RGBA", (4, 4)).save(buffer, format="DDS", pixel_format="DXT5")
    except (KeyError, OSError, ValueError):
        return False
    return buffer.getvalue()[84:88] == b"DXT5"


requires_dxt5 = pytest.mark.skipif(
    not _dxt5_supported(), reason="Pillow cannot encode DXT5 DDS"
)

_HOI4_INSTALL = Path(
    os.environ.get(
        "HOI4_INSTALL_DIR",
        str(Path.home() / ".local" / "share" / "Steam" / "steamapps" / "common" / "Hearts of Iron IV"),
    )
)
requires_hoi4 = pytest.mark.skipif(
    not (_HOI4_INSTALL / "interface").is_dir(),
    reason="HOI4 install directory not available",
)


def _make_png(
    path: Path,
    size: tuple[int, int] = (256, 64),
    color: tuple[int, int, int, int] = (32, 44, 53, 255),
) -> Path:
    Image.new("RGBA", size, color).save(path, format="PNG")
    return path


def _dds_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        assert image.format == "DDS"
        return image.size


class TestGuiModelsAndSerialization:
    def test_round_trip_all_clausewitz_element_types(self) -> None:
        window = GuiWindow(
            name="tss_situation_room_window",
            position=(0, 0),
            size=("100%", 240),
            orientation="UPPER_LEFT",
            clipping=False,
            moveable=False,
            elements=[
                gui_background(
                    "background",
                    quad_texture_sprite="GFX_tiled_window_thin_border",
                    alwaystransparent=True,
                ),
                gui_icon(
                    "cabinet_seal_icon",
                    sprite_type="GFX_tss_seal",
                    position=(16, 12),
                    orientation="UPPER_LEFT",
                    frame=2,
                    scale=0.85,
                    pdx_tooltip="TSS_SEAL_TT",
                    pdx_tooltip_delayed="TSS_SEAL_DELAYED_TT",
                ),
                gui_text(
                    "cabinet_header",
                    text="TSS_CABINET_HEADER",
                    font="hoi_24header",
                    position=(80, 14),
                    format="left",
                    max_width=380,
                    max_height=28,
                    fixedsize=True,
                ),
                gui_button(
                    "cabinet_refresh_btn",
                    quad_texture_sprite="GFX_tss_btn",
                    position=(-36, 12),
                    orientation="UPPER_RIGHT",
                    button_text="TSS_REFRESH",
                    button_font="hoi_16mbs",
                    clicksound="click_default",
                    pdx_tooltip="TSS_REFRESH_TT",
                ),
                gui_gridbox(
                    "cabinet_meters_grid",
                    position=(16, 60),
                    size=(460, 120),
                    slotsize=(230, 30),
                    format="UPPER_LEFT",
                    max_slots_horizontal=2,
                ),
                gui_overlapping_box(
                    "cabinet_overlays_box",
                    position=(16, 190),
                    size=(460, 32),
                    spacing=4.0,
                    format="left",
                ),
                GuiElement(
                    kind="editBoxType",
                    name="cabinet_search_box",
                    position=(16, 226),
                    size=(200, 20),
                    font="hoi_16mbs",
                ),
                gui_container(
                    "nested_status_box",
                    position=(16, 224),
                    size=(460, 16),
                    clipping=True,
                    elements=[
                        gui_text(
                            "nested_status_label",
                            text="TSS_STATUS_LABEL",
                            font="hoi_16mbs",
                            position=(0, 0),
                            max_width=460,
                            max_height=16,
                        )
                    ],
                ),
            ],
        )

        text = serialize_gui_file([window])
        assert parse(text).problems == []
        assert "guiTypes = {" in text
        assert 'containerWindowType = {\n\t\tname = "tss_situation_room_window"' in text
        assert "size = { width = 100% height = 240 }" in text
        assert "size = { x = 460 y = 32 }" in text  # OverlappingElementsBoxType uses x/y
        assert "size = { width = 460 height = 120 }" in text  # gridboxType uses width/height
        assert "slotsize = { width = 230 height = 30 }" in text
        assert 'pdx_tooltip = "TSS_SEAL_TT"' in text
        assert 'pdx_tooltip_delayed = "TSS_SEAL_DELAYED_TT"' in text

        loaded = load_gui_windows_text(text)
        assert len(loaded) == 1
        parsed = loaded[0]
        assert parsed.name == "tss_situation_room_window"
        assert parsed.position == (0, 0)
        assert parsed.size == ("100%", 240)
        assert parsed.orientation == "UPPER_LEFT"
        assert parsed.clipping is False
        assert parsed.element_names() == {
            "background",
            "cabinet_seal_icon",
            "cabinet_header",
            "cabinet_refresh_btn",
            "cabinet_meters_grid",
            "cabinet_overlays_box",
            "cabinet_search_box",
            "nested_status_box",
            "nested_status_label",
        }
        assert parsed.sprite_references() == [
            ("background", "quadTextureSprite", "GFX_tiled_window_thin_border"),
            ("cabinet_seal_icon", "spriteType", "GFX_tss_seal"),
            ("cabinet_refresh_btn", "quadTextureSprite", "GFX_tss_btn"),
        ]

    def test_source_preserving_patch_keeps_macros_comments_and_siblings(self) -> None:
        original = (
            "@HEADER_Y = 12\r\n"
            "# Hand-tuned panel file\r\n"
            "guiTypes = {\r\n"
            "\t# First window\r\n"
            "\tcontainerWindowType = {\r\n"
            '\t\tname = "alpha_window"\r\n'
            "\t\tposition = { x = 0 y = @HEADER_Y }\r\n"
            "\t\tsize = { width = 400 height = 200 }\r\n"
            "\t\tclipping = yes # keep this comment\r\n"
            "\t\ticonType = {\r\n"
            '\t\t\tname = "alpha_icon"\r\n'
            '\t\t\tspriteType = "GFX_alpha"\r\n'
            "\t\t\tposition = { x = 10 y = 10 }\r\n"
            "\t\t}\r\n"
            "\t}\r\n"
            "\r\n"
            "\tcontainerWindowType = {\r\n"
            '\t\tname = "beta_window"\r\n'
            "\t\tposition = { x = 50 y = 50 }\r\n"
            "\t\tsize = { width = 200 height = 100 }\r\n"
            "\t}\r\n"
            "}\r\n"
        )
        windows = load_gui_windows_text(original)
        assert serialize_gui_file(windows, original) == original

        # Patch only size on alpha_window; beta_window, @HEADER_Y, comments, and icon stay intact.
        windows[0].size = (520, 260)
        windows[0].touched_fields.add("size")
        patched = serialize_gui_file(windows, original)
        assert "@HEADER_Y = 12\r\n" in patched
        assert "# Hand-tuned panel file\r\n" in patched
        assert "clipping = yes # keep this comment\r\n" in patched
        assert "size = { width = 520 height = 260 }" in patched
        assert '\t\tname = "beta_window"\r\n\t\tposition = { x = 50 y = 50 }' in patched
        assert parse(patched).problems == []

        # Delete beta_window; alpha_window and macros stay intact.
        deleted = serialize_gui_file([windows[0]], original)
        assert "beta_window" not in deleted
        assert "alpha_window" in deleted
        assert "@HEADER_Y = 12" in deleted
        assert parse(deleted).problems == []


class TestModGuiFacade:
    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    def test_patch_children_preserves_partial_fields_and_nested_source(
        self, tmp_path: Path, newline: str,
    ) -> None:
        path = tmp_path / "interface/panel.gui"
        path.parent.mkdir()
        original = '''guiTypes = {
    containerWindowType = {
        name = "panel"
        iconType = { name = "one" position = { x = 12 } } # keep slot
        containerWindowType = {
            name = "nested"
            iconType = {
                name = "two"
                position = { y = @ROW } # partial
                spriteType = "OLD" # keep me
                custom = { foo = bar }
            }
        }
        margin = { top = 7 }
    }
}
'''.replace("\n", newline)
        path.write_bytes(original.encode())
        mod = Mod(tmp_path)
        window = mod.get_gui_window("panel")
        mod.update_gui_window("panel", elements=[*window.elements, gui_text("third", text="LABEL")])
        mod.save(require_changes=True)
        appended = path.read_bytes().decode()
        assert original.split("        margin")[0] in appended
        assert 'name = "third"' in appended
        assert "margin = { top = 7 }" in appended
        mod = Mod(tmp_path)
        controls = mod.get_gui_window("panel").elements
        controls[1].elements[0].sprite_type = "NEW"
        mod.update_gui_window("panel", elements=controls)
        mod.save(require_changes=True)
        assert path.read_bytes().decode() == appended.replace('"OLD"', '"NEW"')
        mod = Mod(tmp_path)
        controls = mod.get_gui_window("panel").elements
        mod.update_gui_window("panel", elements=[controls[2], controls[0]])
        mod.save(require_changes=True)
        assert [e.name for e in Mod(tmp_path).get_gui_window("panel").elements] == ["third", "one"]
        assert "position = { x = 12 }" in path.read_text()
        assert "nested" not in path.read_text()

    def test_crud_preview_transaction_and_save(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path / "mod")

        # Dry-run transaction rolls back completely.
        with mod.transaction():
            mod.create_gui_window(
                "temp_panel",
                position=(10, 20),
                size=(300, 150),
                elements=[gui_text("temp_title", text="TEMP_TITLE")],
            )
            assert mod.list_gui_windows() == ["temp_panel"]
            assert "interface/temp_panel.gui" in mod.preview()
            assert "GUI window temp_panel: 1 element(s)" in mod.preview_summary()
        assert mod.list_gui_windows() == []
        assert mod.preview() == ""

        # Create, update, ensure, save, reopen.
        created = mod.create_gui_window(
            "tss_ledger_window",
            position=(0, 0),
            size=("100%", 210),
            elements=[
                gui_icon("seal_icon", sprite_type="GFX_tss_seal", position=(8, 8)),
                gui_button("close_btn", quad_texture_sprite="GFX_closebutton", position=(460, 8)),
            ],
        )
        assert created.path == (tmp_path / "mod/interface/tss_ledger_window.gui").resolve()
        with pytest.raises(AlreadyExistsError):
            mod.create_gui_window("tss_ledger_window")

        updated = mod.update_gui_window("tss_ledger_window", clipping=False, size=("100%", 260))
        assert updated.clipping is False
        assert updated.size == ("100%", 260)

        ensured_existing = mod.ensure_gui_window("tss_ledger_window", moveable=True)
        assert ensured_existing.moveable is True
        ensured_new = mod.ensure_gui_window(
            "tss_dev_window",
            position=(100, 100),
            size=(420, 320),
            elements=[gui_button("preset_btn", quad_texture_sprite="GFX_button")],
        )
        assert ensured_new.name == "tss_dev_window"
        assert mod.list_gui_windows() == ["tss_dev_window", "tss_ledger_window"]

        saved = mod.save(require_changes=True)
        ledger_path = (tmp_path / "mod/interface/tss_ledger_window.gui").resolve()
        dev_path = (tmp_path / "mod/interface/tss_dev_window.gui").resolve()
        assert {ledger_path, dev_path} <= set(saved.written_files)

        reopened = Mod(tmp_path / "mod", strict_loading=True)
        assert reopened.list_gui_windows() == ["tss_dev_window", "tss_ledger_window"]
        got = reopened.get_gui_window("tss_ledger_window")
        assert got.size == ("100%", 260)
        assert got.clipping is False
        assert got.moveable is True
        assert got.element_names() == {"seal_icon", "close_btn"}

        # Missing lookup with default vs NotFoundError.
        assert reopened.get_gui_window("nonexistent", default=None) is None
        with pytest.raises(NotFoundError, match="tss_ledger_window"):
            reopened.get_gui_window("tss_ledger_windo")

        # Delete window and save removes the now-empty file.
        reopened.delete_gui_window("tss_dev_window")
        assert "GUI window tss_dev_window: deleted" in reopened.preview_summary()
        reopened.save(require_changes=True)
        assert not dev_path.exists()
        assert reopened.list_gui_windows() == ["tss_ledger_window"]

    def test_inherited_gui_lookup_readonly_and_stage(self, tmp_path: Path) -> None:
        game = tmp_path / "game"
        vanilla_gui = game / "interface" / "vanilla_panel.gui"
        vanilla_gui.parent.mkdir(parents=True)
        vanilla_gui.write_text(
            'guiTypes = {\n'
            '\tcontainerWindowType = {\n'
            '\t\tname = "vanilla_win"\n'
            '\t\tposition = { x = 0 y = 0 }\n'
            '\t\tsize = { width = 200 height = 100 }\n'
            '\t\ticonType = { name = "v_icon" spriteType = "GFX_v" position = { x = 5 y = 5 } }\n'
            '\t}\n'
            '}\n',
            encoding="utf-8",
        )
        mod = Mod(tmp_path / "mod", hoi4_install=game)
        assert mod.list_gui_windows() == []
        assert mod.list_gui_windows(include_vanilla=True) == ["vanilla_win"]
        inherited = mod.get_gui_window("vanilla_win")
        assert inherited.element_names() == {"v_icon"}

        with pytest.raises(ReadOnlyError, match="load_inherited_content"):
            mod.update_gui_window("vanilla_win", clipping=True)
        with pytest.raises(ReadOnlyError):
            mod.ensure_gui_window("vanilla_win", clipping=True)
        with pytest.raises(ReadOnlyError):
            mod.delete_gui_window("vanilla_win")

        mod.load_inherited_content("interface/vanilla_panel.gui")
        mod.update_gui_window("vanilla_win", clipping=True)
        mod.save(require_changes=True)
        override = (tmp_path / "mod/interface/vanilla_panel.gui").read_text(encoding="utf-8")
        assert "clipping = yes" in override
        assert 'name = "v_icon"' in override

    def test_path_and_argument_validation(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path / "mod")
        with pytest.raises(ValueError, match=r"\.gui extension"):
            mod.create_gui_window("bad_ext", path="interface/bad.txt")
        with pytest.raises(ValueError, match="under interface/"):
            mod.create_gui_window("bad_dir", path="common/bad.gui")
        with pytest.raises(ValueError, match="2-tuple"):
            mod.create_gui_window("bad_pos", position=(1,))  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="GuiElement"):
            mod.create_gui_window("bad_elem", elements=["not_an_element"])  # type: ignore[list-item]
        assert mod.preview() == ""

    def test_duplicate_gui_window_name_reported_by_validate(self, tmp_path: Path) -> None:
        root = tmp_path / "mod"
        interface = root / "interface"
        interface.mkdir(parents=True)
        text = 'guiTypes = { containerWindowType = { name = "dup_win" } }\n'
        (interface / "a.gui").write_text(text, encoding="utf-8")
        (interface / "b.gui").write_text(text, encoding="utf-8")
        mod = Mod(root)
        codes = [issue.code for issue in mod.validate()]
        assert "duplicate_gui_window_name" in codes


class TestGuiAndScriptedGuiValidation:
    def test_scripted_gui_window_and_element_validation(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path / "mod")
        mod.create_gui_window(
            "tss_panel_window",
            size=(480, 200),
            elements=[
                gui_button("apply_btn", quad_texture_sprite="GFX_tss_btn", position=(10, 10)),
                gui_icon("status_icon", sprite_type="GFX_tss_status", position=(60, 10)),
                gui_text("header_txt", text="TSS_HDR", position=(120, 10)),
                gui_gridbox("rows_grid", position=(10, 50), size=(400, 100), slotsize=(400, 20)),
            ],
        )
        mod.create_gui_window(
            "tss_row_entry",
            size=(400, 20),
            elements=[
                gui_button("row_select_btn", quad_texture_sprite="GFX_tss_btn", position=(0, 0)),
            ],
        )
        mod.register_sprite("GFX_tss_btn", "gfx/interface/tss_btn.dds")
        mod.register_sprite("GFX_tss_status", "gfx/interface/tss_status.dds")

        # 1. Valid scripted_gui passes with 0 GUI/scripted_gui issues (even before save!).
        mod.create_definition(
            "scripted_gui",
            "tss_panel_ui",
            (
                'context_type = decision_category\n'
                'window_name = "tss_panel_window"\n'
                'dynamic_lists = {\n'
                '\trows_grid = {\n'
                '\t\tarray = global.tss_rows\n'
                '\t\tentry_container = tss_row_entry\n'
                '\t}\n'
                '}\n'
                'properties = {\n'
                '\tstatus_icon = { frame = tss_status_frame }\n'
                '}\n'
                'triggers = {\n'
                '\tapply_btn_click_enabled = { always = yes }\n'
                '\theader_txt_visible = { always = yes }\n'
                '\trow_select_btn_right_click_enabled = { always = yes }\n'
                '}\n'
                'effects = {\n'
                '\tapply_btn_click = { add_political_power = 1 }\n'
                '\trow_select_btn_right_click = { add_political_power = 1 }\n'
                '}\n'
            ),
        )
        issues = mod.validate(validate_icons=True)
        gui_codes = {
            issue.code
            for issue in issues
            if issue.code
            in {
                "unknown_scripted_gui_window",
                "unknown_scripted_gui_element",
                "unknown_gui_sprite",
            }
        }
        assert gui_codes == set()

        # 2. Missing window_name target -> error.
        mod.create_definition(
            "scripted_gui",
            "tss_broken_window_ui",
            'context_type = decision_category\nwindow_name = "no_such_window"\n',
        )
        # 3. Valid window, unknown button/trigger/property elements -> warnings.
        mod.create_definition(
            "scripted_gui",
            "tss_broken_elements_ui",
            (
                'context_type = decision_category\n'
                'window_name = "tss_panel_window"\n'
                'effects = {\n'
                '\tghost_button_click = { add_political_power = 1 }\n'
                '}\n'
                'triggers = {\n'
                '\tphantom_label_visible = { always = yes }\n'
                '}\n'
                'properties = {\n'
                '\tmissing_icon = { frame = 1 }\n'
                '}\n'
            ),
        )
        # 4. Unknown sprite in a GUI window -> warning when validate_icons=True.
        mod.create_gui_window(
            "tss_bad_sprite_window",
            elements=[
                gui_icon("bad_icon", sprite_type="GFX_not_declared_anywhere"),
                gui_icon("dynamic_icon", sprite_type="[GetDynamicIcon]"),
                gui_icon("empty_icon", sprite_type=""),
            ],
        )

        findings = mod.validate(validate_icons=True)
        win_errors = [i for i in findings if i.code == "unknown_scripted_gui_window"]
        elem_warnings = [i for i in findings if i.code == "unknown_scripted_gui_element"]
        sprite_warnings = [i for i in findings if i.code == "unknown_gui_sprite"]

        assert len(win_errors) == 1
        assert win_errors[0].severity == "error"
        assert "no_such_window" in win_errors[0].message

        assert len(elem_warnings) == 3
        assert all(w.severity == "warning" for w in elem_warnings)
        joined = "\n".join(w.message for w in elem_warnings)
        assert "ghost_button" in joined
        assert "phantom_label" in joined
        assert "missing_icon" in joined

        # Dynamic [GetDynamicIcon] and empty "" must NOT trigger unknown_gui_sprite.
        assert len(sprite_warnings) == 1
        assert sprite_warnings[0].severity == "warning"
        assert "GFX_not_declared_anywhere" in sprite_warnings[0].message

        # With validate_icons=False, sprite warnings are not emitted.
        no_icon_findings = mod.validate(validate_icons=False)
        assert not any(i.code == "unknown_gui_sprite" for i in no_icon_findings)

    def test_unsaved_gui_loc_key_counts_as_used_in_release_liveness(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path / "mod")
        mod.set_loc("TSS_PANEL_TITLE", "Situation Room")
        mod.create_gui_window(
            "tss_loc_window",
            elements=[gui_text("title", text="TSS_PANEL_TITLE")],
        )
        findings = mod.validate(stage="release")
        unused = [i for i in findings if i.code == "unused_localization"]
        assert not any("TSS_PANEL_TITLE" in i.message for i in unused)


class TestUiSpriteAndRegisterSpriteApi:
    def test_register_sprite_transactional_and_preserving(self, tmp_path: Path) -> None:
        root = tmp_path / "my_mod"
        gfx = root / "interface/tss_custom.gfx"
        gfx.parent.mkdir(parents=True)
        original = (
            "# Custom UI sprites\n"
            "spriteTypes = {\n"
            "\tSpriteType = {\n"
            '\t\tname = "GFX_existing"\n'
            '\t\ttexturefile = "gfx/interface/existing.dds"\n'
            "\t}\n"
            "}\n"
        )
        gfx.write_text(original, encoding="utf-8")
        mod = Mod(root)

        # Dry-run transaction rolls back cleanly.
        with mod.transaction():
            name = mod.register_sprite(
                "GFX_tss_bar",
                "gfx/interface/tss/bar.dds",
                gfx_file="interface/tss_custom.gfx",
                no_of_frames=10,
            )
            assert name == "GFX_tss_bar"
            assert "interface/tss_custom.gfx" in mod.preview()
            assert "GFX_tss_bar" in mod._known_sprite_names()
        assert mod.preview() == ""
        assert "GFX_tss_bar" not in mod._known_sprite_names()

        # Register, verify preservation, idempotency, overwrite protection.
        mod.register_sprite(
            "GFX_tss_bar",
            "gfx/interface/tss/bar.dds",
            gfx_file="interface/tss_custom.gfx",
            no_of_frames=10,
        )
        mod.save(require_changes=True)
        text = gfx.read_text(encoding="utf-8")
        assert "# Custom UI sprites\n" in text
        assert 'name = "GFX_existing"' in text
        assert 'name = "GFX_tss_bar"' in text
        assert 'texturefile = "gfx/interface/tss/bar.dds"' in text
        assert "noOfFrames = 10" in text

        reopened = Mod(root)
        # Re-registering identical entry is a no-op.
        assert (
            reopened.register_sprite(
                "GFX_tss_bar",
                "gfx/interface/tss/bar.dds",
                gfx_file="interface/tss_custom.gfx",
                no_of_frames=10,
            )
            == "GFX_tss_bar"
        )
        assert reopened.preview() == ""

        # Different definition with overwrite=False raises.
        with pytest.raises(FileExistsError, match="GFX_tss_bar"):
            reopened.register_sprite(
                "GFX_tss_bar",
                "gfx/interface/tss/bar_v2.dds",
                gfx_file="interface/tss_custom.gfx",
                no_of_frames=12,
                overwrite=False,
            )

        # Different .gfx file with duplicate sprite name raises ValueError.
        with pytest.raises(ValueError, match=r"tss_custom\.gfx"):
            reopened.register_sprite(
                "GFX_tss_bar",
                "gfx/interface/tss/bar_v2.dds",
                gfx_file="interface/other.gfx",
            )

        # overwrite=True updates cleanly.
        reopened.register_sprite(
            "GFX_tss_bar",
            "gfx/interface/tss/bar_v2.dds",
            gfx_file="interface/tss_custom.gfx",
            no_of_frames=12,
            overwrite=True,
        )
        reopened.save(require_changes=True)
        updated_text = gfx.read_text(encoding="utf-8")
        assert 'texturefile = "gfx/interface/tss/bar_v2.dds"' in updated_text
        assert "noOfFrames = 12" in updated_text

    @requires_dxt5
    def test_import_ui_sprite_native_size_resize_frames_and_validation(
        self, tmp_path: Path
    ) -> None:
        panel_png = _make_png(tmp_path / "panel.png", size=(320, 120))
        strip_png = _make_png(tmp_path / "strip.png", size=(400, 40), color=(245, 189, 105, 255))
        root = tmp_path / "tss_mod"
        mod = Mod(root)

        # Native size preserved when size=None; custom texture_path & gfx_file; no_of_frames.
        panel_sprite = mod.import_ui_sprite(
            "GFX_tss_panel_bg",
            panel_png,
            texture_path="gfx/interface/tss/panel_bg.dds",
            gfx_file="interface/tss_ui.gfx",
        )
        strip_sprite = mod.import_ui_sprite(
            "GFX_tss_meter_strip",
            strip_png,
            size=(200, 20),
            no_of_frames=5,
            gfx_file="interface/tss_ui.gfx",
        )
        assert panel_sprite == "GFX_tss_panel_bg"
        assert strip_sprite == "GFX_tss_meter_strip"

        # Immediately visible to GUI validation BEFORE save!
        mod.create_gui_window(
            "tss_meter_window",
            size=(320, 120),
            elements=[
                gui_background("bg", quad_texture_sprite=panel_sprite),
                gui_icon("meter", sprite_type=strip_sprite, frame=3),
            ],
        )
        assert not any(
            i.code == "unknown_gui_sprite" for i in mod.validate(validate_icons=True)
        )
        preview = mod.preview()
        assert "gfx/interface/tss/panel_bg.dds" in preview
        assert "interface/tss_ui.gfx" in preview

        saved = mod.save(require_changes=True)
        panel_dds = (root / "gfx/interface/tss/panel_bg.dds").resolve()
        strip_dds = (root / "gfx/interface/tss_meter_strip.dds").resolve()
        gfx_path = (root / "interface/tss_ui.gfx").resolve()
        assert {panel_dds, strip_dds, gfx_path} <= set(saved.written_files)
        assert _dds_size(panel_dds) == (320, 120)
        assert _dds_size(strip_dds) == (200, 20)
        gfx_text = gfx_path.read_text(encoding="utf-8")
        assert 'name = "GFX_tss_panel_bg"' in gfx_text
        assert 'texturefile = "gfx/interface/tss/panel_bg.dds"' in gfx_text
        assert 'name = "GFX_tss_meter_strip"' in gfx_text
        assert "noOfFrames = 5" in gfx_text

        # Re-importing identical image is a no-op; different image refuses without overwrite.
        reopened = Mod(root)
        assert (
            reopened.import_ui_sprite(
                "GFX_tss_panel_bg",
                panel_png,
                texture_path="gfx/interface/tss/panel_bg.dds",
                gfx_file="interface/tss_ui.gfx",
            )
            == "GFX_tss_panel_bg"
        )
        assert reopened.preview() == ""
        alt_png = _make_png(tmp_path / "alt.png", size=(320, 120), color=(255, 130, 123, 255))
        with pytest.raises(FileExistsError):
            reopened.import_ui_sprite(
                "GFX_tss_panel_bg",
                alt_png,
                texture_path="gfx/interface/tss/panel_bg.dds",
                gfx_file="interface/tss_ui.gfx",
                overwrite=False,
            )

    def test_ui_sprite_and_register_validation_errors(self, tmp_path: Path) -> None:
        png = _make_png(tmp_path / "a.png", size=(32, 32))
        mod = Mod(tmp_path / "mod")
        with pytest.raises(ValueError, match="no_of_frames"):
            render_sprite_type("GFX_x", "gfx/x.dds", no_of_frames=0)
        with pytest.raises(ValueError, match="no_of_frames"):
            mod.register_sprite("GFX_x", "gfx/x.dds", no_of_frames=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="under interface/"):
            mod.register_sprite("GFX_x", "gfx/x.dds", gfx_file="common/x.gfx")
        with pytest.raises(ValueError, match="under gfx/"):
            mod.import_ui_sprite("GFX_x", png, texture_path="interface/x.png")
        with pytest.raises(ValueError, match="positive"):
            mod.import_ui_sprite("GFX_x", png, size=(0, 32))
        assert mod.preview() == ""


@requires_hoi4
class TestRealHoi4GuiParsingAndValidation:
    def test_parse_all_vanilla_gui_files(self) -> None:
        gui_files = sorted((_HOI4_INSTALL / "interface").rglob("*.gui"))
        assert len(gui_files) > 100
        total_windows = 0
        for path in gui_files:
            windows = load_gui_windows_file(path)
            total_windows += len(windows)
        assert total_windows > 500

    @pytest.mark.parametrize(
        ("filename", "expected_window", "expected_elements"),
        [
            (
                "AST_cabinet_trust_scripted_gui.gui",
                "AST_cabinet_trust_ui_window",
                {"AST_cabinet_trust_bg", "AST_cabinet_trust_state_1_logo"},
            ),
            (
                "bul_internal_factions_scripted_gui.gui",
                "bul_internal_factions_decision_ui_window",
                {"zveno_icon", "zveno_name_text", "loyalty_header"},
            ),
            (
                "usa_congress_scripted_gui.gui",
                "usa_congress_decision_ui_window",
                {"senate_icon", "house_icon", "status_senate", "status_house"},
            ),
            (
                "MTG_naval_treaty_scripted_gui.gui",
                "mtg_naval_treaty_decision_ui_window",
                {"mtg_naval_treaty_members_grid", "mtg_naval_treaty_members_label"},
            ),
            (
                "GER_inner_circle_scripted_gui.gui",
                "ger_inner_circle_ui_window",
                {"background", "inner_circle_title_name", "fuhrer_portrait", "advisor_todt_portrait"},
            ),
        ],
    )
    def test_real_vanilla_scripted_gui_files_parse_and_round_trip(
        self,
        filename: str,
        expected_window: str,
        expected_elements: set[str],
    ) -> None:
        path = _HOI4_INSTALL / "interface" / filename
        original = path.read_text(encoding="utf-8-sig")
        windows = load_gui_windows_text(original, path)
        by_name = {window.name: window for window in windows}
        assert expected_window in by_name
        assert expected_elements <= by_name[expected_window].element_names()
        # Untouched serialization is 100% byte-identical.
        assert serialize_gui_file(windows, original) == original
        # Fresh serialization produces valid parseable Clausewitz GUI.
        assert parse(serialize_gui_window(by_name[expected_window])).problems == []

    def test_real_vanilla_scripted_guis_validate_cleanly_against_vanilla_gui(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "mod"
        sgui_dst = root / "common" / "scripted_guis"
        sgui_dst.mkdir(parents=True)
        # Copy real vanilla scripted_guis (including dynamic_lists, effects, triggers, properties).
        for name in (
            "AST_cabinet_trust_scripted_gui.txt",
            "BUL_internal_factions_scripted_gui.txt",
            "MTG_naval_treaty_scripted_gui.txt",
            "ROM_diplomacy_scripted_gui.txt",
            "SOV_paranoia_system_scripted_gui.txt",
            "USA_congress_scripted_gui.txt",
        ):
            src = _HOI4_INSTALL / "common" / "scripted_guis" / name
            if src.is_file():
                (sgui_dst / name).write_bytes(src.read_bytes())

        mod = Mod(root, hoi4_install=_HOI4_INSTALL)
        issues = mod.validate(stage="build", validate_icons=True)
        gui_issues = [
            issue
            for issue in issues
            if issue.code
            in {
                "unknown_scripted_gui_window",
                "unknown_scripted_gui_element",
                "unknown_gui_sprite",
            }
        ]
        assert gui_issues == [], [f"{i.code}: {i.message}" for i in gui_issues]


class TestGuiRawMetadataPreservation:
    _RICH_GUI = (
        "guiTypes = {\n"
        "\tcontainerWindowType = {\n"
        '\t\tname = "rich_window"\n'
        "\t\tposition = { x = 10 y = 20 }\n"
        "\t\tsize = { width = 300 height = 200 }\n"
        "\t\t# keep custom animation and margin metadata\n"
        "\t\tmargin = { top = 8 bottom = 12 left = 6 right = 6 }\n"
        "\t\tshow_position = { x = 10 y = 20 }\n"
        "\t\thide_position = { x = -400 y = 20 }\n"
        "\t\ticonType = {\n"
        '\t\t\tname = "emblem"\n'
        '\t\t\tspriteType = "GFX_emblem"\n'
        "\t\t\tposition = { x = 5 y = 5 }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )

    def test_moving_window_to_new_file_preserves_unmodeled_metadata_and_comments(
        self, tmp_path: Path
    ) -> None:
        src = tmp_path / "interface" / "a.gui"
        src.parent.mkdir(parents=True)
        src.write_text(self._RICH_GUI, encoding="utf-8")

        mod = Mod(tmp_path)
        mod.update_gui_window("rich_window", path="interface/b.gui", position=(40, 50))
        mod.save(require_changes=True)

        assert not src.exists()
        dst_text = (tmp_path / "interface" / "b.gui").read_text(encoding="utf-8")
        assert parse(dst_text).problems == []
        assert "containerWindowType = {" in dst_text
        assert "position = { x = 40 y = 50 }" in dst_text
        assert "margin = { top = 8 bottom = 12 left = 6 right = 6 }" in dst_text
        assert "show_position = { x = 10 y = 20 }" in dst_text
        assert "hide_position = { x = -400 y = 20 }" in dst_text
        assert "# keep custom animation and margin metadata" in dst_text
        assert 'spriteType = "GFX_emblem"' in dst_text

        reloaded = Mod(tmp_path).get_gui_window("rich_window")
        assert reloaded.position == (40, 50)
        assert reloaded.size == (300, 200)
        assert reloaded.element_names() == {"emblem"}

    def test_changing_window_kind_in_place_and_on_move_preserves_unmodeled_metadata(
        self, tmp_path: Path
    ) -> None:
        src = tmp_path / "interface" / "a.gui"
        src.parent.mkdir(parents=True)
        src.write_text(self._RICH_GUI, encoding="utf-8")

        # In-place kind change (only kind touched).
        mod = Mod(tmp_path)
        mod.update_gui_window("rich_window", kind="windowType")
        mod.save(require_changes=True)

        in_place_text = src.read_text(encoding="utf-8")
        assert parse(in_place_text).problems == []
        assert "\twindowType = {" in in_place_text
        assert "containerWindowType = {" not in in_place_text
        assert "margin = { top = 8 bottom = 12 left = 6 right = 6 }" in in_place_text
        assert "show_position = { x = 10 y = 20 }" in in_place_text
        assert "hide_position = { x = -400 y = 20 }" in in_place_text
        assert "# keep custom animation and margin metadata" in in_place_text

        # Move + kind change + field edit together into an existing file.
        existing_dst = tmp_path / "interface" / "b.gui"
        existing_dst.write_text(
            'guiTypes = {\n\tcontainerWindowType = {\n\t\tname = "other_win"\n\t}\n}\n',
            encoding="utf-8",
        )
        mod2 = Mod(tmp_path)
        mod2.update_gui_window(
            "rich_window",
            path="interface/b.gui",
            kind="containerWindowType",
            moveable=True,
        )
        mod2.save(require_changes=True)

        moved_text = existing_dst.read_text(encoding="utf-8")
        assert parse(moved_text).problems == []
        assert 'name = "other_win"' in moved_text
        assert 'name = "rich_window"' in moved_text
        assert "moveable = yes" in moved_text
        assert "margin = { top = 8 bottom = 12 left = 6 right = 6 }" in moved_text
        assert "show_position = { x = 10 y = 20 }" in moved_text
        assert "hide_position = { x = -400 y = 20 }" in moved_text
        assert "# keep custom animation and margin metadata" in moved_text
        reloaded = Mod(tmp_path).get_gui_window("rich_window")
        assert reloaded.kind == "containerWindowType"
        assert reloaded.moveable is True
