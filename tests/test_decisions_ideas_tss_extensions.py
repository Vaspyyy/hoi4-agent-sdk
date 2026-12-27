"""Tests for DecisionCategory metadata and Idea lifecycle/modifier extensions."""

from __future__ import annotations

import typing
from pathlib import Path

import pytest

from hoi4 import Idea, Mod
from hoi4.decisions import (
    load_decision_categories_file,
    serialize_decision_categories_file,
    serialize_decisions_file,
)
from hoi4.fields import (
    DecisionCategoryFields,
    EnsureDecisionCategoryFields,
    EnsureIdeaFields,
    IdeaFields,
)
from hoi4.ideas import read_ideas_text, serialize_idea, serialize_ideas_file
from hoi4.syntax import parse
from hoi4.validation import validate_idea


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _fake_game_with_docs(tmp_path: Path) -> Path:
    """Create a minimal fake HOI4 install with effect/trigger/modifier docs."""
    game = tmp_path / "game"
    _write(
        game,
        "documentation/effects_documentation.md",
        "## add_political_power\n\n* Supported Scopes: COUNTRY\n\n"
        "## set_country_flag\n\n* Supported Scopes: COUNTRY\n\n"
        "## clr_country_flag\n\n* Supported Scopes: COUNTRY\n\n"
        "## add_core_of\n\n* Supported Scopes: STATE\n\n"
        "## country_event\n\n* Supported Scopes: COUNTRY\n\n"
        "## add_ideas\n\n* Supported Scopes: COUNTRY\n\n"
        "## remove_ideas\n\n* Supported Scopes: COUNTRY\n\n",
    )
    _write(
        game,
        "documentation/triggers_documentation.md",
        "## always\n\n* Supported Scopes: COUNTRY, STATE\n\n"
        "## has_war\n\n* Supported Scopes: COUNTRY\n\n"
        "## has_country_flag\n\n* Supported Scopes: COUNTRY\n\n"
        "## has_idea\n\n* Supported Scopes: COUNTRY\n\n"
        "## is_core_of\n\n* Supported Scopes: STATE\n\n",
    )
    _write(
        game,
        "documentation/modifiers_documentation.md",
        "## stability_factor\n\n* Categories: country\n\n"
        "## war_support_factor\n\n* Categories: country\n\n"
        "## political_power_gain\n\n* Categories: country\n\n"
        "## consumer_goods_factor\n\n* Categories: country\n\n",
    )
    _write(
        game,
        "common/scripted_effects/vanilla_usage.txt",
        "vanilla_usage_eff = {\n"
        "\tadd_political_power = 1\n"
        "\tset_country_flag = v_f\n"
        "\tclr_country_flag = v_f\n"
        "\t1 = { add_core_of = GER }\n"
        "}\n",
    )
    _write(
        game,
        "common/scripted_triggers/vanilla_usage.txt",
        "vanilla_usage_trig = {\n"
        "\talways = yes\n"
        "\thas_war = no\n"
        "\thas_country_flag = v_f\n"
        "\t1 = { is_core_of = GER }\n"
        "}\n",
    )
    _write(
        game,
        "common/ideas/vanilla_usage.txt",
        "ideas = {\n\tcountry = {\n\t\tvanilla_idea = {\n\t\t\tmodifier = {\n"
        "\t\t\t\tstability_factor = 0.05\n"
        "\t\t\t\twar_support_factor = 0.05\n"
        "\t\t\t\tpolitical_power_gain = 0.05\n"
        "\t\t\t\tconsumer_goods_factor = 0.05\n"
        "\t\t\t}\n\t\t}\n\t}\n}\n",
    )
    _write(
        game,
        "common/country_tags/00_countries.txt",
        'GER = "countries/Germany.txt"\n',
    )
    _write(game, "common/countries/Germany.txt", "color = { 10 10 10 }\n")
    _write(
        game,
        "common/scripted_guis/vanilla_guis.txt",
        "scripted_gui = {\n\tusa_congress_decision_ui = {\n"
        "\t\tcontext_type = decision_category\n\t\twindow_name = usa_congress_ui\n\t}\n}\n",
    )
    _write(
        game,
        "interface/decisions.gfx",
        "spriteTypes = {\n"
        '\tspriteType = { name = "GFX_decision_category_generic_political_actions" texturefile = "gfx/a.dds" }\n'
        '\tspriteType = { name = "GFX_decision_cat_picture_generic_border_conflicts" texturefile = "gfx/b.dds" }\n'
        '\tspriteType = { name = "GFX_decision_cat_generic_roman_empire" texturefile = "gfx/c.dds" }\n'
        '\tspriteType = { name = "GFX_decision_category_generic_democracy" texturefile = "gfx/d.dds" }\n'
        "}\n",
    )
    return game


# ── DecisionCategory metadata extensions ────────────────────────────────


