"""Regression tests for decisions subsystem issues.

Covers: #104, #131, #151, #162, #250, #270, #285, #290, #300, #334, #338, #369, #377, #401, #405.
"""

from __future__ import annotations

import warnings
from dataclasses import replace
from pathlib import Path

import pytest

from hoi4 import AlreadyExistsError, Mod, NotFoundError, ReadOnlyError
from hoi4.decisions import (
    load_decision_categories_file,
    load_decisions_file,
    serialize_decision,
    serialize_decision_categories_file,
    serialize_decisions_file,
)
from hoi4.types import Decision


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _save_quietly(mod: Mod) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mod.save()


# ── Issue #104: create_decision refuses inherited decision IDs ───────────────


def _game_with_decision(tmp_path: Path) -> Path:
    game = tmp_path / "game"
    _write(
        game,
        "common/decisions/categories/00_categories.txt",
        "game_category = {\n\ticon = generic_political_actions\n}\n",
    )
    _write(
        game,
        "common/decisions/00_decisions.txt",
        "game_category = {\n"
        "\tgame_decision = {\n"
        "\t\ticon = generic_political_actions\n"
        "\t\tcost = 5\n"
        "\t}\n"
        "}\n",
    )
    return game


def test_create_decision_refuses_inherited_id_without_staging(tmp_path: Path) -> None:
    game = _game_with_decision(tmp_path)
    mod = Mod(tmp_path / "mod", hoi4_install=game)
    assert mod.get_decision("game_decision").cost == 5

    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.create_decision("game_category", "game_decision", cost=10)
    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.create_decision("game_category", "game_decision", cost=10, overwrite=True)

    assert mod.list_decisions(include_vanilla=False) == []
    assert mod.list_decision_categories(include_vanilla=False) == []
    assert mod.preview() == ""
    assert Mod(mod.mod_root, hoi4_install=game).get_decision("game_decision").cost == 5

    # After staging the inherited file, overwrite=True replaces it in place.
    mod.load_inherited_content("common/decisions/00_decisions.txt")
    replaced = mod.create_decision("game_category", "game_decision", cost=10, overwrite=True)
    assert replaced.cost == 10
    mod.save(require_changes=True)
    assert Mod(mod.mod_root, hoi4_install=game).get_decision("game_decision").cost == 10


def test_decision_wrappers_refuse_inherited_id_before_staging(tmp_path: Path) -> None:
    game = _game_with_decision(tmp_path)
    mod = Mod(tmp_path / "mod", hoi4_install=game)

    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.create_mission(
            "game_category",
            "game_decision",
            days_mission_timeout=30,
            loc_name="Should Not Stage",
        )
    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.create_targeted_decision(
            "game_category",
            "game_decision",
            targets=["GER"],
            loc_name="Should Not Stage",
        )
    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.create_recovery_decision(
            "brand_new_category",
            "game_decision",
            effect="add_political_power = 10",
            loc_name="Should Not Stage",
        )
    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.create_decision_chain(
            "brand_new_category",
            [{"id": "game_decision", "loc_name": "Should Not Stage"}],
            overwrite=True,
        )

    assert mod.list_decisions(include_vanilla=False) == []
    assert mod.list_decision_categories(include_vanilla=False) == []
    assert mod.get_loc("game_decision", default=None) is None
    assert mod.preview() == ""


# ── Issues #131 & #401: definition-only categories preserve created decisions ─


def test_create_decision_in_definition_only_mod_category_round_trips(tmp_path: Path) -> None:
    _write(tmp_path, "descriptor.mod", 'name = "test"\n')
    cat_source = "my_cat = {\n\ticon = GFX_decision_category_generic\n}\n"
    cat_path = _write(tmp_path, "common/decisions/categories/mod_decision_categories.txt", cat_source)

    mod = Mod(tmp_path)
    created = mod.create_decision(
        "my_cat", "my_dec", cost=25, complete_effect="add_political_power = 50"
    )
    assert created.path == (tmp_path / "common/decisions/mod_decisions.txt").resolve()
    assert "my_dec" in mod.preview()
    assert "mod_decision_categories.txt" not in mod.preview()

    result = mod.save(require_changes=True)
    assert result.written_files == [(tmp_path / "common/decisions/mod_decisions.txt").resolve()]
    assert cat_path.read_text(encoding="utf-8") == cat_source

    reloaded = Mod(tmp_path)
    assert reloaded.list_decisions() == ["my_dec"]
    decision = reloaded.get_decision("my_dec")
    assert decision.category == "my_cat"
    assert decision.cost == 25


