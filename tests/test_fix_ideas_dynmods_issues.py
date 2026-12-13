"""Regression tests for ideas and dynamic modifier subsystem issues.

Covers:
- #115, #226, #350: deleting and recreating a dynamic modifier in one session
- #135: ``create_idea()`` docs/code contract for ``desc``
- #157, #271: replacing then merging idea modifiers before save
- #188, #297: default idea path must not hide inherited idea files
- #229: preserving untouched high-precision decimals in dynamic modifiers
- #360: preserving category settings and comments when deleting a category's last idea
- #375: preserving statement indentation when moving an idea across files
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hoi4 import Mod
from hoi4.dynamic_modifiers import (
    DynamicModifier,
    load_dynamic_modifiers_file,
    serialize_dynamic_modifiers_file,
)
from hoi4.syntax import parse

API_DOC = Path(__file__).resolve().parents[1] / "docs" / "api.md"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ── #115, #226, #350: delete + recreate dynamic modifier ───────────────────


def test_115_delete_then_recreate_dynamic_modifier_in_same_file(tmp_path: Path) -> None:
    path = tmp_path / "common/dynamic_modifiers/example.txt"
    _write(path, "example = {\n icon = old_icon\n political_power_gain = 0.1\n}\n")

    mod = Mod(tmp_path)
    mod.delete_dynamic_modifier("example")
    mod.create_dynamic_modifier(
        "example",
        icon="new_icon",
        modifier={"political_power_gain": 0.5},
        path=path,
    )
    assert mod.get_dynamic_modifier("example").icon == "new_icon"
    assert "new_icon" in mod.preview()
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path).get_dynamic_modifier("example")
    assert reloaded.icon == "new_icon"
    assert float(reloaded.modifier["political_power_gain"]) == 0.5


def test_226_deleted_and_recreated_dynamic_modifier_is_written(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_dynamic_modifier(
        "sample_modifier",
        icon="first_icon",
        modifier={"stability_factor": 0.1},
    )
    assert mod.save(require_changes=True).written_files

    later = Mod(tmp_path)
    later.delete_dynamic_modifier("sample_modifier")
    created = later.create_dynamic_modifier(
        "sample_modifier",
        icon="second_icon",
        modifier={"war_support_factor": 0.2},
    )
    assert created.icon == "second_icon"
    assert created.modifier == {"war_support_factor": 0.2}
    result = later.save()
    assert result.written_files

    text = (tmp_path / "common/dynamic_modifiers/sample_modifier.txt").read_text(encoding="utf-8")
    assert "second_icon" in text
    assert "war_support_factor = 0.2" in text
    assert "first_icon" not in text
    assert "stability_factor" not in text
    assert not parse(text).problems

    reloaded = Mod(tmp_path).get_dynamic_modifier("sample_modifier")
    assert reloaded.icon == "second_icon"
    assert reloaded.modifier == {"war_support_factor": 0.2}


def test_350_delete_then_create_at_default_and_explicit_paths(tmp_path: Path) -> None:
    source = (
        "# kept header comment\n"
        "mod_a = {\n"
        "\ticon = GFX_old\n"
        "\tstability_factor = 0.1\n"
        "}\n"
    )

    root_default = tmp_path / "default"
    path_default = root_default / "common/dynamic_modifiers/mod_a.txt"
    _write(path_default, source)
    mod = Mod(root_default)
    mod.delete_dynamic_modifier("mod_a")
    mod.create_dynamic_modifier("mod_a", icon="GFX_new", modifier={"war_support_factor": 0.2})
    assert mod.get_dynamic_modifier("mod_a").icon == "GFX_new"
    result = mod.save()
    assert path_default in result.written_files
    saved_default = path_default.read_text(encoding="utf-8")
    assert "# kept header comment" in saved_default
    assert not parse(saved_default).problems
    reloaded = Mod(root_default).get_dynamic_modifier("mod_a")
    assert reloaded.icon == "GFX_new"
    assert reloaded.modifier == {"war_support_factor": 0.2}

    root_explicit = tmp_path / "explicit"
    path_explicit = root_explicit / "common/dynamic_modifiers/mod_a.txt"
    _write(path_explicit, source)
    mod2 = Mod(root_explicit)
    mod2.delete_dynamic_modifier("mod_a")
    mod2.create_dynamic_modifier(
        "mod_a",
        icon="GFX_new",
        enable="always = yes",
        path="common/dynamic_modifiers/mod_a.txt",
    )
    result2 = mod2.save()
    assert path_explicit in result2.written_files
    reloaded2 = Mod(root_explicit).get_dynamic_modifier("mod_a")
    assert reloaded2.icon == "GFX_new"
    assert "always = yes" in reloaded2.enable
    assert reloaded2.modifier == {}


def test_delete_create_then_update_dynamic_modifier_does_not_resurrect_old_fields(
    tmp_path: Path,
) -> None:
    path = tmp_path / "common/dynamic_modifiers/mod_a.txt"
    raw = (
        "\ufeff# bom + crlf\r\n"
        "mod_a = {\r\n"
        "\ticon = GFX_old\r\n"
        "\tenable = { has_war = yes }\r\n"
        "\tstability_factor = 0.1\r\n"
        "}\r\n"
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)

    mod = Mod(tmp_path)
    mod.delete_dynamic_modifier("mod_a")
    mod.create_dynamic_modifier("mod_a", icon="GFX_mid", modifier={"war_support_factor": 0.2})
    mod.update_dynamic_modifier("mod_a", icon="GFX_final")
    mod.save(require_changes=True)

    saved_bytes = path.read_bytes()
    assert saved_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in saved_bytes
    assert b"\n" not in saved_bytes.replace(b"\r\n", b"")

    reloaded = Mod(tmp_path).get_dynamic_modifier("mod_a")
    assert reloaded.icon == "GFX_final"
    assert reloaded.enable == ""
    assert reloaded.modifier == {"war_support_factor": 0.2}


def test_direct_serialize_dynamic_modifier_replaces_fresh_and_preserves_empty_loaded(
    tmp_path: Path,
) -> None:
    original = "empty_mod = {}\nother_mod = {\n\ticon = old\n\tstability_factor = 0.1\n}\n"
    path = tmp_path / "mods.txt"
    _write(path, original)

    loaded = load_dynamic_modifiers_file(path)
    assert serialize_dynamic_modifiers_file(loaded, original=original) == original

    fresh_other = DynamicModifier(
        id="other_mod",
        icon="new",
        modifier={"war_support_factor": 0.3},
    )
    rendered = serialize_dynamic_modifiers_file([loaded[0], fresh_other], original=original)
    assert rendered.startswith("empty_mod = {}\n")
    assert "icon = new" in rendered
    assert "war_support_factor = 0.3" in rendered
    assert "stability_factor" not in rendered
    assert not parse(rendered).problems


# ── #135: create_idea docs/code desc contract ──────────────────────────────


def test_135_create_idea_doc_and_code_agree_on_desc(tmp_path: Path) -> None:
    rows = [
        line
        for line in API_DOC.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `create_idea(")
    ]
    assert len(rows) == 1
    row = rows[0]
    assert "source compatibility" not in row
    assert "Does not accept `desc`" in row
    assert "{idea_id}_desc" in row

    mod = Mod(tmp_path)
    with pytest.raises(TypeError, match="desc"):
        mod.create_idea("ABC_spirit", desc="ABC_spirit_desc")  # type: ignore[call-arg]


# ── #157, #271: replace then merge idea modifiers ──────────────────────────


@pytest.mark.parametrize("verify_reload", ["0", "1"])
def test_157_replace_then_merge_idea_modifiers_round_trips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verify_reload: str
) -> None:
    monkeypatch.setenv("HOI4_VERIFY_RELOAD", verify_reload)
    path = tmp_path / "common/ideas/custom.txt"
    _write(
        path,
        "ideas = { country = { spirit = { modifier = { stability_factor = 0.1 } } } }\n",
    )

    mod = Mod(tmp_path)
    mod.update_idea("spirit", modifier={"war_support_factor": 0.2})
    mod.update_idea("spirit", modifier={"political_power_gain": 0.3}, merge_modifier=True)
    expected = {"war_support_factor": 0.2, "political_power_gain": 0.3}
    assert mod.get_idea("spirit").modifier == expected

    mod.save(require_changes=True)
    assert Mod(tmp_path).get_idea("spirit").modifier == expected


def test_271_replace_then_merge_and_ensure_idea_do_not_restore_removed_modifiers(
    tmp_path: Path,
) -> None:
    path = tmp_path / "common/ideas/custom.txt"
    _write(
        path,
        "ideas = { country = { custom_spirit = { modifier = {\n"
        "    stability_factor = 0.1\n"
        "    custom_nested = { future_value = yes }\n"
        "} } } }\n",
    )

    mod = Mod(tmp_path)
    mod.ensure_idea("custom_spirit", modifier={"political_power_gain": 0.2})
    mod.ensure_idea("custom_spirit", modifier={"war_support_factor": 0.3}, merge_modifier=True)
    expected = dict(mod.get_idea("custom_spirit").modifier)
    assert "stability_factor" not in expected
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert "custom_nested = { future_value = yes }" in saved
    assert not parse(saved).problems

    reloaded = Mod(tmp_path).get_idea("custom_spirit").modifier
    assert "stability_factor" not in reloaded
    assert reloaded == expected


def test_idea_modifier_clear_then_merge_and_pure_merge_chains(tmp_path: Path) -> None:
    path = tmp_path / "common/ideas/custom.txt"
    _write(
        path,
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tcleared = { modifier = { stability_factor = 0.1 } }\n"
        "\t\tmerged = { modifier = { stability_factor = 0.1 } }\n"
        "\t}\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    # Clear then merge empty: still removes old modifier block.
    mod.update_idea("cleared", modifier={})
    mod.update_idea("cleared", modifier={}, merge_modifier=True)
    # Two pure merges without a prior replacement: original key survives.
    mod.update_idea("merged", modifier={"war_support_factor": 0.2}, merge_modifier=True)
    mod.update_idea("merged", modifier={"political_power_gain": 0.3}, merge_modifier=True)
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.get_idea("cleared").modifier == {}
    assert reloaded.get_idea("merged").modifier == {
        "stability_factor": 0.1,
        "war_support_factor": 0.2,
        "political_power_gain": 0.3,
    }


# ── #188, #297: default idea path avoids hiding inherited idea files ───────


def test_188_create_idea_default_file_keeps_inherited_idea_file(tmp_path: Path) -> None:
    inherited_ideas = (
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tSTB_keep_me = {\n"
        "\t\t\tmodifier = { stability_factor = 0.1 }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )
    base = tmp_path / "base"
    _write(base / "descriptor.mod", 'name = "base"\n')
    _write(base / "common/ideas/STB_ideas.txt", inherited_ideas)

    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root, base_mod_paths=[base])
    assert "STB_keep_me" in mod.list_ideas(include_vanilla=True)

    created = mod.create_idea("STB_new_spirit")
    assert created.path == root / "common/ideas/STB_mod_ideas.txt"
    mod.save(require_changes=True)

    fresh = Mod(root, base_mod_paths=[base])
    assert "STB_new_spirit" in fresh.list_ideas()
    assert "STB_keep_me" in fresh.list_ideas(include_vanilla=True)
    assert fresh.get_idea("STB_keep_me").id == "STB_keep_me"


def test_297_new_idea_keeps_inherited_sibling_ideas_and_leaves_base_untouched(
    tmp_path: Path,
) -> None:
    inherited_text = (
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tABC_a = { picture = generic_army }\n"
        "\t\tABC_b = { picture = generic_navy }\n"
        "\t}\n"
        "}\n"
    )
    base = tmp_path / "base"
    inherited = base / "common" / "ideas" / "ABC_ideas.txt"
    _write(inherited, inherited_text)

    mod = Mod(tmp_path / "mod", base_mod_paths=[base])
    assert mod.list_ideas(include_vanilla=True) == ["ABC_a", "ABC_b"]

    mod.create_idea("ABC_c", modifier={"stability_factor": 0.1})
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path / "mod", base_mod_paths=[base])
    assert reloaded.list_ideas(include_vanilla=True) == ["ABC_a", "ABC_b", "ABC_c"]
    assert reloaded.get_idea("ABC_c").modifier == {"stability_factor": 0.1}
    assert inherited.read_text(encoding="utf-8") == inherited_text


def test_default_idea_file_handles_game_install_chains_generic_and_staged_overrides(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    _write(
        game / "common/ideas/GER_ideas.txt",
        "ideas = { country = { GER_base = { picture = a } } }\n",
    )
    _write(
        game / "common/ideas/GER_mod_ideas.txt",
        "ideas = { country = { GER_extra = { picture = b } } }\n",
    )
    _write(
        game / "common/ideas/mod_ideas.txt",
        "ideas = { country = { base_generic = { picture = c } } }\n",
    )
    _write(
        game / "common/ideas/FRA_ideas.txt",
        "ideas = { country = { FRA_base = { picture = d } } }\n",
    )

    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root, hoi4_install=game)

    ger_idea = mod.create_idea("GER_new")
    assert ger_idea.path == root / "common/ideas/GER_mod_ideas_2.txt"

    generic_idea = mod.create_idea("my_generic_spirit")
    assert generic_idea.path == root / "common/ideas/mod_ideas_2.txt"

    # Staging an inherited file explicitly allows default ideas to append into it.
    mod.load_inherited_content("common/ideas/FRA_ideas.txt")
    fra_idea = mod.create_idea("FRA_new")
    assert fra_idea.path == root / "common/ideas/FRA_ideas.txt"

    mod.save(require_changes=True)
    reloaded = Mod(root, hoi4_install=game)
    assert set(reloaded.list_ideas(include_vanilla=True)) == {
        "GER_base",
        "GER_extra",
        "GER_new",
        "base_generic",
        "my_generic_spirit",
        "FRA_base",
        "FRA_new",
    }


def test_default_idea_file_uses_primary_name_when_replace_path_hides_inherited(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base"
    _write(base / "common/ideas/STB_ideas.txt", "ideas = { country = { STB_old = { } } }\n")
    root = tmp_path / "mod"
    _write(root / "descriptor.mod", 'name = "m"\nreplace_path = "common/ideas"\n')

    mod = Mod(root, base_mod_paths=[base])
    created = mod.create_idea("STB_new")
    assert created.path == root / "common/ideas/STB_ideas.txt"


# ── #229: high-precision dynamic modifier decimals ─────────────────────────


def test_229_editing_one_dynamic_modifier_value_preserves_other_precision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOI4_VERIFY_RELOAD", "1")
    path = tmp_path / "common/dynamic_modifiers/example.txt"
    source = (
        "example = {\n"
        "    stability_factor = 0.1234567890123456789 # authored precision\n"
        "    consumer_goods_factor = -0.9876543210987654321\n"
        "    war_support_factor = 0.2\n"
        "}\n"
    )
    _write(path, source)

    mod = Mod(tmp_path)
    # Also ensure transaction deepcopy preserves the source float lexeme.
    with mod.transaction():
        trial = dict(mod.get_dynamic_modifier("example").modifier)
        trial["war_support_factor"] = 0.9
        mod.update_dynamic_modifier("example", modifier=trial)
        assert "0.1234567890123456789" in mod.preview()

    values = dict(mod.get_dynamic_modifier("example").modifier)
    values["war_support_factor"] = 0.3
    mod.update_dynamic_modifier("example", modifier=values)
    mod.save(require_changes=True)

    assert path.read_text(encoding="utf-8") == source.replace(
        "war_support_factor = 0.2", "war_support_factor = 0.3"
    )

    # Explicitly overwriting the high-precision key with a plain float writes the new value.
    mod2 = Mod(tmp_path)
    values2 = dict(mod2.get_dynamic_modifier("example").modifier)
    values2["stability_factor"] = 0.12345678901234568
    mod2.update_dynamic_modifier("example", modifier=values2)
    mod2.save(require_changes=True)
    assert "stability_factor = 0.12345678901234568 # authored precision" in path.read_text(
        encoding="utf-8"
    )


# ── #360: deleting a category's last idea preserves settings and comments ──


def test_360_deleting_last_idea_keeps_category_settings_and_comments(tmp_path: Path) -> None:
    path = tmp_path / "common/ideas/designers.txt"
    raw = (
        "\ufeffideas = {\r\n"
        "\tindustrial_concern = {\r\n"
        "\t\t# Category configuration must survive individual idea edits.\r\n"
        "\t\tdesigner = yes\r\n"
        "\t\told_designer = { picture = generic }\r\n"
        "\t}\r\n"
        "\tcountry = { other_spirit = { picture = generic } }\r\n"
        "}\r\n"
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)

    mod = Mod(tmp_path)
    mod.delete_idea("old_designer")
    mod.save(require_changes=True)

    saved_bytes = path.read_bytes()
    assert saved_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in saved_bytes
    saved = path.read_text(encoding="utf-8-sig")
    assert "old_designer" not in saved
    assert "other_spirit" in saved
    assert "designer = yes" in saved
    assert "# Category configuration must survive individual idea edits." in saved
    assert not parse(saved).problems


def test_360_deleting_last_idea_keeps_comment_only_category_and_drops_truly_empty(
    tmp_path: Path,
) -> None:
    path = tmp_path / "common/ideas/cats.txt"
    _write(
        path,
        "ideas = {\n"
        "\tcommented_cat = {\n"
        "\t\t# Keep this note.\n"
        "\t\tremove_a = { picture = generic }\n"
        "\t}\n"
        "\tplain_cat = {\n"
        "\t\tremove_b = { picture = generic }\n"
        "\t}\n"
        "\tcountry = {\n"
        "\t\tkeep_c = { picture = generic }\n"
        "\t}\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    mod.delete_idea("remove_a")
    mod.delete_idea("remove_b")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert "commented_cat = {" in saved
    assert "# Keep this note." in saved
    assert "plain_cat" not in saved
    assert "keep_c" in saved
    assert not parse(saved).problems


# ── #375: moving an idea preserves statement indentation ───────────────────


MOVED_SOURCE = """ideas = {
	country = {
		ABC_spirit = {
			picture = generic_political_support # picture comment
			modifier = {
				stability_factor = 0.1 # stability comment
			}
			future_block = { a = b }
			future_scalar = FUTURE_VALUE # future comment
		}
		ABC_other = { picture = x }
	}
}
"""

MOVED_STATEMENTS = (
    "picture = generic_political_support # picture comment",
    "modifier = {",
    "stability_factor = 0.1 # stability comment",
    "}",
    "future_block = { a = b }",
    "future_scalar = FUTURE_VALUE # future comment",
)


def _indent_of(text: str, fragment: str) -> int:
    for line in text.splitlines():
        if fragment in line:
            return len(line) - len(line.lstrip("\t"))
    raise AssertionError(f"{fragment!r} is not in the text:\n{text}")


def test_375_moving_an_idea_keeps_the_indentation_of_its_statements(tmp_path: Path) -> None:
    path = tmp_path / "common/ideas/ABC_ideas.txt"
    _write(path, MOVED_SOURCE)

    mod = Mod(tmp_path)
    mod.update_idea("ABC_spirit", path="common/ideas/ABC_moved.txt")
    mod.save(require_changes=True)

    moved = (tmp_path / "common/ideas/ABC_moved.txt").read_text(encoding="utf-8")
    for fragment in MOVED_STATEMENTS:
        assert _indent_of(moved, fragment) == _indent_of(MOVED_SOURCE, fragment), moved

    assert "future_block = { a = b }" in moved
    assert "future_scalar = FUTURE_VALUE # future comment" in moved
    assert not parse(moved).problems

    reloaded = Mod(tmp_path)
    idea = reloaded.get_idea("ABC_spirit")
    assert idea.category == "country"
    assert idea.modifier == {"stability_factor": 0.1}


def test_375_moving_into_existing_file_and_inline_opening_statement(tmp_path: Path) -> None:
    source = (
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tABC_inline = { picture = generic_political_support\n"
        "\t\t\tmodifier = {\n"
        "\t\t\t\tstability_factor = 0.1\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )
    target = (
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tABC_existing = {\n"
        "\t\t\tpicture = generic\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )
    _write(tmp_path / "common/ideas/source.txt", source)
    _write(tmp_path / "common/ideas/target.txt", target)

    mod = Mod(tmp_path)
    mod.update_idea("ABC_inline", path="common/ideas/target.txt")
    mod.save(require_changes=True)

    moved = (tmp_path / "common/ideas/target.txt").read_text(encoding="utf-8")
    assert _indent_of(moved, "ABC_inline = {") == 2
    assert _indent_of(moved, "picture = generic_political_support") == 3
    assert _indent_of(moved, "modifier = {") == 3
    assert _indent_of(moved, "stability_factor = 0.1") == 4
    assert not parse(moved).problems


# ── #338: create_idea / ensure_idea / create_dynamic_modifier reject None ──


@pytest.mark.parametrize(
    ("method", "field", "call"),
    [
        (
            "create_idea",
            "icon",
            lambda mod: mod.create_idea("zz_i10", icon=None),  # type: ignore[arg-type]
        ),
        (
            "create_idea",
            "category",
            lambda mod: mod.create_idea("zz_i11", category=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_idea",
            "icon",
            lambda mod: mod.ensure_idea("zz_i12", icon=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_idea",
            "category",
            lambda mod: mod.ensure_idea("zz_i13", category=None),  # type: ignore[arg-type]
        ),
        (
            "create_dynamic_modifier",
            "icon",
            lambda mod: mod.create_dynamic_modifier("zz_dm1", icon=None),  # type: ignore[arg-type]
        ),
        (
            "create_dynamic_modifier",
            "enable",
            lambda mod: mod.create_dynamic_modifier("zz_dm2", enable=None),  # type: ignore[arg-type]
        ),
        (
            "create_dynamic_modifier",
            "remove_trigger",
            lambda mod: mod.create_dynamic_modifier("zz_dm3", remove_trigger=None),  # type: ignore[arg-type]
        ),
    ],
)
def test_338_idea_and_dynamic_modifier_creators_reject_none_before_mutation(
    tmp_path: Path, method: str, field: str, call
) -> None:
    mod = Mod(tmp_path)
    with pytest.raises(TypeError, match=rf"{method}\(\): {field} cannot be None"):
        call(mod)
    assert mod.preview() == ""
    assert mod.list_ideas() == []
    assert mod.list_dynamic_modifiers() == []


def test_338_idea_and_dynamic_modifier_creators_allow_nullable_and_unset_defaults(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    idea = mod.create_idea("zz_ok", modifier=None, removal_cost=None, path=None)
    assert idea.modifier == {}
    assert idea.removal_cost is None
    ensured = mod.ensure_idea("zz_ok2", modifier=None, removal_cost=None, path=None)
    assert ensured.modifier == {}
    dm = mod.create_dynamic_modifier(
        "zz_dm_ok", modifier=None, attacker_modifier=None, path=None
    )
    assert dm.modifier == {}
    assert dm.attacker_modifier is None
    mod.save(require_changes=True)