class TestDecisionCategoryMetadata:
    def test_field_typed_dicts_expose_all_new_category_fields(self) -> None:
        expected = {"picture", "priority", "scripted_gui", "visibility_type", "on_map_area"}
        for td in (DecisionCategoryFields, EnsureDecisionCategoryFields):
            hints = typing.get_type_hints(td)
            assert expected <= set(hints)
            assert hints["picture"] is str
            assert hints["priority"] == int | None
            assert hints["scripted_gui"] is str
            assert hints["visibility_type"] is str
            assert hints["on_map_area"] is str

    def test_create_save_reload_category_metadata_never_inline(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path)
        cat = mod.create_decision_category(
            "tss_isr_operations",
            icon="tss_isr_operations",
            picture="GFX_decision_cat_picture_tss_isr_situation_room",
            priority=95,
            scripted_gui="tss_isr_situation_room_ui",
            visibility_type="map_and_decisions_view",
            allowed="original_tag = ISR",
            visible="always = yes",
            on_map_area="targets = { 454 }\nname = tss_isr_map_area\nzoom = 350",
            path="common/decisions/ISR_decisions.txt",
        )
        mod.create_decision("tss_isr_operations", "tss_isr_dec_1", cost=10)
        mod.save(require_changes=True)

        dec_path = tmp_path / "common/decisions/ISR_decisions.txt"
        cat_path = tmp_path / "common/decisions/categories/ISR_decision_categories.txt"
        assert cat.definition_path == cat_path
        dec_text = dec_path.read_text(encoding="utf-8")
        cat_text = cat_path.read_text(encoding="utf-8")

        # Never inline in common/decisions/*.txt.
        for key in (
            "icon =",
            "picture =",
            "priority =",
            "scripted_gui =",
            "visibility_type =",
            "on_map_area =",
            "allowed =",
            "visible =",
        ):
            assert key not in dec_text
        assert "tss_isr_dec_1 = {" in dec_text

        # All metadata lives in common/decisions/categories/*.txt.
        assert "icon = tss_isr_operations" in cat_text
        assert "picture = GFX_decision_cat_picture_tss_isr_situation_room" in cat_text
        assert "priority = 95" in cat_text
        assert "scripted_gui = tss_isr_situation_room_ui" in cat_text
        assert "visibility_type = map_and_decisions_view" in cat_text
        assert "on_map_area = {" in cat_text
        assert "targets = { 454 }" in cat_text
        assert "zoom = 350" in cat_text
        assert "tss_isr_dec_1" not in cat_text
        assert not parse(cat_text).problems
        assert not parse(dec_text).problems

        # Also check direct serializer never emits metadata into decisions file.
        assert "scripted_gui" not in serialize_decisions_file([cat])
        assert "picture =" not in serialize_decisions_file([cat])

        reloaded = Mod(tmp_path)
        assert not reloaded.load_diagnostics
        got = reloaded.get_decision_category("tss_isr_operations")
        assert got.icon == "tss_isr_operations"
        assert got.picture == "GFX_decision_cat_picture_tss_isr_situation_room"
        assert got.priority == 95
        assert got.scripted_gui == "tss_isr_situation_room_ui"
        assert got.visibility_type == "map_and_decisions_view"
        assert got.allowed == "original_tag = ISR"
        assert got.visible == "always = yes"
        assert "targets = { 454 }" in got.on_map_area
        assert "zoom = 350" in got.on_map_area
        assert reloaded.preview() == ""

    def test_priority_zero_and_type_checks(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path)
        cat = mod.create_decision_category("zero_cat", priority=0)
        assert cat.priority == 0
        rendered = serialize_decision_categories_file([cat])
        assert "priority = 0" in rendered

        with pytest.raises(TypeError, match="priority must be an int or None"):
            mod.create_decision_category("bad_bool", priority=True)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="priority must be an int or None"):
            mod.create_decision_category("bad_str", priority="10")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="priority must be an int or None"):
            mod.update_decision_category("zero_cat", priority=False)  # type: ignore[arg-type]
        assert mod.get_decision_category("zero_cat").priority == 0

        for field_name in ("picture", "scripted_gui", "visibility_type", "on_map_area"):
            with pytest.raises(TypeError, match=f"{field_name} cannot be None"):
                mod.create_decision_category("bad_none", **{field_name: None})  # type: ignore[arg-type]

    def test_update_and_ensure_decision_category_round_trip(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path)
        created = mod.ensure_decision_category(
            "ops_cat",
            picture="GFX_decision_cat_picture_a",
            priority=50,
            scripted_gui="ops_ui",
            visibility_type="always",
            on_map_area="name = area_a\nzoom = 200",
        )
        assert created.priority == 50
        assert created.scripted_gui == "ops_ui"
        mod.save(require_changes=True)

        mod2 = Mod(tmp_path)
        updated = mod2.ensure_decision_category(
            "ops_cat",
            picture="GFX_decision_cat_picture_b",
            priority=75,
            scripted_gui="ops_ui_v2",
            visibility_type="map_and_decisions_view",
            on_map_area="name = area_b\nzoom = 400",
        )
        assert updated.picture == "GFX_decision_cat_picture_b"
        assert updated.priority == 75
        mod2.save(require_changes=True)

        reloaded = Mod(tmp_path).get_decision_category("ops_cat")
        assert reloaded.picture == "GFX_decision_cat_picture_b"
        assert reloaded.priority == 75
        assert reloaded.scripted_gui == "ops_ui_v2"
        assert reloaded.visibility_type == "map_and_decisions_view"
        assert reloaded.on_map_area == "name = area_b\nzoom = 400"

    def test_lossless_span_patching_preserves_comments_and_unmodeled_blocks(
        self, tmp_path: Path
    ) -> None:
        source = (
            "# Header comment\n"
            "complex_cat = {\n"
            "\ticon = generic_political_actions # keep icon note\n"
            "\tpicture = GFX_decision_cat_picture_old # keep pic note\n"
            "\tpriority = 10 # keep prio note\n"
            "\tscripted_gui = old_ui\n"
            "\tvisibility_type = always\n"
            "\tcustom_icon = { tag = GER value = GFX_custom }\n"
            "\ton_map_area = {\n"
            "\t\t# keep area comment\n"
            "\t\ttargets = { 10 20 }\n"
            "\t\tzoom = 250\n"
            "\t}\n"
            "}\n\n"
            "block_priority_cat = {\n"
            "\ticon = generic_research\n"
            "\tpriority = {\n"
            "\t\tbase = 5\n"
            "\t\tmodifier = { factor = 2 has_war = yes }\n"
            "\t}\n"
            "\tpicture = {\n"
            "\t\tGFX_conditional_a = { always = yes }\n"
            "\t}\n"
            "\ton_map_area = { targets = { 1 } zoom = 100 }\n"
            "\ton_map_area = { targets = { 2 } zoom = 200 }\n"
            "}\n"
        )
        path = _write(tmp_path, "common/decisions/categories/custom_categories.txt", source)
        mod = Mod(tmp_path)

        # Patch only priority on complex_cat: everything else stays byte-identical.
        mod.update_decision_category("complex_cat", priority=42)
        mod.save(require_changes=True)
        assert path.read_text(encoding="utf-8") == source.replace("priority = 10", "priority = 42")

        # Patch icon on block_priority_cat: unmodeled priority/picture blocks and
        # repeated on_map_area blocks stay byte-identical.
        mod2 = Mod(tmp_path)
        assert mod2.get_decision_category("block_priority_cat").priority is None
        assert mod2.get_decision_category("block_priority_cat").picture == ""
        mod2.update_decision_category("block_priority_cat", icon="generic_industry")
        mod2.save(require_changes=True)
        expected = source.replace("priority = 10", "priority = 42").replace(
            "icon = generic_research", "icon = generic_industry"
        )
        assert path.read_text(encoding="utf-8") == expected

        # Clear fields on complex_cat cleanly.
        mod3 = Mod(tmp_path)
        mod3.update_decision_category(
            "complex_cat",
            picture="",
            priority=None,
            scripted_gui="",
            visibility_type="",
            on_map_area="",
        )
        mod3.save(require_changes=True)
        cleared = path.read_text(encoding="utf-8")
        assert "picture = GFX_decision_cat_picture_old" not in cleared
        assert "priority = 42" not in cleared
        assert "scripted_gui = old_ui" not in cleared
        assert "visibility_type = always" not in cleared
        assert "targets = { 10 20 }" not in cleared
        assert "custom_icon = { tag = GER value = GFX_custom }" in cleared
        assert "icon = generic_political_actions # keep icon note" in cleared

    def test_legacy_inline_new_metadata_is_flagged_and_migrated_on_category_edit(
        self, tmp_path: Path
    ) -> None:
        legacy = (
            "legacy_cat = {\n"
            "\tpicture = GFX_decision_cat_picture_old\n"
            "\tpriority = 25\n"
            "\tscripted_gui = legacy_ui\n"
            "\tvisibility_type = always\n"
            "\ton_map_area = { zoom = 200 }\n"
            "\tlegacy_dec = {\n"
            "\t\tcost = 10\n"
            "\t}\n"
            "}\n"
        )
        dec_path = _write(tmp_path, "common/decisions/legacy_decisions.txt", legacy)
        mod = Mod(tmp_path)

        # Static validation flags inline metadata layout error.
        issues = mod.validate(stage="build")
        assert any(
            i.code == "invalid_decision_category_layout" and i.severity == "error"
            for i in issues
        )

        # Updating the category migrates ALL presentation fields to categories/.
        mod.update_decision_category("legacy_cat", priority=30)
        mod.save(require_changes=True)

        dec_after = dec_path.read_text(encoding="utf-8")
        cat_path = tmp_path / "common/decisions/categories/legacy_decision_categories.txt"
        cat_after = cat_path.read_text(encoding="utf-8")
        for key in ("picture =", "priority =", "scripted_gui =", "visibility_type =", "on_map_area ="):
            assert key not in dec_after
        assert "legacy_dec = {" in dec_after
        assert "picture = GFX_decision_cat_picture_old" in cat_after
        assert "priority = 30" in cat_after
        assert "scripted_gui = legacy_ui" in cat_after
        assert "visibility_type = always" in cat_after
        assert "on_map_area = {" in cat_after

    def test_inherited_category_presentation_propagates_all_fields(self, tmp_path: Path) -> None:
        game = _fake_game_with_docs(tmp_path)
        _write(
            game,
            "common/decisions/categories/00_game_cats.txt",
            "game_cat = {\n"
            "\ticon = generic_political_actions\n"
            "\tpicture = GFX_decision_cat_picture_generic_border_conflicts\n"
            "\tpriority = 80\n"
            "\tscripted_gui = usa_congress_decision_ui\n"
            "\tvisibility_type = always\n"
            "\ton_map_area = { zoom = 300 }\n"
            "}\n",
        )
        mod_root = tmp_path / "mod"
        _write(mod_root, "common/decisions/mod_ext.txt", "game_cat = {\n\tmod_dec = { cost = 5 }\n}\n")
        mod = Mod(mod_root, hoi4_install=game)

        cat = mod.get_decision_category("game_cat")
        assert cat.picture == "GFX_decision_cat_picture_generic_border_conflicts"
        assert cat.priority == 80
        assert cat.scripted_gui == "usa_congress_decision_ui"
        assert cat.visibility_type == "always"
        assert cat.on_map_area == "zoom = 300"

    def test_picture_and_scripted_gui_validation(self, tmp_path: Path) -> None:
        game = _fake_game_with_docs(tmp_path)
        mod_root = tmp_path / "mod"
        mod = Mod(mod_root, hoi4_install=game)

        # Invalid picture + invalid scripted_gui.
        mod.create_decision_category(
            "bad_cat",
            icon="generic_political_actions",
            picture="GFX_decision_cat_picture_does_not_exist",
            scripted_gui="nonexistent_ui",
        )
        # Without validate_icons=True: scripted_gui is still checked, picture is not.
        issues_no_icons = mod.validate(stage="build", validate_icons=False)
        codes_no_icons = {i.code for i in issues_no_icons}
        assert "unknown_decision_category_scripted_gui" in codes_no_icons
        assert "unknown_decision_category_picture" not in codes_no_icons

        # With validate_icons=True: both are caught.
        issues_icons = mod.validate(stage="build", validate_icons=True)
        codes_icons = {i.code for i in issues_icons}
        assert "unknown_decision_category_scripted_gui" in codes_icons
        assert "unknown_decision_category_picture" in codes_icons

        # Define the scripted_gui (pending before save) and fix picture to known sprites.
        mod.create_definition(
            "scripted_gui",
            "mod_custom_ui",
            "context_type = decision_category\nwindow_name = mod_custom_win",
        )
        for valid_pic in (
            "GFX_decision_cat_picture_generic_border_conflicts",
            "decision_cat_picture_generic_border_conflicts",
            "generic_border_conflicts",
            "generic_roman_empire",
            "generic_democracy",
        ):
            mod.update_decision_category(
                "bad_cat", picture=valid_pic, scripted_gui="mod_custom_ui"
            )
            codes = {i.code for i in mod.validate(stage="build", validate_icons=True)}
            assert "unknown_decision_category_picture" not in codes, valid_pic
            assert "unknown_decision_category_scripted_gui" not in codes

        # Vanilla scripted_gui is also accepted.
        mod.update_decision_category("bad_cat", scripted_gui="usa_congress_decision_ui")
        codes = {i.code for i in mod.validate(stage="build", validate_icons=True)}
        assert "unknown_decision_category_scripted_gui" not in codes

    def test_picture_validation_recognizes_staged_import_before_save(self, tmp_path: Path) -> None:
        from hoi4.assets import DDSExportUnsupportedError

        pil_image = pytest.importorskip("PIL.Image")
        src_png = tmp_path / "banner.png"
        pil_image.new("RGBA", (114, 101), (16, 22, 27, 255)).save(src_png)

        mod = Mod(tmp_path / "mod")
        try:
            sprite = mod.import_decision_category_picture("situation_room", src_png)
        except DDSExportUnsupportedError:  # pragma: no cover - Pillow < 12.x without DXT5 encoder
            sprite = mod.import_ui_sprite(
                "GFX_decision_cat_picture_situation_room",
                src_png,
                texture_path="gfx/interface/decisions/category_pictures/situation_room.tga",
                gfx_file="interface/mod_decisions.gfx",
            )
        mod.create_decision_category("ops_cat", picture=sprite)
        codes = {i.code for i in mod.validate(stage="build", validate_icons=True)}
        assert "unknown_decision_category_picture" not in codes

        mod.update_decision_category("ops_cat", picture="GFX_decision_cat_picture_missing")
        codes = {i.code for i in mod.validate(stage="build", validate_icons=True)}
        assert "unknown_decision_category_picture" in codes

    def test_scripted_gui_validation_works_without_hoi4_install(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path)
        mod.create_decision_category("standalone_cat", scripted_gui="missing_ui")
        codes = {i.code for i in mod.validate(stage="build")}
        assert "unknown_decision_category_scripted_gui" in codes

        mod.create_definition(
            "scripted_gui",
            "missing_ui",
            "context_type = decision_category\nwindow_name = win",
        )
        codes = {i.code for i in mod.validate(stage="build")}
        assert "unknown_decision_category_scripted_gui" not in codes

    def test_pending_non_string_picture_and_scripted_gui_do_not_crash_validate(
        self, tmp_path: Path
    ) -> None:
        _write(
            tmp_path,
            "interface/icons.gfx",
            'spriteTypes = { spriteType = { name = "GFX_decision_valid" texturefile = "gfx/a.dds" } }\n',
        )
        mod = Mod(tmp_path)
        mod.create_decision_category(
            "weird_cat",
            picture=123,  # type: ignore[arg-type]
            scripted_gui=456,  # type: ignore[arg-type]
        )
        codes = {i.code for i in mod.validate(stage="build", validate_icons=True)}
        assert "unknown_decision_category_picture" in codes
        assert "unknown_decision_category_scripted_gui" in codes