def test_create_decision_after_loading_inherited_category_definition_round_trips(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    _write(
        game,
        "common/decisions/categories/game_categories.txt",
        "cat = { icon = game_icon allowed = { always = yes } }\n",
    )
    _write(game, "common/decisions/game_decisions.txt", "cat = { game_decision = { cost = 10 } }\n")
    root = tmp_path / "mod"
    root.mkdir()

    mod = Mod(root, hoi4_install=game)
    mod.load_inherited_content("common/decisions/categories/game_categories.txt")
    mod.create_decision("cat", "my_decision", cost=1)

    assert mod.get_decision("my_decision").cost == 1
    preview = mod.preview()
    assert "my_decision" in preview
    assert "common/decisions/categories/" not in preview

    mod.save(require_changes=True)
    assert not (root / "common/decisions/categories").exists()

    fresh = Mod(root, hoi4_install=game)
    assert fresh.get_decision("my_decision").cost == 1
    assert fresh.get_decision_category("cat").icon == "game_icon"


def test_create_decision_in_mod_definition_only_category_with_game_decisions(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    _write(game, "common/decisions/game_decisions.txt", "cat = { game_decision = { cost = 10 } }\n")
    root = tmp_path / "mod"
    _write(root, "common/decisions/categories/mine.txt", "cat = { icon = my_icon }\n")

    mod = Mod(root, hoi4_install=game)
    mod.create_decision("cat", "my_decision", cost=1)
    assert "my_decision" in mod.preview()

    mod.save(require_changes=True)

    fresh = Mod(root, hoi4_install=game)
    assert fresh.get_decision("my_decision").cost == 1
    assert fresh.get_decision_category("cat").icon == "my_icon"


# ── Issues #151, #250 & #405: updating an extended inherited category ────────


def test_updating_newly_extended_inherited_category_before_save_persists(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "common/decisions/categories/c.txt",
        "cat = {\n\ticon = game_icon\n\tpriority = 5\n\tallowed = { always = yes }\n}\n",
    )
    _write(game, "common/decisions/g.txt", "cat = { game_decision = { cost = 10 } }\n")

    mod = Mod(root, hoi4_install=game)
    mod.create_decision("cat", "mine", cost=1)
    assert mod.get_decision_category("cat", include_vanilla=False).definition_path is None

    updated = mod.update_decision_category("cat", icon="my_icon")
    assert updated.icon == "my_icon"
    assert updated.definition_path is not None

    preview = mod.preview()
    assert "common/decisions/categories/" in preview
    assert "my_icon" in preview

    result = mod.save(require_changes=True)
    assert result.written_files

    categories_dir = root / "common/decisions/categories"
    assert categories_dir.is_dir()
    files = list(categories_dir.glob("*.txt"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "icon = my_icon" in text and "game_icon" not in text
    assert "priority = 5" in text and "always = yes" in text

    reloaded = Mod(root, hoi4_install=game)
    category = reloaded.get_decision_category("cat", include_vanilla=True)
    assert category.icon == "my_icon"
    assert "always = yes" in category.allowed
    assert "priority = 5" in (category.definition_raw_block or "")
    assert reloaded.list_decisions() == ["mine"]


def test_ensure_and_chain_on_extended_inherited_category_persist_without_shadowing(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    # Game already has mod_decision_categories.txt, so derived name must avoid shadowing it.
    _write(
        game,
        "common/decisions/categories/mod_decision_categories.txt",
        "cat = {\n\ticon = game_icon\n\tpriority = 7\n\tallowed = { tag = GER }\n}\n",
    )
    _write(game, "common/decisions/g.txt", "cat = { game_decision = { cost = 10 } }\n")

    mod = Mod(root, hoi4_install=game)
    mod.create_decision("cat", "mine", cost=1)
    mod.create_decision_chain("cat", ["step_one"], category_icon="chain_icon")
    mod.save(require_changes=True)

    categories_dir = root / "common/decisions/categories"
    names = [p.name for p in categories_dir.glob("*.txt")]
    assert names == ["mod_decision_categories_mod.txt"]
    text = (categories_dir / "mod_decision_categories_mod.txt").read_text(encoding="utf-8")
    assert "icon = chain_icon" in text
    assert "priority = 7" in text
    assert "tag = GER" in text

    reloaded = Mod(root, hoi4_install=game)
    assert reloaded.get_decision_category("cat").icon == "chain_icon"
    assert reloaded.list_decisions() == ["mine", "step_one"]


def test_update_extended_inherited_category_after_decision_move_keeps_inherited_keys(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "common/decisions/categories/c.txt",
        "cat = {\n\ticon = game_icon\n\tpriority = 9\n\tallowed = { always = yes }\n}\n",
    )
    mod = Mod(root, hoi4_install=game)
    mod.create_decision("cat", "d1", cost=1)
    mod.create_decision("cat", "d2", cost=2, path="common/decisions/moved.txt")
    mod.update_decision_category("cat", icon="new_icon")
    mod.save(require_changes=True)

    reloaded = Mod(root, hoi4_install=game)
    cat = reloaded.get_decision_category("cat")
    assert cat.icon == "new_icon"
    assert "priority = 9" in (cat.definition_raw_block or "")
    assert "always = yes" in cat.allowed


# ── Issue #162: create_targeted_decision rejects blank target strings ────────


@pytest.mark.parametrize(
    "kwargs",
    [
        {"targets": "   "},
        {"targets": ""},
        {"targets": ()},
        {"target_array": "   "},
        {"target_trigger": "   "},
        {"state_target": False},
    ],
)
def test_create_targeted_decision_rejects_blank_targeting_fields(
    tmp_path: Path, kwargs: dict[str, object]
) -> None:
    mod = Mod(tmp_path)
    mod.create_decision_category("TST_cat")
    before = mod.preview()

    with pytest.raises(ValueError, match="target_trigger, targets, target_array"):
        mod.create_targeted_decision("TST_cat", "TST_blank", **kwargs)  # type: ignore[arg-type]

    assert mod.get_decision("TST_blank", include_vanilla=False, default=None) is None
    assert mod.preview() == before


def test_create_targeted_decision_still_rejects_invalid_target_items(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_decision_category("TST_cat")

    with pytest.raises(ValueError, match="Invalid decision target"):
        mod.create_targeted_decision("TST_cat", "TST_bad_item", targets=[" "])

    assert mod.get_decision("TST_bad_item", include_vanilla=False, default=None) is None

    # Valid trigger with empty/whitespace targets still works.
    decision = mod.create_targeted_decision(
        "TST_cat",
        "TST_trigger_only",
        targets="   ",
        target_trigger="FROM = { exists = yes }",
    )
    assert decision.targets == []
    assert decision.target_trigger == "FROM = { exists = yes }"


# ── Issues #270 & #369: no-op update_decision_category changes nothing ───────


LEGACY_INLINE = """legacy_category = {
\ticon = generic_research
\tallowed = {
\t\talways = yes
\t}
\tlegacy_decision = {
\t\tcost = 5
\t}
}
"""


def test_noop_update_decision_category_does_not_rewrite_legacy_inline_file(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, "common/decisions/legacy_decisions.txt", LEGACY_INLINE)
    mod = Mod(tmp_path)

    mod.update_decision_category("legacy_category")
    assert mod.preview() == ""

    category = mod.get_decision_category("legacy_category")
    mod.update_decision_category(
        "legacy_category",
        icon=category.icon,
        allowed=category.allowed,
        visible=category.visible,
    )
    assert mod.preview() == ""

    mod.update_decision_category(
        "legacy_category",
        path="common/decisions/legacy_decisions.txt",
    )
    assert mod.preview() == ""

    mod.ensure_decision_category(
        "legacy_category",
        icon=category.icon,
        allowed=category.allowed,
        visible=category.visible,
    )
    assert mod.preview() == ""

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        result = mod.save()
    assert result.no_changes
    assert path.read_text(encoding="utf-8") == LEGACY_INLINE
    assert not (tmp_path / "common/decisions/categories").exists()


def test_noop_update_on_extended_inherited_category_writes_no_definition(tmp_path: Path) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "common/decisions/categories/c.txt",
        "cat = {\n\ticon = game_icon\n\tallowed = { always = yes }\n}\n",
    )
    mod = Mod(root, hoi4_install=game)
    mod.create_decision("cat", "mine", cost=1)
    cat = mod.get_decision_category("cat")

    mod.update_decision_category("cat", icon=cat.icon, allowed=cat.allowed, visible=cat.visible)
    assert mod.get_decision_category("cat").definition_path is None
    assert "common/decisions/categories/" not in mod.preview()


# ── Issue #285: create_decision_chain clear_flags accepts a single string ────


def test_decision_chain_clear_flags_string_is_one_flag_not_characters(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_decision_category("chain_cat")

    decisions = mod.create_decision_chain(
        "chain_cat",
        [{"id": "chain_step", "clear_flags": "OLD_REVOLT_FLAG"}],
        category_icon="GFX_decision_cat_generic",
    )
    effect = decisions[0].complete_effect
    assert "clr_country_flag = OLD_REVOLT_FLAG" in effect
    for character in set("OLD_REVOLT_FLAG"):
        assert f"clr_country_flag = {character}\n" not in effect
        assert not effect.rstrip().endswith(f"clr_country_flag = {character}")


def test_decision_chain_clear_flags_validation_and_edge_cases(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_decision_category("chain_cat")
    before = mod.preview()

    with pytest.raises(ValueError, match="clear_flags"):
        mod.create_decision_chain("chain_cat", [{"id": "s1", "clear_flags": "   "}])
    with pytest.raises(ValueError, match="clear_flags"):
        mod.create_decision_chain("chain_cat", [{"id": "s1", "clear_flags": ["VALID", ""]}])
    with pytest.raises(TypeError, match="clear_flags"):
        mod.create_decision_chain("chain_cat", [{"id": "s1", "clear_flags": 42}])
    with pytest.raises(TypeError, match="clear_flags"):
        mod.create_decision_chain("chain_cat", [{"id": "s1", "clear_flags": b"OLD_FLAG"}])
    with pytest.raises(TypeError, match="clear_flags"):
        mod.create_decision_chain("chain_cat", [{"id": "s1", "clear_flags": [123]}])

    assert mod.list_decisions() == []
    assert mod.preview() == before

    # Empty string and sequence of strings both work.
    decisions = mod.create_decision_chain(
        "chain_cat",
        [
            {"id": "step_empty", "clear_flags": ""},
            {"id": "step_quoted", "clear_flags": "flag with space"},
            {"id": "step_list", "clear_flags": ("FLAG_A", "FLAG_B")},
        ],
    )
    assert "clr_country_flag" not in decisions[0].complete_effect
    assert 'clr_country_flag = "flag with space"' in decisions[1].complete_effect
    assert "clr_country_flag = FLAG_A" in decisions[2].complete_effect
    assert "clr_country_flag = FLAG_B" in decisions[2].complete_effect


# ── Issue #300: update_decision_category(decisions=...) syncs _decisions ─────


def test_replacing_category_decisions_reconciles_registry_and_subsequent_edits(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "common/decisions/mod_decisions.txt",
        "my_cat = {\n\told_decision = {\n\t\tcost = 10\n\t}\n}\n",
    )
    mod = Mod(tmp_path)
    assert mod.list_decisions() == ["old_decision"]

    replacement = Decision(id="new_decision", category="my_cat", cost=5)
    mod.update_decision_category("my_cat", decisions=[replacement])

    assert "new_decision" in mod.preview()
    assert "common/decisions/categories/" not in mod.preview()
    assert mod.list_decisions() == ["new_decision"]
    assert mod.get_decision("new_decision", default=None) is not None
    assert mod.get_decision("old_decision", default=None) is None

    with pytest.raises(NotFoundError):
        mod.update_decision("old_decision", icon="generic_industry")

    mod.update_decision("new_decision", cost=20, icon="generic_industry")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.list_decisions() == ["new_decision"]
    saved = reloaded.get_decision("new_decision")
    assert saved.cost == 20
    assert saved.icon == "generic_industry"


def test_replacing_category_decisions_validates_atomically_and_handles_copies(
    tmp_path: Path,
) -> None:
    game = _game_with_decision(tmp_path)
    root = tmp_path / "mod"
    _write(
        root,
        "common/decisions/mod_decisions.txt",
        "cat_a = {\n\tdec_a = {\n\t\tcost = 10\n\t}\n}\n"
        "cat_b = {\n\tdec_b = {\n\t\tcost = 20\n\t}\n}\n",
    )
    mod = Mod(root, hoi4_install=game)

    # Duplicate ID in list, conflict with another category, and inherited ID all fail atomically.
    with pytest.raises(AlreadyExistsError):
        mod.update_decision_category(
            "cat_a",
            decisions=[Decision(id="dup_d"), Decision(id="dup_d")],
        )
    with pytest.raises(AlreadyExistsError):
        mod.update_decision_category("cat_a", decisions=[Decision(id="dec_b")])
    with pytest.raises(ReadOnlyError):
        mod.update_decision_category("cat_a", decisions=[Decision(id="game_decision")])

    assert mod.list_decisions() == ["dec_a", "dec_b"]
    assert mod.preview() == ""

    # No-op replacement with current decision list changes nothing.
    current = mod.get_decision("dec_a")
    mod.update_decision_category("cat_a", decisions=[current])
    assert mod.preview() == ""

    # Replacing with a modified dataclass copy updates the serialized cost.
    mod.update_decision_category("cat_a", decisions=[replace(current, cost=35)])
    mod.save(require_changes=True)
    assert Mod(root, hoi4_install=game).get_decision("dec_a").cost == 35


def test_replacing_decisions_on_definition_only_category_writes_decisions_file(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "common/decisions/categories/cats.txt", "cat_only = { icon = x }\n")
    mod = Mod(tmp_path)
    mod.update_decision_category("cat_only", decisions=[Decision(id="added_dec", cost=7)])
    assert mod.list_decisions() == ["added_dec"]
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.list_decisions() == ["added_dec"]
    assert reloaded.get_decision("added_dec").cost == 7


# ── Issue #334: create_decision then delete_decision cancels cleanly ─────────


def test_create_then_delete_decision_leaves_inherited_file_alone(tmp_path: Path) -> None:
    game, mod_root = tmp_path / "game", tmp_path / "mod"
    mod_root.mkdir()
    _write(game, "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(game, "common/countries/Germany.txt", "color = { 1 2 3 }\n")
    _write(game, "history/countries/GER - Germany.txt", "capital = 1\n")
    _write(
        game,
        "common/decisions/categories/00_categories.txt",
        "cat_one = {\n\ticon = GFX_decision_cat_generic\n\tallowed = { always = yes }\n}\n",
    )
    _write(
        game,
        "common/decisions/germany_decisions.txt",
        "cat_one = {\n"
        "\tgermany_one = {\n"
        "\t\ticon = GFX_decision_generic\n"
        "\t\tcost = 10\n"
        "\t\tavailable = { always = yes }\n"
        "\t\tcomplete_effect = { add_political_power = 1 }\n"
        "\t}\n"
        "}\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.create_decision(
        "cat_one",
        "new_decision",
        path="common/decisions/germany_decisions.txt",
    )
    assert mod.get_decision("germany_one", default=None) is None

    mod.delete_decision("new_decision")

    assert mod.preview() == ""
    assert mod.preview_summary() == "No semantic changes detected"
    assert mod.get_decision("germany_one", default=None) is not None
    assert mod.list_decisions(include_vanilla=True) == ["germany_one"]

    result = mod.save(require_changes=False)
    assert result.no_changes
    assert not (mod_root / "common" / "decisions" / "germany_decisions.txt").exists()

    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.list_decisions(include_vanilla=True) == ["germany_one"]
    assert reloaded.get_decision("germany_one", default=None) is not None


def test_create_then_delete_in_definition_only_and_sibling_file_cancels(tmp_path: Path) -> None:
    game, mod_root = tmp_path / "game", tmp_path / "mod"
    _write(
        game,
        "common/decisions/categories/00_categories.txt",
        "cat_one = { icon = generic }\n",
    )
    existing_source = "other_cat = {\n\tother_dec = {\n\t\tcost = 5\n\t}\n}\n"
    existing_file = _write(mod_root, "common/decisions/mod_decisions.txt", existing_source)
    _write(mod_root, "common/decisions/categories/mine.txt", "def_only = { icon = x }\n")

    mod = Mod(mod_root, hoi4_install=game)
    mod.create_decision("cat_one", "temp_one")
    mod.delete_decision("temp_one")
    assert mod.preview() == ""

    mod.create_decision("def_only", "temp_two")
    mod.delete_decision("temp_two")
    assert mod.preview() == ""
    assert "def_only" in mod.list_decision_categories()

    _save_quietly(mod)
    assert existing_file.read_text(encoding="utf-8") == existing_source


def test_empty_original_category_block_and_overwrite_reassignment_edge_cases(
    tmp_path: Path,
) -> None:
    game, mod_root = tmp_path / "game", tmp_path / "mod"
    _write(
        game,
        "common/decisions/categories/00_categories.txt",
        "cat_one = { icon = generic }\ncat_two = { icon = generic }\n",
    )
    _write(
        game,
        "common/decisions/germany_decisions.txt",
        "cat_one = { germany_one = { cost = 10 } }\n",
    )
    empty_block_file = _write(
        mod_root,
        "common/decisions/existing_empty.txt",
        "empty_cat = {\n}\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    # A pre-existing empty block on disk is kept even after creating and deleting a decision.
    mod.create_decision("empty_cat", "tmp_dec", cost=1)
    mod.delete_decision("tmp_dec")
    assert "empty_cat" in mod.list_decision_categories()
    assert empty_block_file.read_text(encoding="utf-8") == "empty_cat = {\n}\n"

    # Moving the sole decision out of an ephemeral extended category via overwrite=True
    # prunes the ephemeral category so the game file stays unshadowed.
    mod.create_decision("cat_one", "movable_dec", path="common/decisions/germany_decisions.txt")
    mod.create_decision(
        "cat_two", "movable_dec", cost=5, path="common/decisions/cat_two.txt", overwrite=True
    )
    assert "germany_decisions.txt" not in mod.preview()
    mod.save(require_changes=True)
    assert not (mod_root / "common/decisions/germany_decisions.txt").exists()

    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.get_decision("germany_one", default=None) is not None
    assert reloaded.get_decision("movable_dec").category == "cat_two"

    # Moving path= and replacing decisions= in one update_decision_category() call.
    reloaded.update_decision_category(
        "cat_two",
        path="common/decisions/cat_two_moved.txt",
        category_path="common/decisions/categories/cat_two_custom.txt",
        decisions=[Decision(id="moved_dec", cost=12)],
    )
    reloaded.save(require_changes=True)
    final = Mod(mod_root, hoi4_install=game)
    assert final.list_decisions() == ["moved_dec"]
    assert final.get_decision("moved_dec").path == (
        mod_root / "common/decisions/cat_two_moved.txt"
    ).resolve()
    assert final.get_decision_category("cat_two").definition_path == (
        mod_root / "common/decisions/categories/cat_two_custom.txt"
    ).resolve()


# ── Issue #377: decision content paths inside common/decisions/categories ────


@pytest.mark.parametrize(
    "bad_path",
    [
        "common/decisions/categories/bad.txt",
        "common/decisions/categories/sub/bad.txt",
    ],
)
def test_decision_content_path_in_categories_dir_is_rejected_for_existing_category(
    tmp_path: Path, bad_path: str
) -> None:
    mod_root = tmp_path / "mod"
    mod = Mod(mod_root)
    mod.create_decision_category("mod_cat")
    before = mod.preview()

    with pytest.raises(ValueError, match="categories"):
        mod.create_decision_category(
            "bad_cat",
            path=bad_path,
            category_path="common/decisions/categories/bad_cat.txt",
        )
    assert mod.get_decision_category("bad_cat", default=None) is None

    with pytest.raises(ValueError, match="categories"):
        mod.create_decision("mod_cat", "mod_dec", path=bad_path)
    assert mod.get_decision("mod_dec", default=None) is None

    with pytest.raises(ValueError, match="categories"):
        mod.create_mission(
            "mod_cat",
            "mod_mission",
            days_mission_timeout=30,
            loc_name="Mission",
            path=bad_path,
        )
    assert mod.get_decision("mod_mission", default=None) is None
    assert mod.get_loc("mod_mission", default=None) is None

    with pytest.raises(ValueError, match="categories"):
        mod.create_targeted_decision(
            "mod_cat",
            "mod_targeted",
            targets=["GER"],
            loc_name="Targeted",
            path=bad_path,
        )
    assert mod.get_decision("mod_targeted", default=None) is None
    assert mod.get_loc("mod_targeted", default=None) is None

    with pytest.raises(ValueError, match="categories"):
        mod.create_recovery_decision(
            "mod_cat",
            "mod_recovery",
            effect="add_political_power = 10",
            loc_name="Recovery",
            path=bad_path,
        )
    assert mod.get_decision("mod_recovery", default=None) is None
    assert mod.get_loc("mod_recovery", default=None) is None

    with pytest.raises(ValueError, match="categories"):
        mod.create_decision_chain(
            "mod_cat",
            [{"id": "mod_step_1", "loc_name": "Step 1"}],
            path=bad_path,
        )
    assert mod.get_decision("mod_step_1", default=None) is None
    assert mod.get_loc("mod_step_1", default=None) is None

    with pytest.raises(ValueError, match="categories"):
        mod.update_decision_category("mod_cat", path=bad_path)

    assert mod.preview() == before


@pytest.mark.parametrize(
    "bad_path",
    [
        "common/decisions/categories/van_dec.txt",
        "common/decisions/categories/sub/van_dec.txt",
    ],
)
def test_decision_content_path_in_categories_dir_is_rejected_for_inherited_category(
    tmp_path: Path, bad_path: str
) -> None:
    game_root = tmp_path / "game"
    _write(game_root, "common/decisions/categories/00_categories.txt", "van_cat = {\n\ticon = generic\n}\n")

    mod_root = tmp_path / "mod"
    mod = Mod(mod_root, hoi4_install=game_root)

    with pytest.raises(ValueError, match="categories"):
        mod.create_decision("van_cat", "van_dec", path=bad_path)
    assert mod.get_decision("van_dec", default=None) is None
    assert mod.preview() == ""

    with pytest.raises(ValueError, match="categories"):
        mod.create_decision_chain(
            "van_cat",
            [{"id": "van_step_1", "loc_name": "Step 1"}],
            path=bad_path,
        )
    assert mod.get_decision("van_step_1", default=None) is None
    assert mod.get_loc("van_step_1", default=None) is None
    assert mod.preview() == ""

    with pytest.raises(ValueError, match="categories"):
        mod.create_recovery_decision(
            "new_recovery_cat",
            "van_rec",
            effect="add_political_power = 10",
            path=bad_path,
        )
    assert mod.get_decision("van_rec", default=None) is None
    assert mod.get_decision_category("new_recovery_cat", default=None) is None
    assert mod.preview() == ""


# ── Issue #290: serializing/moving loaded decisions keeps single-level indent ──


def test_290_serialize_loaded_decision_and_category_do_not_double_indent(
    tmp_path: Path,
) -> None:
    dec_path = _write(
        tmp_path,
        "common/decisions/a.txt",
        "my_cat = {\n"
        "\tmy_dec = {\n"
        "\t\ticon = generic\n"
        "\t\tcomplete_effect = {\n"
        "\t\t\tadd_pp = 1\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    loaded_categories = load_decisions_file(dec_path)
    dec_lines = serialize_decision(loaded_categories[0].decisions[0]).splitlines()
    assert dec_lines == [
        "\tmy_dec = {",
        "\t\ticon = generic",
        "\t\tcomplete_effect = {",
        "\t\t\tadd_pp = 1",
        "\t\t}",
        "\t}",
    ]

    rendered_file = serialize_decisions_file(loaded_categories).splitlines()
    assert "\tmy_dec = {" in rendered_file
    assert "\t\ticon = generic" in rendered_file
    assert "\t\tcomplete_effect = {" in rendered_file
    assert "\t\t\tadd_pp = 1" in rendered_file
    assert all(line == line.rstrip(" \t") for line in rendered_file)

    cat_def_path = _write(
        tmp_path,
        "common/decisions/categories/a.txt",
        "my_cat = {\n"
        "\ticon = generic\n"
        "\tvisible = {\n"
        "\t\talways = yes\n"
        "\t}\n"
        "}\n",
    )
    cat_def_lines = serialize_decision_categories_file(
        load_decision_categories_file(cat_def_path)
    ).splitlines()
    assert cat_def_lines == [
        "my_cat = {",
        "\ticon = generic",
        "\tvisible = {",
        "\t\talways = yes",
        "\t}",
        "}",
    ]


def test_290_moving_loaded_decision_category_preserves_indentation(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "common/decisions/a.txt",
        "my_cat = {\n"
        "\tmy_dec = {\n"
        "\t\ticon = generic\n"
        "\t\tcomplete_effect = {\n"
        "\t\t\tadd_pp = 1\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.update_decision_category("my_cat", path="common/decisions/b.txt")
    mod.save(require_changes=True)

    saved_lines = (tmp_path / "common/decisions/b.txt").read_text(encoding="utf-8").splitlines()
    assert "\tmy_dec = {" in saved_lines
    assert "\t\ticon = generic" in saved_lines
    assert "\t\tcomplete_effect = {" in saved_lines
    assert "\t\t\tadd_pp = 1" in saved_lines
    assert all(line == line.rstrip(" \t") for line in saved_lines)


# ── Issue #338: decision creators and ensure_* reject None on non-nullable fields ──


@pytest.mark.parametrize(
    ("method", "field", "call"),
    [
        (
            "create_decision_category",
            "icon",
            lambda mod: mod.create_decision_category("zz_c10", icon=None),  # type: ignore[arg-type]
        ),
        (
            "create_decision_category",
            "allowed",
            lambda mod: mod.create_decision_category("zz_c11", allowed=None),  # type: ignore[arg-type]
        ),
        (
            "create_decision_category",
            "visible",
            lambda mod: mod.create_decision_category("zz_c12", visible=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_decision_category",
            "icon",
            lambda mod: mod.ensure_decision_category("zz_c13", icon=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_decision_category",
            "visible",
            lambda mod: mod.ensure_decision_category("zz_c14", visible=None),  # type: ignore[arg-type]
        ),
        (
            "create_decision",
            "icon",
            lambda mod: mod.create_decision("zz_cat", "zz_d10", icon=None),  # type: ignore[arg-type]
        ),
        (
            "create_decision",
            "complete_effect",
            lambda mod: mod.create_decision("zz_cat", "zz_d11", complete_effect=None),  # type: ignore[arg-type]
        ),
        (
            "create_decision",
            "targets",
            lambda mod: mod.create_decision("zz_cat", "zz_d12", targets=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_decision",
            "icon",
            lambda mod: mod.ensure_decision("zz_cat", "zz_d13", icon=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_decision",
            "available",
            lambda mod: mod.ensure_decision("zz_cat", "zz_d14", available=None),  # type: ignore[arg-type]
        ),
        (
            "create_targeted_decision",
            "target_trigger",
            lambda mod: mod.create_targeted_decision(
                "zz_cat", "zz_d15", target_trigger=None, state_target=True  # type: ignore[arg-type]
            ),
        ),
        (
            "create_targeted_decision",
            "targets",
            lambda mod: mod.create_targeted_decision(
                "zz_cat", "zz_d16", targets=None, state_target=True  # type: ignore[arg-type]
            ),
        ),
        (
            "create_recovery_decision",
            "icon",
            lambda mod: mod.create_recovery_decision(
                "zz_new_rec_cat", "zz_d17", effect="add_pp = 1", icon=None  # type: ignore[arg-type]
            ),
        ),
        (
            "create_recovery_decision",
            "effect",
            lambda mod: mod.create_recovery_decision(
                "zz_new_rec_cat", "zz_d18", effect=None  # type: ignore[arg-type]
            ),
        ),
        (
            "create_decision_chain",
            "icon",
            lambda mod: mod.create_decision_chain(
                "zz_new_chain_cat", ["zz_step_1"], icon=None  # type: ignore[arg-type]
            ),
        ),
        (
            "create_decision_chain",
            "category_icon",
            lambda mod: mod.create_decision_chain(
                "zz_new_chain_cat", ["zz_step_1"], category_icon=None  # type: ignore[arg-type]
            ),
        ),
    ],
)
def test_338_decision_creators_reject_none_for_non_nullable_fields(
    tmp_path: Path, method: str, field: str, call
) -> None:
    mod = Mod(tmp_path)
    mod.create_decision_category("zz_cat", icon="generic_crisis")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    with pytest.raises(TypeError, match=rf"{method}\(\): {field} cannot be None"):
        call(reloaded)
    assert reloaded.preview() == ""
    assert reloaded.list_decision_categories() == ["zz_cat"]
    assert reloaded.list_decisions() == []


def test_338_decision_creators_allow_nullable_fields(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.ensure_decision_category("zz_cat", path=None, category_path=None)  # type: ignore[arg-type]
    dec = mod.ensure_decision(
        "zz_cat",
        "zz_dec",
        cost=None,
        days_remove=None,
        fire_only_once=None,
        priority=None,
    )
    assert dec.cost is None
    assert dec.fire_only_once is None
    mod.save(require_changes=True)
