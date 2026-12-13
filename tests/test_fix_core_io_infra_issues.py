"""Regression tests for Wave 3B core I/O, definitions, catalogs, paths, config, project & release tools issues.

Covers issues:
#69, #106, #121, #128, #155, #156, #166, #169, #184, #197, #204, #209, #210,
#214, #254, #259, #282, #287, #307, #335, #337, #343, #344, #387, #389, #395, #398.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hoi4 import (
    AdvisorRole,
    Character,
    CharacterPortrait,
    CountryLeaderRole,
    Focus,
    Mod,
    render_sprite_type,
)
from hoi4.assets import upsert_sprite_type
from hoi4.config import Config, find_config
from hoi4.diff import unified_diff
from hoi4.layers import expand_replace_paths
from hoi4.parser import parse_pdx
from hoi4.patching import _render_block_body_like
from hoi4.paths import require_country_tag, require_event_namespace, require_script_id
from hoi4.project import (
    create_mod_structure,
    detect_launcher_mod_directory,
    generate_mod_descriptor,
    scan_mod_descriptors,
    scan_replace_paths,
    write_mod_descriptors,
)
from hoi4.release_gate import measure_unified_diff
from hoi4.release_tools import changelog_section
from hoi4.textio import decode_text, detect_format, encode_text


def _write(root: Path, relative: str, content: str | bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8", newline="")
    return path


# ── Issue #69: Pending idea-file replacements & deletions in import_script_file ──


def test_import_idea_relocation_after_pending_replacement_and_rollback(tmp_path: Path) -> None:
    mod_root = tmp_path / "mod"
    _write(
        mod_root,
        "common/ideas/old.txt",
        "ideas = {\n\tcountry = {\n\t\tidea_a = { picture = generic }\n\t\tidea_keep = { picture = generic }\n\t}\n}\n",
    )
    replacement = _write(
        tmp_path / "src",
        "old_replacement.txt",
        "ideas = {\n\tcountry = {\n\t\tidea_keep = { picture = generic }\n\t}\n}\n",
    )
    relocated = _write(
        tmp_path / "src",
        "new_idea.txt",
        "ideas = {\n\tcountry = {\n\t\tidea_a = { picture = generic }\n\t}\n}\n",
    )
    surviving_conflict = _write(
        tmp_path / "src",
        "keep_conflict.txt",
        "ideas = {\n\tcountry = {\n\t\tidea_keep = { picture = generic }\n\t}\n}\n",
    )

    mod = Mod(mod_root)
    with mod.transaction():
        mod.import_script_file(replacement, "common/ideas/old.txt", overwrite=True)
        mod.import_script_file(relocated, "common/ideas/new.txt")
        assert mod.get_idea("idea_a").path == mod_root / "common/ideas/new.txt"
        with pytest.raises(ValueError, match="conflicts"):
            mod.import_script_file(surviving_conflict, "common/ideas/conflict.txt")
    # Rollback restored old.txt as active, so relocating without replacement still conflicts.
    with pytest.raises(ValueError, match="conflicts"):
        mod.import_script_file(relocated, "common/ideas/new.txt")

    mod.import_script_file(replacement, "common/ideas/old.txt", overwrite=True)
    mod.import_script_file(relocated, "common/ideas/new.txt")
    preview = mod.preview()
    assert "common/ideas/old.txt" in preview
    assert "common/ideas/new.txt" in preview
    result = mod.save(require_changes=True)
    assert set(result.written_files) == {
        mod_root / "common/ideas/old.txt",
        mod_root / "common/ideas/new.txt",
    }

    reloaded = Mod(mod_root)
    assert reloaded.get_idea("idea_a").path == mod_root / "common/ideas/new.txt"
    assert reloaded.get_idea("idea_keep").path == mod_root / "common/ideas/old.txt"


def test_import_idea_relocation_after_pending_delete_and_inherited_collision(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    _write(
        game,
        "common/ideas/vanilla_other.txt",
        "ideas = {\n\tcountry = {\n\t\tvanilla_idea = { picture = generic }\n\t}\n}\n",
    )
    _write(
        mod_root,
        "common/ideas/old.txt",
        "ideas = {\n\tcountry = {\n\t\tmovable_idea = { picture = generic }\n\t\tsibling_idea = { picture = generic }\n\t}\n}\n",
    )
    relocated = _write(
        tmp_path / "src",
        "moved.txt",
        "ideas = {\n\tcountry = {\n\t\tmovable_idea = { picture = generic }\n\t}\n}\n",
    )
    vanilla_dup = _write(
        tmp_path / "src",
        "vanilla_dup.txt",
        "ideas = {\n\tcountry = {\n\t\tvanilla_idea = { picture = generic }\n\t}\n}\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.delete_idea("movable_idea")
    mod.import_script_file(relocated, "common/ideas/new.txt")
    # Untouched inherited file collision is still detected.
    with pytest.raises(ValueError, match="conflict"):
        mod.import_script_file(vanilla_dup, "common/ideas/vanilla_dup.txt")
    mod.save(require_changes=True)

    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.get_idea("movable_idea").path == mod_root / "common/ideas/new.txt"
    assert reloaded.get_idea("sibling_idea").path == mod_root / "common/ideas/old.txt"


# ── Issues #106 & #210: Non-object and ill-typed .hoi4.json ──


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        '"a string"',
        "5",
        "null",
        "true",
        "false",
        '{"mod_path": 5}',
        '{"mod_path": false}',
        '{"mod_path": []}',
        '{"hoi4_install": 123}',
        '{"base_mod_paths": 5}',
        '{"base_mod_paths": "single"}',
        '{"base_mod_paths": null}',
        '{"base_mod_paths": [5]}',
        '{"base_mod_paths": {}}',
    ],
)
def test_find_config_and_from_config_handle_non_object_and_ill_typed_json(
    tmp_path: Path, payload: str
) -> None:
    (tmp_path / ".hoi4.json").write_text(payload, encoding="utf-8")

    assert find_config(tmp_path) is None
    with pytest.raises(FileNotFoundError):
        Mod.from_config(tmp_path)


def test_config_from_dict_raises_value_error_for_wrong_types() -> None:
    for bad in ([], "text", 5, None):
        with pytest.raises(ValueError):
            Config.from_dict(bad)  # type: ignore[arg-type]
    for bad_mapping in (
        {"mod_path": 5},
        {"mod_path": False},
        {"hoi4_install": []},
        {"base_mod_paths": 5},
        {"base_mod_paths": "not_a_list"},
        {"base_mod_paths": None},
        {"base_mod_paths": [5]},
        {"base_mod_paths": [""]},
    ):
        with pytest.raises(ValueError):
            Config.from_dict(bad_mapping)


# ── Issues #121 & #387: Entry-style definitions preserve identifier line & comments ──


def test_updating_scripted_localisation_keeps_identifier_comment_in_place(tmp_path: Path) -> None:
    source = (
        "# localisation header\n"
        "defined_text = {\n"
        "\tname = GetProbeName # the name note\n"
        "\ttext = {\n"
        "\t\ttrigger = { has_war = yes } # trigger note\n"
        "\t\tlocalization_key = PROBE_WAR\n"
        "\t}\n"
        "\ttext = { localization_key = PROBE_PEACE } # fallback note\n"
        "}\n"
    )
    path = _write(tmp_path, "common/scripted_localisation/probe.txt", source)

    mod = Mod(tmp_path)
    definition = mod.get_definition("scripted_localisation", "GetProbeName")
    assert "# the name note" not in definition.body
    # Unchanged body round-trips as a no-op.
    mod.update_definition("scripted_localisation", "GetProbeName", definition.body)
    assert mod.preview() == ""

    mod.update_definition(
        "scripted_localisation",
        "GetProbeName",
        definition.body.replace("PROBE_PEACE", "PROBE_PEACE2"),
    )
    mod.save(require_changes=True)

    assert path.read_text(encoding="utf-8") == source.replace("PROBE_PEACE", "PROBE_PEACE2", 1)


def test_updating_scripted_localisation_keeps_identifier_below_preceding_comment(
    tmp_path: Path,
) -> None:
    source = (
        "defined_text = {\n"
        "    # the name first\n"
        "    name = GetProbe   # keep me\n"
        "    text = {\n"
        "        trigger = { tag = GER }\n"
        "        localization_key = PROBE_foo\n"
        "    }\n"
        "    # trailing note\n"
        "}\n"
    )
    path = _write(tmp_path, "common/scripted_localisation/probe.txt", source)

    mod = Mod(tmp_path)
    definition = mod.get_definition("scripted_localisation", "GetProbe")
    mod.update_definition(
        "scripted_localisation",
        "GetProbe",
        definition.body.replace("PROBE_foo", "PROBE_foo2"),
    )
    mod.save(require_changes=True)

    assert path.read_text(encoding="utf-8") == source.replace("PROBE_foo", "PROBE_foo2")


def test_updating_autonomy_state_keeps_id_comment_in_place(tmp_path: Path) -> None:
    source = (
        "autonomy_state = {\n"
        "\t# header note\n"
        "\tid = probe_auto # id note\n"
        "\tis_puppet = yes\n"
        "\tmanpower_factor = 0.5\n"
        "}\n"
    )
    path = _write(tmp_path, "common/autonomous_states/probe.txt", source)

    mod = Mod(tmp_path)
    definition = mod.get_definition("autonomy_state", "probe_auto")
    mod.update_definition(
        "autonomy_state",
        "probe_auto",
        definition.body.replace("0.5", "0.75"),
    )
    mod.save(require_changes=True)

    assert path.read_text(encoding="utf-8") == source.replace("0.5", "0.75")


# ── Issue #128: Comment-only definition body updates ──


def test_update_definition_writes_changed_and_added_comments(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "common/scripted_effects/sdk_effects.txt",
        "my_effect = {\n\t# Old explanation.\n\tadd_stability = 0.1\n}\n",
    )
    mod = Mod(tmp_path)
    assert mod.get_definition("scripted_effect", "my_effect").body == (
        "# Old explanation.\nadd_stability = 0.1"
    )

    mod.update_definition(
        "scripted_effect", "my_effect", "# New explanation.\nadd_stability = 0.1"
    )
    assert "# New explanation." in mod.preview()
    mod.save(require_changes=True)
    saved = path.read_text(encoding="utf-8")
    assert "# New explanation." in saved
    assert "# Old explanation." not in saved
    assert Mod(tmp_path).get_definition("scripted_effect", "my_effect").body == (
        "# New explanation.\nadd_stability = 0.1"
    )


def test_create_definition_overwrite_writes_new_comment_and_comment_free_stays_noop(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path,
        "common/scripted_effects/sdk_effects.txt",
        "my_effect = {\n\tadd_stability = 0.1\n}\n",
    )
    mod = Mod(tmp_path)

    mod.create_definition(
        "scripted_effect",
        "my_effect",
        "# Explain the balance.\nadd_stability = 0.1",
        overwrite=True,
    )
    assert "# Explain the balance." in mod.preview()
    mod.save(require_changes=True)
    assert "# Explain the balance." in path.read_text(encoding="utf-8")

    # Passing a comment-free body with identical statements leaves existing comments intact.
    reloaded = Mod(tmp_path)
    reloaded.update_definition("scripted_effect", "my_effect", "add_stability = 0.1")
    assert reloaded.preview() == ""


# ── Issue #155: Preserve unchanged lines, trailing spaces, blank lines, opening-brace comment ──


def test_appending_statement_keeps_unchanged_lines_and_whitespace(tmp_path: Path) -> None:
    original = (
        "technologies = {\n"
        "\tmy_tech = {\n"
        "\t\tallow = {   \n"
        "\t\t\talways = no\n"
        "\t\t}\n"
        "\n"
        "\t\tlogistics_company = {\n"
        "\t\t\tsupply_consumption_factor = -0.15  \n"
        "\t\t}\n"
        "\t}\n"
        "\n"
        "\tother_tech = {\n"
        "\t\tresearch_cost = 3\n"
        "\t}\n"
        "}\n"
    )
    _write(tmp_path, "descriptor.mod", 'name = "test"\n')
    path = _write(tmp_path, "common/technologies/support.txt", original)

    mod = Mod(tmp_path)
    definition = mod.get_definition("technology", "my_tech")
    mod.update_definition("technology", "my_tech", definition.body + "\nstart_year = 1936")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert "start_year = 1936" in saved
    assert "\t\tallow = {   \n" in saved
    assert "\t\t\tsupply_consumption_factor = -0.15  \n" in saved
    assert "\t\t}\n\n\t\tlogistics_company = {\n" in saved
    assert "\tother_tech = {\n\t\tresearch_cost = 3\n\t}\n" in saved


def test_definition_keeps_indentation_when_body_starts_with_opening_brace_comment(
    tmp_path: Path,
) -> None:
    commented = (
        "technologies = {\n"
        "\tmy_tech = { # hidden support tech\n"
        "\t\tallow = {\n"
        "\t\t\talways = no\n"
        "\t\t}\n"
        "\n"
        "\t\tresearch_cost = 1\n"
        "\t}\n"
        "}\n"
    )
    _write(tmp_path, "descriptor.mod", 'name = "test"\n')
    path = _write(tmp_path, "common/technologies/commented.txt", commented)

    mod = Mod(tmp_path)
    definition = mod.get_definition("technology", "my_tech")
    mod.update_definition("technology", "my_tech", definition.body + "\nstart_year = 1936")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert "start_year = 1936" in saved
    assert "\n\t\tallow = {\n\t\t\talways = no\n\t\t}\n" in saved
    assert "\n\t\tresearch_cost = 1\n" in saved
    assert "\t\t}\n\n\t\tresearch_cost = 1\n" in saved

    # Direct fallback check on _render_block_body_like as well.
    rendered = _render_block_body_like(
        " # note\n\t\ta = 1\n\t", "# note\na = 1\n\nb = 2", "\n", "\t"
    )
    assert "\n\t\ta = 1\n\n\t\tb = 2\n\t" in rendered


# ── Issues #156 & #259: Blank line after lone CR in mixed-newline textio ──


def test_blank_line_inserted_or_edited_after_lone_cr_round_trips() -> None:
    # Issue #156: insertion
    original_ins = b"a = 1\nb = 2\rc = 3\n"
    text_ins = decode_text(original_ins)
    assert text_ins == "a = 1\nb = 2\nc = 3\n"
    assert detect_format(original_ins).newline == "\n"
    assert detect_format(original_ins).mixed_newlines is True
    edited_ins = text_ins.replace("b = 2\n", "b = 2\n\n")
    saved_ins = encode_text(edited_ins, like=original_ins)
    assert decode_text(saved_ins) == edited_ins
    assert saved_ins.startswith(b"a = 1\nb = 2\r")

    # Issue #259: replacement to empty line
    original_rep = b"first\rsecond\nthird\n"
    edited_rep = "first\n\nthird\n"
    saved_rep = encode_text(edited_rep, like=original_rep)
    assert decode_text(saved_rep) == edited_rep
    assert saved_rep.startswith(b"first\r")

    # Deletion bringing a lone CR directly before an existing LF blank line
    original_del = b"first\rsecond\n\nthird\n"
    edited_del = "first\n\nthird\n"
    saved_del = encode_text(edited_del, like=original_del)
    assert decode_text(saved_del) == edited_del

    # Multiple consecutive blank lines after a lone CR
    edited_multi = "first\n\n\nthird\n"
    saved_multi = encode_text(edited_multi, like=original_rep)
    assert decode_text(saved_multi) == edited_multi


# ── Issues #166, #214, #282, #398: Sprite casing & standalone effective layers ──


def _setup_mod_with_portrait(
    tmp_path: Path, gfx_body: str, sprite_name: str, texture_rel: str
) -> Mod:
    mod_dir = tmp_path / "mod"
    _write(mod_dir, texture_rel, b"DDS ")
    _write(mod_dir, "interface/tst_portraits.gfx", f"spriteTypes = {{\n{gfx_body}\n}}\n")

    mod = Mod(mod_dir)
    mod.create_country("TST", "Testland", capital=1)
    mod.create_character(
        "TST",
        Character(
            id="tst_leader",
            name="Test Leader",
            portraits=[
                CharacterPortrait(channel="civilian", large=sprite_name, small=sprite_name)
            ],
            roles=[
                CountryLeaderRole(ideology="neutrality"),
                AdvisorRole(slot="political_advisor"),
            ],
        ),
    )
    mod.create_focus_tree("tst_focus", "TST")
    mod.add_focus("tst_focus", Focus(id="TST_focus", x=0, y=0, icon=sprite_name))
    mod.set_focus_loc("TST_focus", "Test Focus", "Desc")
    return mod


def test_render_sprite_type_and_mixed_case_keys_match_country_package_validation(
    tmp_path: Path,
) -> None:
    sprite_name = "GFX_leader_tst"
    texture_rel = "gfx/leaders/TST/leader.dds"
    mod = _setup_mod_with_portrait(
        tmp_path / "pascal",
        render_sprite_type(sprite_name, texture_rel),
        sprite_name,
        texture_rel,
    )
    assert mod._known_sprite_textures()[sprite_name] == texture_rel
    assert not [i for i in mod.validate(stage="build", validate_icons=True) if i.code == "unknown_focus_icon"]
    report = mod.validate_country_package("TST")
    assert not {
        f.code
        for f in report.findings
        if f.code in {"missing_character_portrait_gfx", "missing_character_portrait_texture"}
        and ("tst_leader" in f.message or sprite_name in f.message)
    }

    # Mixed-case Name and textureFile keys
    adv_sprite = "GFX_advisor_tst"
    adv_tex = "gfx/leaders/TST/advisor.dds"
    mixed_block = f'\tspriteType = {{\n\t\tName = "{adv_sprite}"\n\t\ttextureFile = "{adv_tex}"\n\t}}'
    mod2 = _setup_mod_with_portrait(tmp_path / "mixed", mixed_block, adv_sprite, adv_tex)
    assert mod2._known_sprite_textures()[adv_sprite] == adv_tex
    report2 = mod2.validate_country_package("TST")
    assert not {
        f.code
        for f in report2.findings
        if f.code in {"missing_character_portrait_gfx", "missing_character_portrait_texture"}
        and ("tst_leader" in f.message or adv_sprite in f.message)
    }

    # upsert_sprite_type round-trip (#282)
    mod3_root = tmp_path / "upsert" / "mod"
    _write(mod3_root, "gfx/leaders/ABC/advisor_one.dds", b"DDS ")
    gfx_text = upsert_sprite_type(
        "",
        "GFX_portrait_ABC_advisor_one",
        render_sprite_type("GFX_portrait_ABC_advisor_one", "gfx/leaders/ABC/advisor_one.dds"),
    )
    _write(mod3_root, "interface/abc_portraits.gfx", gfx_text)
    mod3 = Mod(mod3_root)
    mod3.create_country("ABC", "Test Country")
    mod3.create_character(
        "ABC",
        Character(
            id="ABC_advisor_one",
            name="Advisor One",
            portraits=[CharacterPortrait(channel="civilian", small="GFX_portrait_ABC_advisor_one")],
            roles=[AdvisorRole(slot="political_advisor")],
        ),
    )
    assert "GFX_portrait_ABC_advisor_one" in mod3._known_focus_icons()
    assert not [
        issue
        for issue in mod3.validate_country_package("ABC").findings
        if "GFX_portrait_ABC_advisor_one" in issue.message
    ]


def test_standalone_replace_path_and_gfx_override_hide_vanilla_sprites_and_textures(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    _write(
        game,
        "interface/portraits.gfx",
        "spriteTypes = {\n"
        '\tspriteType = { name = "GFX_vanilla_leader" texturefile = "gfx/leaders/VAN/leader.dds" }\n'
        '\tspriteType = { name = "GFX_vanilla_advisor" texturefile = "gfx/interface/ideas/advisor.dds" }\n'
        "}\n",
    )
    _write(game, "gfx/leaders/VAN/leader.dds", b"DDS ")
    _write(game, "gfx/interface/ideas/advisor.dds", b"DDS ")

    # Case 1: replace_path hides both vanilla sprites and textures (#214, #398)
    tc_root = tmp_path / "tc_mod"
    _write(tc_root, "descriptor.mod", 'name="TC"\nreplace_path="interface"\nreplace_path="gfx"\n')
    _write(
        tc_root,
        "interface/mod_sprites.gfx",
        'spriteTypes = {\n\tspriteType = { name = "GFX_mod_advisor" texturefile = "gfx/interface/ideas/advisor.dds" }\n}\n',
    )
    tc_mod = Mod(tc_root, hoi4_install=game)
    tc_mod.create_country("TST", "Testland", capital=1)
    tc_mod.create_character(
        "TST",
        Character(
            id="TST_adv",
            name="Adv",
            portraits=[
                CharacterPortrait(
                    channel="civilian",
                    large="GFX_vanilla_leader",
                    small="GFX_mod_advisor",
                )
            ],
            roles=[AdvisorRole(slot="political_advisor")],
        ),
    )
    assert "GFX_vanilla_leader" not in tc_mod._known_sprite_textures()
    assert not tc_mod._texture_exists("gfx/interface/ideas/advisor.dds")
    tc_report = tc_mod.validate_country_package("TST", lifecycle="runtime", check_geography=False)
    assert any(
        f.code == "missing_character_portrait_gfx" and "GFX_vanilla_leader" in f.message
        for f in tc_report.findings
    )
    assert any(
        f.code == "missing_character_portrait_texture"
        and "gfx/interface/ideas/advisor.dds" in f.message
        for f in tc_report.findings
    )

    # Case 2: same-path interface/portraits.gfx override removes vanilla sprite (#214, #282, #398)
    ov_root = tmp_path / "ov_mod"
    _write(
        ov_root,
        "interface/portraits.gfx",
        'spriteTypes = {\n\tspriteType = { name = "GFX_vanilla_leader" texturefile = "gfx/leaders/VAN/leader.dds" }\n}\n',
    )
    ov_mod = Mod(ov_root, hoi4_install=game)
    ov_mod.create_country("TST", "Testland", capital=1)
    ov_mod.create_character(
        "TST",
        Character(
            id="TST_adv",
            name="Adv",
            portraits=[CharacterPortrait(channel="civilian", small="GFX_vanilla_advisor")],
            roles=[AdvisorRole(slot="political_advisor")],
        ),
    )
    assert "GFX_vanilla_advisor" not in ov_mod._known_sprite_textures()
    assert "GFX_vanilla_advisor" not in ov_mod._known_focus_icons()
    ov_report = ov_mod.validate_country_package("TST", lifecycle="runtime", check_geography=False)
    assert any(
        f.code == "missing_character_portrait_gfx" and "GFX_vanilla_advisor" in f.message
        for f in ov_report.findings
    )


# ── Issues #169 & #335: None IDs rejected with TypeError ──


def test_path_validators_reject_none_with_type_error() -> None:
    with pytest.raises(TypeError, match="None"):
        require_script_id(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="None"):
        require_event_namespace(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="None"):
        require_country_tag(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "create",
    [
        pytest.param(lambda mod: mod.create_event(None), id="event"),
        pytest.param(lambda mod: mod.create_idea(None), id="idea"),
        pytest.param(lambda mod: mod.create_focus_tree(None, "GER"), id="focus_tree"),
        pytest.param(
            lambda mod: mod.create_character("GER", Character(id=None), recruit=False),  # type: ignore[arg-type]
            id="character",
        ),
        pytest.param(lambda mod: mod.create_decision_category(None), id="decision_category"),
        pytest.param(lambda mod: mod.create_ideology(None), id="ideology"),
        pytest.param(lambda mod: mod.create_dynamic_modifier(None), id="dynamic_modifier"),
        pytest.param(lambda mod: mod.create_on_action(None), id="on_action"),
    ],
)
def test_creators_refuse_none_id_with_type_error_and_stage_nothing(
    tmp_path: Path, create
) -> None:
    mod = Mod(tmp_path)
    with pytest.raises(TypeError):
        create(mod)
    assert mod.preview() == ""
    assert mod.list_events() == []


# ── Issues #184 & #254: CP1252 sibling files in import_script_file ──


def test_import_script_file_handles_cp1252_vanilla_and_mod_siblings(tmp_path: Path) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    _write(
        game,
        "common/scripted_triggers/00_vanilla.txt",
        b"# Caf\xe9 diplomacy triggers\nvanilla_trigger = { always = yes }\n",
    )
    _write(
        mod_root,
        "common/scripted_effects/00_existing.txt",
        b"# Caf\xe9 effect\nexisting_effect = { add_political_power = 5 }\n",
    )

    trigger_src = _write(tmp_path / "src", "mod_triggers.txt", "mod_custom_trigger = { always = yes }\n")
    effect_src = _write(tmp_path / "src", "fresh.txt", "new_effect = { add_political_power = 10 }\n")
    conflict_src = _write(
        tmp_path / "src", "conflict.txt", "existing_effect = { add_political_power = 20 }\n"
    )

    mod = Mod(mod_root, hoi4_install=game)
    trig_target = mod.import_script_file(trigger_src, "common/scripted_triggers/mod_triggers.txt")
    eff_target = mod.import_script_file(effect_src, "common/scripted_effects/mod_effects.txt")
    with pytest.raises(ValueError, match="conflicts"):
        mod.import_script_file(conflict_src, "common/scripted_effects/conflict.txt")

    result = mod.save(require_changes=True)
    assert trig_target in result.written_files
    assert eff_target in result.written_files
    assert "mod_custom_trigger" in trig_target.read_text(encoding="utf-8")


# ── Issue #197: changelog_section undated headings ──


def test_changelog_section_keeps_first_bullet_after_undated_heading(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [1.2.3]\n\n- First fix.\n- Second fix.\n\n"
        "## [1.2.2]\n\n- Only fix.\n\n"
        "## [1.2.1] - 2026-01-01\n\n- Dated fix.\n\n"
        "## [1.2.0]\n\n"
        "## [1.1.9]\n\n- Old.\n",
        encoding="utf-8",
    )
    assert changelog_section(tmp_path, "1.2.3") == "- First fix.\n- Second fix."
    assert changelog_section(tmp_path, "1.2.2") == "- Only fix."
    assert changelog_section(tmp_path, "1.2.1") == "- Dated fix."
    with pytest.raises(ValueError, match="empty"):
        changelog_section(tmp_path, "1.2.0")


# ── Issue #204: import_script_file duplicate-ID checks across DEFINITION_KINDS ──


def test_import_script_file_rejects_duplicate_ids_across_definition_domains(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path / "mod")
    mod.create_definition("technology", "shared_tech", "research_cost = 1")
    tech_src = _write(
        tmp_path / "src",
        "incoming_tech.txt",
        "technologies = {\n\tshared_tech = { research_cost = 2 }\n}\n",
    )
    with pytest.raises(ValueError, match="conflicts"):
        mod.import_script_file(tech_src, "common/technologies/incoming.txt")

    # Duplicate ID within the imported file itself is rejected too.
    dup_tech = _write(
        tmp_path / "src",
        "dup_tech.txt",
        "technologies = {\n\tdup_t = { research_cost = 1 }\n\tdup_t = { research_cost = 2 }\n}\n",
    )
    with pytest.raises(ValueError, match="duplicate"):
        mod.import_script_file(dup_tech, "common/technologies/dup.txt")

    # Entry-style domain (scripted_localisation) collision check
    mod.create_scripted_localisation("GetShared", [("", "SHARED_KEY")])
    loc_src = _write(
        tmp_path / "src",
        "loc.txt",
        "defined_text = {\n\tname = GetShared\n\ttext = { localization_key = OTHER }\n}\n",
    )
    with pytest.raises(ValueError, match="conflicts"):
        mod.import_script_file(loc_src, "common/scripted_localisation/other.txt")

    # Deleting the pending definition frees the ID for import into another file.
    mod.delete_definition("technology", "shared_tech")
    target = mod.import_script_file(tech_src, "common/technologies/incoming.txt")
    assert target == tmp_path / "mod/common/technologies/incoming.txt"


# ── Issues #209 & #395: Bare strings rejected instead of character-split ──


def test_project_helpers_reject_bare_string_iterables(tmp_path: Path) -> None:
    root = tmp_path / "mod"
    launcher = tmp_path / "launcher"

    with pytest.raises(ValueError, match="tags"):
        write_mod_descriptors(root, launcher, "Test", tags="Gameplay")

    with pytest.raises(ValueError, match="replace"):
        write_mod_descriptors(root, launcher, "Test", replace_paths="ideas")

    with pytest.raises(ValueError, match="replace"):
        write_mod_descriptors(root, launcher, "Test", replace_paths=Path("common"))

    with pytest.raises(ValueError, match="tags"):
        generate_mod_descriptor(root, launcher, "Test", tags="Graphics")

    with pytest.raises(ValueError, match="directories"):
        create_mod_structure(root, "common")

    with pytest.raises(ValueError, match="candidates"):
        scan_replace_paths(root, "common")

    with pytest.raises(ValueError, match="allowed_roots"):
        scan_mod_descriptors(launcher, allowed_roots=str(tmp_path))

    with pytest.raises(ValueError, match="paths"):
        expand_replace_paths("common", [root])

    # Nothing was written when rejected.
    assert not root.exists()
    assert not launcher.exists()


# ── Issue #287: Liveness ignores flag reads from shadowed/replaced localisation ──


def test_liveness_ignores_flag_reads_in_shadowed_and_replaced_localisation(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    relative = "localisation/english/example_l_english.yml"
    _write(game, relative, '\ufeffl_english:\n KEY:0 "[?hidden_flag:days_left]"\n')
    _write(mod_root, relative, '\ufeffl_english:\n KEY:0 "Replacement"\n')

    mod = Mod(mod_root, hoi4_install=game)
    assert mod.get_loc("KEY") == "Replacement"
    mod.create_focus_tree("ABC_tree", "ABC")
    mod.add_focus(
        "ABC_tree",
        Focus(id="ABC_focus", completion_reward="set_country_flag = hidden_flag"),
    )
    report = mod.analyze_content_liveness()
    assert "hidden_flag" in report.flags_set_only

    # replace_path="localisation" also hides game localisation flag reads.
    tc_root = tmp_path / "tc"
    _write(tc_root, "descriptor.mod", 'name = "tc"\nreplace_path = "localisation"\n')
    tc = Mod(tc_root, hoi4_install=game)
    tc.create_focus_tree("ABC_tree", "ABC")
    tc.add_focus(
        "ABC_tree",
        Focus(id="ABC_focus", completion_reward="set_country_flag = hidden_flag"),
    )
    assert "hidden_flag" in tc.analyze_content_liveness().flags_set_only

    # Pending same-path localisation override before save() hides the game file too.
    pending_root = tmp_path / "pending"
    pending_mod = Mod(pending_root, hoi4_install=game)
    pending_mod.set_loc("KEY", "Replacement", path=relative)
    pending_mod.create_focus_tree("ABC_tree", "ABC")
    pending_mod.add_focus(
        "ABC_tree",
        Focus(id="ABC_focus", completion_reward="set_country_flag = hidden_flag"),
    )
    assert "hidden_flag" in pending_mod.analyze_content_liveness().flags_set_only


# ── Issue #307: create_mod_structure prevalidates ancestor files ──


def test_create_mod_structure_rejects_file_ancestor_before_creating_other_dirs(
    tmp_path: Path,
) -> None:
    root = tmp_path / "mod"
    root.mkdir()
    (root / "history").write_text("existing file", encoding="utf-8")

    with pytest.raises(NotADirectoryError):
        create_mod_structure(root, ["common/ideas", "history/states"])

    assert not (root / "common").exists()
    assert (root / "history").read_text(encoding="utf-8") == "existing file"

    # Non-directory ancestor of mod_root itself is rejected cleanly too.
    blocker = tmp_path / "blocker"
    blocker.write_text("file", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        create_mod_structure(blocker / "mod", ["common/ideas"])


# ── Issue #337: unified_diff preserves Unicode line separators inside physical lines ──


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\f"])
def test_unified_diff_keeps_unicode_separators_inside_physical_line(sep: str) -> None:
    old = f'name = "first{sep}old"\n'
    new = f'name = "first{sep}new"\n'

    diff = unified_diff(old, new, "example.txt")

    assert diff == (
        "--- a/example.txt\n+++ b/example.txt\n@@ -1 +1 @@\n"
        f'-name = "first{sep}old"\n+name = "first{sep}new"\n'
    )
    stats = measure_unified_diff(diff)
    assert (stats.additions, stats.deletions) == (1, 1)


# ── Issue #343: detect_launcher_mod_directory does not partially expand variable prefixes ──


@pytest.mark.parametrize(
    "variable",
    ["$HOME_BACKUP", "$XDG_DATA_HOME_ALT", "$LINUX_DATA_HOME2", "${HOME_BACKUP}", "${HOME"],
)
def test_unknown_launcher_variables_are_not_partially_expanded(
    tmp_path: Path, variable: str
) -> None:
    install = tmp_path / "game"
    install.mkdir()
    home = tmp_path / "home"
    data = tmp_path / "data"
    (install / "launcher-settings.json").write_text(
        json.dumps({"gameDataPath": variable + "/hoi4"}), encoding="utf-8"
    )

    assert (
        detect_launcher_mod_directory(
            install, home=home, xdg_data_home=data, require_existing=False
        )
        is None
    )


def test_valid_braced_and_unbraced_launcher_variables_still_expand(tmp_path: Path) -> None:
    install = tmp_path / "game"
    install.mkdir()
    home = tmp_path / "home"
    data = tmp_path / "data"

    (install / "launcher-settings.json").write_text(
        json.dumps({"gameDataPath": "${HOME}_alt/hoi4"}), encoding="utf-8"
    )
    assert detect_launcher_mod_directory(
        install, home=home, xdg_data_home=data, require_existing=False
    ) == (tmp_path / "home_alt" / "hoi4" / "mod").resolve(strict=False)

    (install / "launcher-settings.json").write_text(
        json.dumps({"gameDataPath": "$XDG_DATA_HOME/hoi4"}), encoding="utf-8"
    )
    assert detect_launcher_mod_directory(
        install, home=home, xdg_data_home=data, require_existing=False
    ) == (data / "hoi4" / "mod").resolve(strict=False)


# ── Issue #344: Malformed pending edit does not suppress other pending validation or read stale disk ──


def test_validate_checks_other_pending_edits_when_one_pending_edit_has_syntax_error(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_focus_tree("tst_tree", "TST")
    mod.add_focus(
        "tst_tree",
        Focus(id="TST_broken", x=0, y=0, completion_reward="if = {"),
    )
    mod.set_focus_loc("TST_broken", "Broken", "Has unclosed brace.")

    mod.create_event(
        "tst.1",
        title="tst.1.t",
        description="tst.1.d",
        immediate="country_event = { id = missing_ns.99 }",
    )
    mod.set_loc("tst.1.t", "Event Title")
    mod.set_loc("tst.1.d", "Event Desc")

    # Also test same-section isolation (second valid focus file alongside broken focus file).
    mod.create_focus_tree("ok_tree", "OKT")
    mod.add_focus(
        "ok_tree",
        Focus(id="OKT_focus", x=0, y=0, completion_reward="country_event = { id = other_missing.7 }"),
    )
    mod.set_focus_loc("OKT_focus", "OK", "Valid syntax, missing event.")

    issues = mod.validate(stage="build")
    codes = [(issue.code, issue.focus_id, issue.event_id) for issue in issues]

    assert any(code == "script_syntax" and focus_id == "TST_broken" for code, focus_id, _ in codes)
    assert any(
        code == "unknown_event_reference" and event_id == "missing_ns.99"
        for code, _, event_id in codes
    )
    assert any(
        code == "unknown_event_reference" and event_id == "other_missing.7"
        for code, _, event_id in codes
    )


def test_validate_does_not_read_stale_disk_content_when_another_edit_has_syntax_error(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_event(
        "tst.1",
        title="tst.1.t",
        description="tst.1.d",
        immediate="country_event = { id = stale_missing.1 }",
    )
    mod.set_loc("tst.1.t", "Event Title")
    mod.set_loc("tst.1.d", "Event Desc")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    reloaded.update_event("tst.1", immediate="add_political_power = 10")
    reloaded.create_focus_tree("tst_tree", "TST")
    reloaded.add_focus(
        "tst_tree",
        Focus(id="TST_broken", x=0, y=0, completion_reward="if = {"),
    )
    reloaded.set_focus_loc("TST_broken", "Broken", "Has unclosed brace.")

    issues = reloaded.validate(stage="build")
    assert any(
        issue.code == "script_syntax" and issue.focus_id == "TST_broken"
        for issue in issues
    )
    assert not any(
        issue.code == "unknown_event_reference" and issue.event_id == "stale_missing.1"
        for issue in issues
    )
    # Sanity check that parse_pdx is exercised on valid descriptor output too.
    assert parse_pdx('name = "ok"\n').get_value("name") == "ok"


# ── Issue #389: Non-positive max_descriptor_bytes rejected even for missing dir ──


@pytest.mark.parametrize("limit", [0, -1])
def test_issue_389_scan_mod_descriptors_validates_limit_before_missing_dir(
    tmp_path: Path, limit: int
) -> None:
    existing = tmp_path / "mods"
    existing.mkdir()
    with pytest.raises(ValueError, match="max_descriptor_bytes"):
        scan_mod_descriptors(existing, max_descriptor_bytes=limit)

    missing = tmp_path / "missing-mods"
    with pytest.raises(ValueError, match="max_descriptor_bytes"):
        scan_mod_descriptors(missing, max_descriptor_bytes=limit)

    not_a_dir = tmp_path / "not-a-dir.txt"
    not_a_dir.write_text("file", encoding="utf-8")
    with pytest.raises(ValueError, match="max_descriptor_bytes"):
        scan_mod_descriptors(not_a_dir, max_descriptor_bytes=limit)