# ── Idea lifecycle & modifier extensions ────────────────────────────────


class TestIdeaExtensions:
    def test_field_typed_dicts_expose_all_new_idea_fields(self) -> None:
        expected = {
            "available",
            "cancel",
            "on_add",
            "on_remove",
            "hidden_modifier",
            "targeted_modifier",
            "equipment_bonus",
        }
        for td in (IdeaFields, EnsureIdeaFields):
            hints = typing.get_type_hints(td)
            assert expected <= set(hints)
            assert hints["available"] is str
            assert hints["cancel"] is str
            assert hints["on_add"] is str
            assert hints["on_remove"] is str
            assert hints["equipment_bonus"] is str
            assert hints["targeted_modifier"] == list[str]
            assert hints["hidden_modifier"] == dict[str, str | int | float | bool]

    def test_create_save_reload_all_new_idea_fields(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path)
        mod.create_idea(
            "ISR_emergency_cabinet",
            icon="generic_political_support",
            removal_cost=-1,
            modifier={"stability_factor": 0.05},
            available="has_war = no",
            cancel="has_country_flag = isr_cabinet_collapsed",
            on_add="set_country_flag = isr_cabinet_active\nadd_political_power = 25",
            on_remove="clr_country_flag = isr_cabinet_active",
            hidden_modifier={"war_support_factor": -0.05, "political_power_gain": 0.1},
            targeted_modifier=[
                "tag = EGY\nattack_bonus_against = 0.05",
                "tag = SYR\ndefense_bonus_against = 0.1",
            ],
            equipment_bonus="infantry_equipment = {\n\tbuild_cost_ic = -0.1\n\tinstant = yes\n}",
        )
        mod.save(require_changes=True)

        path = tmp_path / "common/ideas/ISR_ideas.txt"
        text = path.read_text(encoding="utf-8")
        assert not parse(text).problems
        assert "available = {" in text
        assert "cancel = {" in text
        assert "on_add = {" in text
        assert "on_remove = {" in text
        assert "hidden_modifier = {" in text
        assert text.count("targeted_modifier = {") == 2
        assert "equipment_bonus = {" in text

        # Verify hidden_modifier is nested inside modifier = { ... }, not top-level!
        doc = parse(text)
        idea_block = (
            doc.root.block("ideas").block("country").block("ISR_emergency_cabinet")  # type: ignore[union-attr]
        )
        assert idea_block is not None
        assert idea_block.block("hidden_modifier") is None
        mod_block = idea_block.block("modifier")
        assert mod_block is not None
        assert mod_block.block("hidden_modifier") is not None

        reloaded = Mod(tmp_path)
        assert not reloaded.load_diagnostics
        idea = reloaded.get_idea("ISR_emergency_cabinet")
        assert idea.modifier == {"stability_factor": 0.05}
        assert idea.hidden_modifier == {
            "war_support_factor": -0.05,
            "political_power_gain": 0.1,
        }
        assert idea.available == "has_war = no"
        assert idea.cancel == "has_country_flag = isr_cabinet_collapsed"
        assert idea.on_add == "set_country_flag = isr_cabinet_active\nadd_political_power = 25"
        assert idea.on_remove == "clr_country_flag = isr_cabinet_active"
        assert idea.targeted_modifier == [
            "tag = EGY\nattack_bonus_against = 0.05",
            "tag = SYR\ndefense_bonus_against = 0.1",
        ]
        assert "infantry_equipment = {" in idea.equipment_bonus
        assert "build_cost_ic = -0.1" in idea.equipment_bonus
        assert reloaded.preview() == ""

    def test_hidden_modifier_only_idea_serializes_inside_modifier_and_round_trips(
        self, tmp_path: Path
    ) -> None:
        mod = Mod(tmp_path)
        mod.create_idea("ISR_shadow_ledger", hidden_modifier={"stability_factor": -0.02})
        mod.save(require_changes=True)

        text = (tmp_path / "common/ideas/ISR_ideas.txt").read_text(encoding="utf-8")
        assert "modifier = {" in text
        assert "hidden_modifier = {" in text
        assert "stability_factor = -0.02" in text

        reloaded = Mod(tmp_path).get_idea("ISR_shadow_ledger")
        assert reloaded.modifier == {}
        assert reloaded.hidden_modifier == {"stability_factor": -0.02}

    def test_lossless_span_patching_does_not_clobber_untouched_idea_fields(
        self, tmp_path: Path
    ) -> None:
        source = (
            "ideas = {\n"
            "\tcountry = {\n"
            "\t\tISR_complex = {\n"
            "\t\t\t# keep top comment\n"
            "\t\t\tpicture = generic_political_support\n"
            "\t\t\tallowed_civil_war = { always = yes }\n"
            "\t\t\tavailable = {\n"
            "\t\t\t\t# keep avail note\n"
            "\t\t\t\thas_war = no\n"
            "\t\t\t}\n"
            "\t\t\tcancel = { has_country_flag = stop_me }\n"
            "\t\t\tmodifier = {\n"
            "\t\t\t\tstability_factor = 0.1 # keep vis mod\n"
            "\t\t\t\thidden_modifier = {\n"
            "\t\t\t\t\twar_support_factor = 0.05 # keep hidden mod\n"
            "\t\t\t\t}\n"
            "\t\t\t}\n"
            "\t\t\tequipment_bonus = {\n"
            "\t\t\t\tinfantry_equipment = { build_cost_ic = -0.1 }\n"
            "\t\t\t}\n"
            "\t\t\ttargeted_modifier = {\n"
            "\t\t\t\t# vs GER\n"
            "\t\t\t\ttag = GER\n"
            "\t\t\t\tattack_bonus_against = 0.1\n"
            "\t\t\t}\n"
            "\t\t\ttargeted_modifier = {\n"
            "\t\t\t\t# vs SOV\n"
            "\t\t\t\ttag = SOV\n"
            "\t\t\t\tdefense_bonus_against = 0.1\n"
            "\t\t\t}\n"
            "\t\t\ton_add = {\n"
            "\t\t\t\tadd_political_power = 10 # keep add\n"
            "\t\t\t}\n"
            "\t\t\ton_remove = {\n"
            "\t\t\t\tadd_political_power = -10 # keep remove\n"
            "\t\t\t}\n"
            "\t\t\trule = { can_send_volunteers = yes }\n"
            "\t\t}\n"
            "\t\tISR_sibling = { picture = generic_army }\n"
            "\t}\n"
            "}\n"
        )
        path = _write(tmp_path, "common/ideas/ISR_ideas.txt", source)

        # Edit only cancel: every other byte stays identical.
        mod = Mod(tmp_path)
        mod.update_idea("ISR_complex", cancel="has_country_flag = stopped_v2")
        mod.save(require_changes=True)
        expected = source.replace("has_country_flag = stop_me", "has_country_flag = stopped_v2")
        assert path.read_text(encoding="utf-8") == expected

        # Edit only hidden_modifier: outer modifier & comments survive.
        mod2 = Mod(tmp_path)
        mod2.update_idea("ISR_complex", hidden_modifier={"war_support_factor": 0.15})
        mod2.save(require_changes=True)
        expected = expected.replace("war_support_factor = 0.05", "war_support_factor = 0.15")
        assert path.read_text(encoding="utf-8") == expected

        # Edit only the 2nd targeted_modifier and append a 3rd: 1st block stays byte-identical!
        mod3 = Mod(tmp_path)
        tm = list(mod3.get_idea("ISR_complex").targeted_modifier)
        assert len(tm) == 2
        tm[1] = "tag = SOV\ndefense_bonus_against = 0.2"
        tm.append("tag = ITA\nattack_bonus_against = 0.05")
        mod3.update_idea("ISR_complex", targeted_modifier=tm)
        mod3.save(require_changes=True)
        saved = path.read_text(encoding="utf-8")
        assert "# vs GER\n\t\t\t\ttag = GER\n\t\t\t\tattack_bonus_against = 0.1" in saved
        assert "# vs SOV" in saved
        assert "defense_bonus_against = 0.2" in saved
        assert "tag = ITA" in saved
        assert "allowed_civil_war = { always = yes }" in saved
        assert "rule = { can_send_volunteers = yes }" in saved
        assert "ISR_sibling = { picture = generic_army }" in saved

    def test_clearing_visible_modifier_preserves_hidden_modifier_and_vice_versa(
        self, tmp_path: Path
    ) -> None:
        source = (
            "ideas = {\n"
            "\tcountry = {\n"
            "\t\tboth_mods = {\n"
            "\t\t\tmodifier = {\n"
            "\t\t\t\tstability_factor = 0.1\n"
            "\t\t\t\thidden_modifier = {\n"
            "\t\t\t\t\twar_support_factor = 0.05\n"
            "\t\t\t\t}\n"
            "\t\t\t}\n"
            "\t\t}\n"
            "\t\thidden_only = {\n"
            "\t\t\tmodifier = {\n"
            "\t\t\t\thidden_modifier = {\n"
            "\t\t\t\t\tconsumer_goods_factor = -0.05\n"
            "\t\t\t\t}\n"
            "\t\t\t}\n"
            "\t\t}\n"
            "\t}\n"
            "}\n"
        )
        path = _write(tmp_path, "common/ideas/mods.txt", source)
        mod = Mod(tmp_path)

        # Clearing visible modifier must NOT drop hidden_modifier!
        mod.update_idea("both_mods", modifier={})
        # Clearing hidden_modifier when it is the only content removes empty modifier block.
        mod.update_idea("hidden_only", hidden_modifier={})
        mod.save(require_changes=True)

        reloaded = Mod(tmp_path)
        assert reloaded.get_idea("both_mods").modifier == {}
        assert reloaded.get_idea("both_mods").hidden_modifier == {"war_support_factor": 0.05}
        assert reloaded.get_idea("hidden_only").modifier == {}
        assert reloaded.get_idea("hidden_only").hidden_modifier == {}
        saved = path.read_text(encoding="utf-8")
        assert "hidden_only = {\n\t\t}" in saved or "consumer_goods_factor" not in saved

        # Clearing hidden_modifier on both_mods after modifier is empty removes modifier block.
        reloaded.update_idea("both_mods", hidden_modifier={})
        reloaded.save(require_changes=True)
        assert "modifier = {" not in path.read_text(encoding="utf-8")

    def test_targeted_modifier_delete_prepend_and_clear(self, tmp_path: Path) -> None:
        source = (
            "ideas = {\n"
            "\tcountry = {\n"
            "\t\tmulti_tm = {\n"
            "\t\t\tpicture = generic_army\n"
            "\t\t\ttargeted_modifier = { tag = AAA attack_bonus_against = 0.1 }\n"
            "\t\t\ttargeted_modifier = { tag = BBB defense_bonus_against = 0.2 }\n"
            "\t\t}\n"
            "\t}\n"
            "}\n"
        )
        path = _write(tmp_path, "common/ideas/tm.txt", source)
        mod = Mod(tmp_path)
        # Prepend a block and drop AAA while keeping BBB byte-identical.
        mod.update_idea(
            "multi_tm",
            targeted_modifier=[
                "tag = ZZZ\nattack_bonus_against = 0.05",
                "tag = BBB\ndefense_bonus_against = 0.2",
            ],
        )
        mod.save(require_changes=True)
        saved = path.read_text(encoding="utf-8")
        assert "tag = AAA" not in saved
        assert "targeted_modifier = { tag = BBB defense_bonus_against = 0.2 }" in saved
        assert saved.index("tag = ZZZ") < saved.index("tag = BBB")

        # Clear all targeted_modifier blocks.
        mod2 = Mod(tmp_path)
        mod2.update_idea("multi_tm", targeted_modifier=[])
        mod2.save(require_changes=True)
        assert "targeted_modifier" not in path.read_text(encoding="utf-8")
        assert "picture = generic_army" in path.read_text(encoding="utf-8")

    def test_multiple_equipment_bonus_blocks_survive_unrelated_direct_edit(self) -> None:
        source = (
            "ideas = {\n"
            "\tcountry = {\n"
            "\t\tdual_eq = {\n"
            "\t\t\tremoval_cost = -1\n"
            "\t\t\tequipment_bonus = { infantry_equipment = { build_cost_ic = -0.1 } }\n"
            "\t\t\tequipment_bonus = { artillery_equipment = { build_cost_ic = -0.1 } }\n"
            "\t\t}\n"
            "\t}\n"
            "}\n"
        )
        ideas, container = read_ideas_text(source)
        ideas[0].removal_cost = 100
        ideas[0].touched = True  # empty touched_fields fallback path
        rendered = serialize_ideas_file(ideas, container_name=container, original=source)
        assert rendered == source.replace("removal_cost = -1", "removal_cost = 100")

    def test_ensure_idea_and_type_checks(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path)
        idea = mod.ensure_idea(
            "ISR_ensured",
            available="has_war = no",
            hidden_modifier={"stability_factor": 0.05},
            targeted_modifier=["tag = GER\nattack_bonus_against = 0.1"],
        )
        assert idea.hidden_modifier == {"stability_factor": 0.05}
        # hidden_modifier=None leaves existing hidden_modifier untouched (like modifier=None).
        mod.ensure_idea("ISR_ensured", hidden_modifier=None, on_add="add_political_power = 5")
        assert mod.get_idea("ISR_ensured").hidden_modifier == {"stability_factor": 0.05}
        assert mod.get_idea("ISR_ensured").on_add == "add_political_power = 5"

        with pytest.raises(TypeError, match="targeted_modifier must be a sequence of strings"):
            mod.create_idea("ISR_bad_tm", targeted_modifier="tag = GER")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="targeted_modifier must be a sequence of strings"):
            mod.update_idea("ISR_ensured", targeted_modifier="tag = GER")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="targeted_modifier entries must be strings"):
            mod.create_idea("ISR_bad_tm2", targeted_modifier=[123])  # type: ignore[list-item]
        with pytest.raises(TypeError, match="hidden_modifier must be a dict"):
            mod.create_idea("ISR_bad_hm", hidden_modifier=["a"])  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="hidden_modifier must be a dict"):
            mod.update_idea("ISR_ensured", hidden_modifier="bad")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="available cannot be None"):
            mod.create_idea("ISR_bad_av", available=None)  # type: ignore[arg-type]

    def test_validate_idea_recognizes_new_effect_blocks_and_script_warnings(self) -> None:
        for kwargs in (
            {"hidden_modifier": {"stability_factor": 0.1}},
            {"targeted_modifier": ["tag = GER\nattack_bonus_against = 0.1"]},
            {"equipment_bonus": "infantry_equipment = { build_cost_ic = -0.1 }"},
            {"on_add": "add_political_power = 10"},
            {"on_remove": "add_political_power = -10"},
        ):
            issues = validate_idea(Idea(id="has_eff", **kwargs))  # type: ignore[arg-type]
            assert "idea_without_effect" not in {i.code for i in issues}, kwargs

        # validate_idea catches set_owner and broken war declaration in on_add/on_remove.
        bad_idea = Idea(
            id="bad_scripts",
            on_add="set_owner = GER",
            on_remove="declare_war_on = { type = annex_everything }",
        )
        codes = {i.code for i in validate_idea(bad_idea)}
        assert "history_set_owner_in_effect" in codes
        assert "missing_effect_target" in codes

        # Malformed syntax in available/cancel is caught directly too.
        malformed = Idea(id="bad_syn", available="has_war = { yes")
        assert "script_syntax" in {i.code for i in validate_idea(malformed)}

    def test_script_and_reference_validation_on_idea_triggers_and_effects(
        self, tmp_path: Path
    ) -> None:
        game = _fake_game_with_docs(tmp_path)
        mod = Mod(tmp_path / "mod", hoi4_install=game)
        mod.create_event("tss_test.1", title="tss_test.1.t", description="tss_test.1.d")

        # 1. Clean idea using all new trigger/effect/hidden_modifier fields validates cleanly!
        mod.create_idea(
            "ISR_clean_spirit",
            modifier={"stability_factor": 0.05},
            hidden_modifier={"war_support_factor": 0.05},
            available="has_war = no",
            cancel="has_country_flag = isr_stop_flag",
            on_add="set_country_flag = isr_stop_flag\nadd_political_power = 10\ncountry_event = tss_test.1",
            on_remove="clr_country_flag = isr_stop_flag\nadd_political_power = -5",
        )
        issues = mod.validate(stage="build")
        assert issues == []

        # 2. Bad references & scope/vocabulary errors in available/cancel/on_add/on_remove are caught
        #    BOTH before save() (pending) and after save()!
        mod.create_idea(
            "ISR_bad_spirit",
            hidden_modifier={"totally_bogus_modifier_xyz": 0.5},
            available="has_idea = missing_avail_idea\nadd_political_power = 5",
            cancel="has_idea = missing_cancel_idea\nis_core_of = GER",
            on_add=(
                "country_event = missing_evt.1\n"
                "add_ideas = missing_added_idea\n"
                "recruit_character = fake_char\n"
                "add_core_of = 1\n"
                "ZZZ = { add_political_power = 1 }\n"
                "has_war = yes"
            ),
            on_remove="remove_ideas = missing_removed_idea\ncountry_event = missing_evt.2",
        )
        for phase in ("pending", "saved"):
            if phase == "saved":
                mod.save(require_changes=True)
            found = mod.validate(stage="build")
            by_code: dict[str, list[str]] = {}
            for issue in found:
                by_code.setdefault(issue.code, []).append(issue.message)

            # Reference checks across available, cancel, on_add, on_remove.
            idea_ref_msgs = "\n".join(by_code.get("unknown_idea_reference", []))
            assert "missing_avail_idea" in idea_ref_msgs, phase
            assert "missing_cancel_idea" in idea_ref_msgs, phase
            assert "missing_added_idea" in idea_ref_msgs, phase
            assert "missing_removed_idea" in idea_ref_msgs, phase

            evt_ref_msgs = "\n".join(by_code.get("unknown_event_reference", []))
            assert "missing_evt.1" in evt_ref_msgs, phase
            assert "missing_evt.2" in evt_ref_msgs, phase

            assert "runtime_recruit_character" in by_code, phase
            assert "country_scope_core_effect" in by_code, phase
            assert "unknown_country_scope" in by_code, phase

            # Vocabulary & scope checks:
            # - add_political_power in available (trigger block) -> unknown_trigger_token
            # - is_core_of in cancel (COUNTRY scope) -> unsupported_trigger_scope
            # - has_war in on_add (effect block) -> unknown_effect_token
            # - totally_bogus_modifier_xyz in hidden_modifier -> unknown_modifier_token
            assert "unknown_trigger_token" in by_code, phase
            assert "unsupported_trigger_scope" in by_code, phase
            assert "unknown_effect_token" in by_code, phase
            assert "unknown_modifier_token" in by_code, phase

    def test_uncategorized_idea_scripts_are_also_validated(self, tmp_path: Path) -> None:
        mod = Mod(tmp_path)
        mod.create_idea(
            "direct_spirit",
            category="",
            available="has_idea = ghost_idea",
            on_add="recruit_character = ghost_char",
        )
        codes = {i.code for i in mod.validate(stage="build")}
        assert "unknown_idea_reference" in codes
        assert "runtime_recruit_character" in codes

    def test_release_liveness_tracks_events_ideas_and_flags_in_idea_lifecycle(
        self, tmp_path: Path
    ) -> None:
        mod = Mod(tmp_path)
        mod.create_country("ISR", "Israel")
        mod.create_event(
            "isr_life.1",
            title="isr_life.1.t",
            description="isr_life.1.d",
            is_triggered_only=True,
        )
        mod.create_idea(
            "ISR_stage_2",
            modifier={"stability_factor": 0.05},
        )
        mod.create_idea(
            "ISR_stage_1",
            modifier={"political_power_gain": 0.1},
            cancel="has_country_flag = isr_stage_1_done",
            on_add="set_country_flag = isr_stage_1_done\ncountry_event = isr_life.1",
            on_remove="add_ideas = ISR_stage_2",
        )
        mod.update_country("ISR", ideas=["ISR_stage_1"])

        report = mod.analyze_content_liveness()
        assert "isr_life.1" in report.fired_events
        assert "isr_life.1" not in report.unfired_events
        assert "ISR_stage_2" in report.granted_ideas
        assert "ISR_stage_2" not in report.ungranted_ideas
        assert "isr_stage_1_done" not in report.flags_set_only
        assert "isr_stage_1_done" not in report.flags_read_only

    def test_serialize_idea_fresh_escapes_and_rejects_malformed_blocks(self) -> None:
        with pytest.raises(ValueError):
            serialize_idea(Idea(id="bad", on_add="add_political_power = 1 } broken = {"))
        with pytest.raises(ValueError):
            serialize_idea(
                Idea(id="bad", targeted_modifier=["tag = GER } broken = {"])
            )
        with pytest.raises(ValueError):
            serialize_idea(
                Idea(id="bad", hidden_modifier={"bad key }": 1})
            )
        assert load_decision_categories_file.__name__ == "load_decision_categories_file"


def test_decision_custom_cost_blocked_and_tooltip_loc_keys_count_as_used(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_decision_category("tss_ops")
    mod.create_decision(
        "tss_ops",
        "tss_spend_auth",
        custom_cost_trigger="check_variable = { auth >= 2 }",
        custom_cost_text="tss_cost_auth_2",
        complete_effect="add_political_power = 10",
    )
    mod.set_loc("tss_ops", "Operations")
    mod.set_loc("tss_spend_auth", "Spend Authority")
    mod.set_loc("tss_spend_auth_desc", "Spend 2 Authority.")
    mod.set_loc("tss_cost_auth_2", "§Y2§! Authority")
    mod.set_loc("tss_cost_auth_2_blocked", "§R2§! Authority")
    mod.set_loc("tss_cost_auth_2_tooltip", "Costs 2 Authority")
    mod.set_loc("tss_genuinely_unused_key", "Unused")

    for phase, active in (("before_save", mod), ("after_save", None)):
        if active is None:
            mod.save(require_changes=True)
            active = Mod(tmp_path, strict_loading=True)
        report = active.analyze_content_liveness()
        for used_key in (
            "tss_cost_auth_2",
            "tss_cost_auth_2_blocked",
            "tss_cost_auth_2_tooltip",
        ):
            assert used_key not in report.unused_localization, (phase, used_key)
        assert "tss_genuinely_unused_key" in report.unused_localization, phase
        unused_issues = [
            issue
            for issue in active.validate(stage="release", strict_localization=True)
            if issue.code == "unused_localization"
        ]
        assert all("tss_cost_auth_2" not in issue.message for issue in unused_issues), phase
        assert any("tss_genuinely_unused_key" in issue.message for issue in unused_issues), phase
