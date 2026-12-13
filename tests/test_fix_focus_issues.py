"""Regression tests for focus subsystem issues.

Covers issues #137, #139, #140, #144, #187, #216, #220, #222, #233, #234,
#240, #256, #266, #301, #302, #361, #367, #368, and #393.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hoi4 import AlreadyExistsError, Focus, Mod, ReadOnlyError
from hoi4.focus import load_focus_trees, serialize_focus_file, serialize_focus_tree
from hoi4.focus_layout import (
    continuous_focus_position_issue,
    resolve_focus_positions,
    visual_overlap_issues,
)
from hoi4.types import FocusTree
from hoi4.validation import validate_focus_tree


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _setup_game_with_ger_focus(
    tmp_path: Path, *, focus_filename: str = "GER_focus.txt", tree_id: str = "german_focus"
) -> tuple[Path, Path]:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir(parents=True, exist_ok=True)
    _write(game / "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(game / "common/countries/Germany.txt", "color = { 10 20 30 }\n")
    _write(game / "history/countries/GER - Germany.txt", "capital = 1\n")
    _write(
        game / "common/national_focus" / focus_filename,
        f"focus_tree = {{\n"
        f"\tid = {tree_id}\n"
        f"\tcountry = {{ factor = 0 modifier = {{ add = 10 tag = GER }} }}\n"
        f"\tfocus = {{ id = GER_rhineland x = 0 y = 0 cost = 10 }}\n"
        f"\tfocus = {{ id = GER_anschluss x = 2 y = 0 cost = 10 }}\n"
        f"}}\n",
    )
    return game, mod_root


# ── #137, #139, #234, #301, #367: auto_layout_branch & insert_branch ─────────


def test_auto_layout_branch_uses_resolved_relative_anchor(tmp_path: Path) -> None:
    """#137, #139, #234, #367: anchored layout uses resolved anchor coordinates."""
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland", capital=1)
    mod.create_focus_tree("tst_focus", "TST")
    mod.add_focus("tst_focus", Focus(id="TST_root", x=5, y=5))
    mod.add_focus(
        "tst_focus",
        Focus(id="TST_anchor", x=0, y=1, relative_position_id="TST_root", requires="TST_root"),
    )

    branch = mod.auto_layout_branch(
        "tst_focus",
        [Focus(id="TST_step_1"), Focus(id="TST_step_2")],
        anchor_focus_id="TST_anchor",
    )
    assert (branch[0].x, branch[0].y) == (5, 7)
    assert (branch[1].x, branch[1].y) == (5, 8)

    for focus in branch:
        mod.ensure_focus("tst_focus", focus)

    positions = resolve_focus_positions(mod.get_focus_tree("tst_focus")).positions
    assert positions["TST_anchor"] == (5, 6)
    assert positions["TST_step_1"] == (5, 7)
    assert positions["TST_step_2"] == (5, 8)


def test_auto_layout_branch_unanchored_avoids_relative_focus_columns(tmp_path: Path) -> None:
    """#234: unanchored layout computes bounds from resolved focus positions."""
    mod = Mod(tmp_path)
    mod.create_focus_tree("t_un", "DEF")
    mod.add_focus("t_un", Focus(id="DEF_root", x=2, y=0))
    mod.add_focus(
        "t_un",
        Focus(
            id="DEF_far_child",
            x=6,
            y=5,
            relative_position_id="DEF_root",
            requires="DEF_root",
        ),
    )

    laid = mod.auto_layout_branch("t_un", [Focus(id="DEF_extra")])
    for focus in laid:
        mod.add_focus("t_un", focus)

    positions = resolve_focus_positions(mod.get_focus_tree("t_un")).positions
    assert positions["DEF_far_child"] == (8, 5)
    assert positions["DEF_extra"][0] >= 10
    mod.assert_no_visual_overlap("t_un")


def test_auto_layout_branch_raises_on_unresolved_anchor(tmp_path: Path) -> None:
    """#139: anchoring on an unresolvable focus raises ValueError."""
    mod = Mod(tmp_path)
    mod.create_focus_tree("layout", "GER")
    mod.add_focus("layout", Focus(id="A", x=0, y=1, relative_position_id="MISSING"))

    with pytest.raises(ValueError, match="Cannot resolve focus positions"):
        mod.auto_layout_branch("layout", [Focus(id="B")], anchor_focus_id="A")


def test_auto_layout_branch_then_insert_branch_stays_in_column(tmp_path: Path) -> None:
    """#137, #301, #367: composing auto_layout_branch with insert_branch preserves positions."""
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland", capital=1)
    mod.ensure_focus_tree("tst_focus", "TST")
    mod.ensure_focus("tst_focus", Focus(id="TST_anchor", x=5, y=2))

    branch = mod.auto_layout_branch(
        "tst_focus",
        [Focus(id="TST_step_1"), Focus(id="TST_step_2"), Focus(id="TST_step_3")],
        anchor_focus_id="TST_anchor",
    )
    mod.insert_branch("tst_focus", "TST_anchor", branch)

    positions = resolve_focus_positions(mod.get_focus_tree("tst_focus")).positions
    assert positions["TST_anchor"] == (5, 2)
    assert positions["TST_step_1"] == (5, 3)
    assert positions["TST_step_2"] == (5, 4)
    assert positions["TST_step_3"] == (5, 5)
    assert branch[0].relative_position_id == "TST_anchor"
    assert (branch[0].x, branch[0].y) == (0, 1)
    assert branch[1].relative_position_id == "TST_step_1"
    assert (branch[1].x, branch[1].y) == (0, 1)


def test_auto_layout_branch_then_insert_branch_with_relative_anchor(tmp_path: Path) -> None:
    """#137, #367: auto_layout_branch -> insert_branch on a relative-positioned anchor."""
    mod = Mod(tmp_path)
    mod.create_focus_tree("tst_tree", "TST")
    mod.add_focus("tst_tree", Focus(id="TST_root", x=6, y=0))
    mod.add_focus(
        "tst_tree",
        Focus(id="TST_mid", x=0, y=1, relative_position_id="TST_root", requires="TST_root"),
    )

    branch = mod.auto_layout_branch(
        "tst_tree",
        [Focus(id="TST_b1"), Focus(id="TST_b2")],
        anchor_focus_id="TST_mid",
    )
    mod.insert_branch("tst_tree", "TST_mid", branch)

    positions = resolve_focus_positions(mod.get_focus_tree("tst_tree")).positions
    assert positions["TST_mid"] == (6, 1)
    assert positions["TST_b1"] == (6, 2)
    assert positions["TST_b2"] == (6, 3)


def test_auto_layout_branch_explicit_x_then_insert_branch_does_not_compound(
    tmp_path: Path,
) -> None:
    """#301: explicit x= in auto_layout_branch converts cleanly when passed to insert_branch."""
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland", capital=1)
    mod.ensure_focus_tree("tst_focus", "TST")
    mod.ensure_focus("tst_focus", Focus(id="TST_anchor", x=4, y=1))

    branch = mod.auto_layout_branch(
        "tst_focus",
        [Focus(id="TST_a"), Focus(id="TST_b")],
        anchor_focus_id="TST_anchor",
        x=7,
    )
    mod.insert_branch("tst_focus", "TST_anchor", branch)

    positions = resolve_focus_positions(mod.get_focus_tree("tst_focus")).positions
    assert positions["TST_a"] == (7, 2)
    assert positions["TST_b"] == (7, 3)


def test_auto_layout_branch_then_insert_focus_after_relative_and_absolute(tmp_path: Path) -> None:
    """insert_focus_after converts auto-laid-out coordinates when relative_position=True."""
    mod = Mod(tmp_path)
    mod.create_focus_tree("tst_focus", "TST")
    mod.add_focus("tst_focus", Focus(id="TST_anchor", x=5, y=4))

    laid_rel = mod.auto_layout_branch(
        "tst_focus", [Focus(id="TST_rel")], anchor_focus_id="TST_anchor", x=8
    )
    mod.insert_focus_after("tst_focus", "TST_anchor", laid_rel[0], relative_position=True)

    laid_abs = mod.auto_layout_branch(
        "tst_focus", [Focus(id="TST_abs")], anchor_focus_id="TST_anchor", x=10
    )
    mod.insert_focus_after("tst_focus", "TST_anchor", laid_abs[0], relative_position=False)

    positions = resolve_focus_positions(mod.get_focus_tree("tst_focus")).positions
    assert positions["TST_rel"] == (8, 5)
    assert mod.get_focus("tst_focus", "TST_rel").relative_position_id == "TST_anchor"
    assert positions["TST_abs"] == (10, 5)
    assert mod.get_focus("tst_focus", "TST_abs").relative_position_id == ""


def test_manual_relative_insert_branch_keeps_relative_offsets(tmp_path: Path) -> None:
    """Manual relative Focus(x=0, y=1) objects passed to insert_branch keep their offsets."""
    mod = Mod(tmp_path)
    mod.create_focus_tree("lux_focus", "LUX")
    mod.add_focus("lux_focus", Focus(id="LUX_anchor", x=2, y=0))
    branch = [Focus(id="LUX_1", x=0, y=1), Focus(id="LUX_2", x=0, y=1)]
    mod.insert_branch("lux_focus", "LUX_anchor", branch)

    positions = resolve_focus_positions(mod.get_focus_tree("lux_focus")).positions
    assert positions["LUX_1"] == (2, 1)
    assert positions["LUX_2"] == (2, 2)


# ── #137, #140, #233, #302, #368: create_industrial_branch placement ─────────


def test_create_industrial_branch_anchored_places_column_directly_below_anchor(
    tmp_path: Path,
) -> None:
    """#137, #233, #302, #368: anchored industrial branch attaches at (0, 1) below anchor."""
    mod = Mod(tmp_path)
    mod.create_country("LUX", "Luxembourg", capital=8)
    mod.ensure_focus_tree("lux_quick_focus", "LUX")
    mod.ensure_focus("lux_quick_focus", Focus(id="LUX_economy_anchor", x=6, y=0))

    added = mod.create_industrial_branch(
        "lux_quick_focus",
        "LUX",
        anchor_focus_id="LUX_economy_anchor",
    )
    positions = resolve_focus_positions(mod.get_focus_tree("lux_quick_focus")).positions

    assert added[0].relative_position_id == "LUX_economy_anchor"
    assert (added[0].x, added[0].y) == (0, 1)
    assert [positions[f.id] for f in added] == [(6, 1), (6, 2), (6, 3), (6, 4)]


def test_create_industrial_branch_anchored_ignores_unrelated_tree_extent(tmp_path: Path) -> None:
    """#140, #233: anchored industrial branch offsets do not depend on distant focuses."""

    def _offsets(root: Path, unrelated_y: int) -> tuple[int, int]:
        root.mkdir(parents=True, exist_ok=True)
        mod = Mod(root)
        mod.create_country("GER", "Germany")
        mod.create_focus_tree("layout", "GER")
        mod.add_focus("layout", Focus(id="A", x=10, y=10))
        mod.add_focus("layout", Focus(id="B", x=0, y=2, relative_position_id="A"))
        mod.add_focus("layout", Focus(id="C", x=5, y=unrelated_y))

        branch = mod.create_industrial_branch("layout", "GER", anchor_focus_id="B")
        positions = resolve_focus_positions(mod.get_focus_tree("layout")).positions
        ax, ay = positions["B"]
        fx, fy = positions[branch[0].id]
        return fx - ax, fy - ay

    small = _offsets(tmp_path / "small", unrelated_y=5)
    large = _offsets(tmp_path / "large", unrelated_y=50)
    assert small == large == (0, 1)


def test_create_industrial_branch_unanchored_uses_resolved_positions(tmp_path: Path) -> None:
    """#233, #368: unanchored industrial branch uses resolved focus positions."""
    mod = Mod(tmp_path)
    mod.create_focus_tree("lux_focus", "LUX")
    mod.add_focus("lux_focus", Focus(id="LUX_root", x=2, y=0))
    mod.add_focus(
        "lux_focus",
        Focus(id="LUX_far", x=6, y=5, relative_position_id="LUX_root", requires="LUX_root"),
    )

    added = mod.create_industrial_branch("lux_focus", "LUX")
    positions = resolve_focus_positions(mod.get_focus_tree("lux_focus")).positions
    assert positions[added[0].id] == (10, 6)
    mod.assert_no_visual_overlap("lux_focus")


# ── #144: ensure_focus_tree path validation and phantom default file ─────────


def test_ensure_focus_tree_with_custom_path_does_not_write_default_file(tmp_path: Path) -> None:
    """#144: ensure_focus_tree with custom path= does not create <TAG>_focus.txt."""
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Alpha")
    mod.save(require_changes=True)

    fresh = Mod(tmp_path)
    tree = fresh.ensure_focus_tree(
        "custom_tree",
        "ABC",
        path="common/national_focus/custom_tree.txt",
        default=False,
    )
    assert tree.path == tmp_path / "common" / "national_focus" / "custom_tree.txt"
    assert tree.default is False
    result = fresh.save(require_changes=True)

    default_file = tmp_path / "common" / "national_focus" / "ABC_focus.txt"
    custom_file = tmp_path / "common" / "national_focus" / "custom_tree.txt"
    assert custom_file in result.written_files
    assert default_file not in result.written_files
    assert not default_file.exists()


def test_rejected_ensure_focus_tree_leaves_nothing_staged(tmp_path: Path) -> None:
    """#144: rejected path or invalid field leaves no tree staged in the mod."""
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Alpha")
    mod.save(require_changes=True)

    fresh = Mod(tmp_path)
    with pytest.raises(ValueError, match="escapes mod root"):
        fresh.ensure_focus_tree("bad_tree", "ABC", path="../outside.txt")

    assert "bad_tree" not in fresh.list_focus_trees()
    assert fresh.preview() == ""

    with pytest.raises(TypeError):
        fresh.ensure_focus_tree("bad_tree_id", "ABC", id="OTHER_ID")  # type: ignore[call-arg]

    assert "bad_tree_id" not in fresh.list_focus_trees()
    assert fresh.preview() == ""


# ── #187, #256, #266: create_focus_tree inheritance & _original_files ────────


def test_create_focus_tree_default_file_keeps_inherited_base_mod_focus_file(
    tmp_path: Path,
) -> None:
    """#187: creating a new tree avoids shadowing an inherited <TAG>_focus.txt file."""
    base = tmp_path / "base"
    _write(base / "descriptor.mod", 'name = "base"\n')
    _write(
        base / "common/national_focus/STB_focus.txt",
        "focus_tree = {\n"
        "\tid = stb_focus\n"
        "\tcountry = { tag = STB }\n"
        "\tfocus = { id = STB_keep_me x = 0 y = 0 cost = 10 }\n"
        "}\n",
    )

    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root, base_mod_paths=[base])
    assert "stb_focus" in mod.list_focus_trees(include_vanilla=True)

    tree = mod.create_focus_tree("stb_extra", "STB")
    assert tree.path == root / "common" / "national_focus" / "STB_mod_focus.txt"
    mod.add_focus("stb_extra", Focus(id="STB_new", x=0, y=0))
    mod.save(require_changes=True)

    fresh = Mod(root, base_mod_paths=[base])
    assert "stb_extra" in fresh.list_focus_trees()
    assert "stb_focus" in fresh.list_focus_trees(include_vanilla=True)
    assert fresh.get_focus("stb_focus", "STB_keep_me").id == "STB_keep_me"


def test_create_focus_tree_avoids_multiple_inherited_default_names(tmp_path: Path) -> None:
    """#187: default focus file skips both <TAG>_focus.txt and <TAG>_mod_focus.txt if inherited."""
    game, mod_root = _setup_game_with_ger_focus(tmp_path)
    _write(
        game / "common/national_focus/GER_mod_focus.txt",
        "focus_tree = {\n\tid = german_mod_tree\n\tfocus = { id = GER_m1 x = 0 y = 0 }\n}\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    tree = mod.create_focus_tree("ger_custom", "GER")
    assert tree.path == mod_root / "common" / "national_focus" / "GER_mod_focus_mod.txt"
    mod.save(require_changes=True)

    reloaded = Mod(mod_root, hoi4_install=game)
    assert set(reloaded.list_focus_trees(include_vanilla=True)) == {
        "german_focus",
        "german_mod_tree",
        "ger_custom",
    }


def test_create_focus_tree_refuses_inherited_tree_id(tmp_path: Path) -> None:
    """#256: create_focus_tree refuses a tree ID defined by the game unless overwrite=True."""
    game, mod_root = _setup_game_with_ger_focus(
        tmp_path, focus_filename="germany.txt", tree_id="GER_tree"
    )
    mod = Mod(mod_root, hoi4_install=game)

    assert mod.list_focus_trees(include_vanilla=True) == ["GER_tree"]
    assert [f.id for f in mod.get_focus_tree("GER_tree").focuses] == [
        "GER_rhineland",
        "GER_anschluss",
    ]

    with pytest.raises((AlreadyExistsError, ReadOnlyError)):
        mod.create_focus_tree("GER_tree", "GER")

    assert mod.preview() == ""
    assert [f.id for f in mod.get_focus_tree("GER_tree").focuses] == [
        "GER_rhineland",
        "GER_anschluss",
    ]

    # Explicit overwrite=True is still accepted.
    replaced = mod.create_focus_tree("GER_tree", "GER", overwrite=True)
    assert replaced.id == "GER_tree"


def test_create_focus_tree_does_not_block_load_inherited_content(tmp_path: Path) -> None:
    """#266: creating a tree does not poison _original_files or block load_inherited_content."""
    game, mod_root = _setup_game_with_ger_focus(tmp_path)
    mod = Mod(mod_root, hoi4_install=game)

    mod.create_focus_tree("ger_extra", "GER")
    mod.add_focus("ger_extra", Focus(id="GER_extra_1", x=0, y=0))
    mod.load_inherited_content("common/national_focus/GER_focus.txt")

    assert mod.get_focus_tree("german_focus", include_vanilla=False, default=None) is not None
    mod.update_focus("german_focus", "GER_rhineland", cost=5)
    mod.save(require_changes=True)

    reloaded = Mod(mod_root, hoi4_install=game)
    assert set(reloaded.list_focus_trees()) == {"ger_extra", "german_focus"}
    assert reloaded.get_focus("german_focus", "GER_rhineland").cost == 5


def test_create_then_delete_focus_tree_at_inherited_path_changes_nothing(tmp_path: Path) -> None:
    """#266: create + delete leaves preview empty and writes no hiding file."""
    game, mod_root = _setup_game_with_ger_focus(tmp_path)
    mod = Mod(mod_root, hoi4_install=game)

    mod.create_focus_tree("ger_extra", "GER")
    mod.delete_focus_tree("ger_extra")

    assert mod.preview() == ""
    mod.save(require_changes=False)
    assert not (mod_root / "common/national_focus/GER_focus.txt").exists()
    assert not (mod_root / "common/national_focus/GER_mod_focus.txt").exists()
    assert mod.get_focus_tree("german_focus", default=None) is not None

    # Also verify explicit inherited path via ensure_focus_tree + delete_focus_tree.
    mod2 = Mod(mod_root, hoi4_install=game)
    mod2.ensure_focus_tree("ger_extra", "GER", path="common/national_focus/GER_focus.txt")
    mod2.delete_focus_tree("ger_extra")
    assert mod2.preview() == ""
    mod2.save(require_changes=False)
    assert not (mod_root / "common/national_focus/GER_focus.txt").exists()


def test_create_then_move_focus_tree_does_not_create_empty_hiding_file(tmp_path: Path) -> None:
    """#266: creating and moving a tree does not write an empty file at the old path."""
    game, mod_root = _setup_game_with_ger_focus(tmp_path)
    mod = Mod(mod_root, hoi4_install=game)

    mod.create_focus_tree("ger_extra", "GER")
    mod.update_focus_tree("ger_extra", path="common/national_focus/ger_extra.txt")
    mod.save(require_changes=True)

    assert not (mod_root / "common/national_focus/GER_focus.txt").exists()
    assert not (mod_root / "common/national_focus/GER_mod_focus.txt").exists()
    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.get_focus_tree("german_focus", default=None) is not None
    assert reloaded.get_focus_tree("ger_extra", default=None) is not None


def test_serialize_focus_file_empty_without_original_is_empty() -> None:
    """#144, #266: serialize_focus_file([], '') returns '' rather than a blank newline."""
    assert serialize_focus_file([], "") == ""


# ── #216: Duplicate focus blocks in serializers ──────────────────────────────


_DUPLICATE_FOCUS_SOURCE = (
    "focus_tree = {\n"
    "\tid = tree\n"
    "\tcountry = { factor = 0 modifier = { add = 10 tag = GER } }\n"
    "\tfocus = { id = A x = 1 y = 0 }\n"
    "\tfocus = { id = A x = 5 y = 0 }\n"
    "\tfocus = { id = B x = 0 y = 0 }\n"
    "}\n"
)


def test_duplicate_focus_blocks_round_trip_edit_and_render(tmp_path: Path) -> None:
    """#216: duplicate focus IDs preserve both blocks and edit the first."""
    path = _write(tmp_path / "common/national_focus/tree.txt", _DUPLICATE_FOCUS_SOURCE)
    trees = load_focus_trees(path, text=_DUPLICATE_FOCUS_SOURCE)
    assert [focus.id for focus in trees[0].focuses] == ["A", "A", "B"]

    # Unchanged round-trip is byte-for-byte identical.
    assert serialize_focus_file(trees, _DUPLICATE_FOCUS_SOURCE, path=path) == _DUPLICATE_FOCUS_SOURCE
    # Rendering one tree preserves both duplicate blocks.
    assert serialize_focus_tree(trees[0]).count("id = A") == 2

    # Editing the first (lookup-visible) occurrence updates it and keeps the second.
    first = trees[0].focuses[0]
    first.x = 9
    first.touched = True
    rendered = serialize_focus_file(trees, _DUPLICATE_FOCUS_SOURCE, path=path)
    assert rendered.count("id = A") == 2
    assert "focus = { id = A x = 9 y = 0 }" in rendered
    assert "focus = { id = A x = 5 y = 0 }" in rendered


def test_duplicate_tree_ids_round_trip_byte_identically(tmp_path: Path) -> None:
    """#216: serialize_focus_file keeps the first tree model on duplicate tree IDs."""
    source = (
        "focus_tree = {\n\tid = dup\n\tfocus = { id = A x = 1 y = 0 }\n}\n"
        "focus_tree = {\n\tid = dup\n\tfocus = { id = B x = 2 y = 0 }\n}\n"
    )
    path = _write(tmp_path / "common/national_focus/dup.txt", source)
    trees = load_focus_trees(path, text=source)
    assert serialize_focus_file(trees, source, path=path) == source


# ── #220: Anchor-relative file order on save ─────────────────────────────────


def test_insert_focus_after_preserves_file_order_and_encoding_on_save(tmp_path: Path) -> None:
    """#220: insert_focus_after keeps anchor-relative order on disk and preserves BOM/CRLF."""
    tree_path = tmp_path / "common/national_focus/tree.txt"
    tree_path.parent.mkdir(parents=True)
    raw_source = (
        "focus_tree = {\r\n"
        "\tid = my_tree\r\n"
        "\tcountry = { factor = 1 }\r\n"
        "\tfocus = { id = F_FIRST icon = GFX_a x = 0 y = 0 cost = 10 } # anchor comment\r\n"
        "\tfocus = { id = F_SECOND icon = GFX_b x = 2 y = 0 cost = 10 }\r\n"
        "}\r\n"
    )
    tree_path.write_bytes(b"\xef\xbb\xbf" + raw_source.encode("utf-8"))

    mod = Mod(tmp_path)
    mod.insert_focus_after("my_tree", "F_FIRST", Focus(id="F_INSERTED", x=0, y=1))
    assert [f.id for f in mod.get_focus_tree("my_tree").focuses] == [
        "F_FIRST",
        "F_INSERTED",
        "F_SECOND",
    ]
    mod.save(require_changes=True)

    saved_bytes = tree_path.read_bytes()
    assert saved_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in saved_bytes
    saved_text = saved_bytes.decode("utf-8-sig")
    assert "# anchor comment\r\n" in saved_text
    assert saved_text.index("F_FIRST") < saved_text.index("F_INSERTED") < saved_text.index("F_SECOND")

    reloaded = Mod(tmp_path)
    assert [f.id for f in reloaded.get_focus_tree("my_tree").focuses] == [
        "F_FIRST",
        "F_INSERTED",
        "F_SECOND",
    ]


def test_insert_branch_preserves_file_order_on_save_and_reload(tmp_path: Path) -> None:
    """#220: insert_branch preserves anchor-relative order for multi-focus branches."""
    tree_path = _write(
        tmp_path / "common/national_focus/branch_tree.txt",
        "focus_tree = {\n"
        "\tid = my_tree\n"
        "\tcountry = { factor = 1 }\n"
        "\tfocus = { id = F_A icon = GFX_a x = 0 y = 0 cost = 10 }\n"
        "\tfocus = { id = F_Z icon = GFX_z x = 4 y = 0 cost = 10 }\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    mod.insert_branch("my_tree", "F_A", [Focus(id="F_B1", x=0, y=1), Focus(id="F_B2", x=0, y=1)])
    mod.save(require_changes=True)

    saved_text = tree_path.read_text(encoding="utf-8")
    assert (
        saved_text.index("F_A")
        < saved_text.index("F_B1")
        < saved_text.index("F_B2")
        < saved_text.index("F_Z")
    )

    reloaded = Mod(tmp_path)
    assert [f.id for f in reloaded.get_focus_tree("my_tree").focuses] == [
        "F_A",
        "F_B1",
        "F_B2",
        "F_Z",
    ]


def test_insert_focus_after_on_same_line_and_top_level_shared_focus(tmp_path: Path) -> None:
    """#220: order is preserved for same-line siblings and top-level shared_focus files."""
    same_line_path = _write(
        tmp_path / "common/national_focus/inline.txt",
        "focus_tree = {\n"
        "\tid = inline_tree\n"
        "\tfocus = { id = F_A x = 0 y = 0 } focus = { id = F_Z x = 2 y = 0 }\n"
        "}\n",
    )
    shared_path = _write(
        tmp_path / "common/national_focus/shared_order.txt",
        "shared_focus = { id = SH_A x = 0 y = 0 }\n"
        "shared_focus = { id = SH_Z x = 2 y = 0 }\n",
    )

    mod = Mod(tmp_path)
    mod.insert_focus_after("inline_tree", "F_A", Focus(id="F_MID", x=0, y=1))
    mod.insert_focus_after(
        "shared_order", "SH_A", Focus(id="SH_MID", kind="shared_focus", x=0, y=1)
    )
    mod.save(require_changes=True)

    inline_text = same_line_path.read_text(encoding="utf-8")
    assert inline_text.index("F_A") < inline_text.index("F_MID") < inline_text.index("F_Z")

    shared_text = shared_path.read_text(encoding="utf-8")
    assert shared_text.index("SH_A") < shared_text.index("SH_MID") < shared_text.index("SH_Z")

    reloaded = Mod(tmp_path)
    assert [f.id for f in reloaded.get_focus_tree("inline_tree").focuses] == [
        "F_A",
        "F_MID",
        "F_Z",
    ]
    assert [f.id for f in reloaded.get_focus_tree("shared_order").focuses] == [
        "SH_A",
        "SH_MID",
        "SH_Z",
    ]


# ── #222: continuous_focus_position_issue unreadable y values ────────────────


@pytest.mark.parametrize("bad_y", ["--5", "---5", "-", "abc", "10.5", "²"])
def test_unreadable_continuous_y_does_not_crash_validation(tmp_path: Path, bad_y: str) -> None:
    """#222: unreadable y values in continuous_focus_position return '' instead of raising."""
    tree = FocusTree(
        id="abc_tree",
        country_tag="ABC",
        continuous_focus_position=f"x = 50 y = {bad_y}",
        focuses=[Focus(id="abc_root", x=0, y=0)],
    )
    layout = resolve_focus_positions(tree)
    assert continuous_focus_position_issue(tree, layout) == ""
    assert visual_overlap_issues(tree, layout) == []
    issues = validate_focus_tree(tree)
    assert not [issue for issue in issues if issue.code == "continuous_focus_position_high"]

    # End-to-end through Mod.validate() as well.
    _write(
        tmp_path / "common/national_focus/bad_cont.txt",
        f"focus_tree = {{\n"
        f"\tid = bad_cont_tree\n"
        f"\tcontinuous_focus_position = {{ x = 50 y = {bad_y} }}\n"
        f"\tfocus = {{ id = F_root x = 0 y = 0 }}\n"
        f"}}\n",
    )
    mod = Mod(tmp_path)
    mod_issues = mod.validate(advice=True)
    assert isinstance(mod_issues, list)
    assert not [i for i in mod_issues if i.code == "continuous_focus_position_high"]


def test_valid_signed_continuous_y_still_warns_when_too_high() -> None:
    """#222: valid negative and positive integers still produce advice when above minimum."""
    for valid_y in ("-50", "+50", "50"):
        tree = FocusTree(
            id="abc_tree",
            continuous_focus_position=f"x = 50 y = {valid_y}",
            focuses=[Focus(id="abc_root", x=0, y=0)],
        )
        advice = continuous_focus_position_issue(tree, resolve_focus_positions(tree))
        assert "above the recommended minimum" in advice


# ── #240: Non-integer Focus.x / Focus.y in resolve_focus_positions ───────────


def test_validate_does_not_crash_on_text_or_non_int_focus_positions(tmp_path: Path) -> None:
    """#240: string or non-int x/y becomes an unresolved position instead of raising TypeError."""
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abc")
    mod.create_focus_tree("ABC_tree", "ABC")
    mod.add_focus("ABC_tree", Focus(id="ABC_root", x=0, y=0))
    mod.add_focus(
        "ABC_tree",
        Focus(id="ABC_child", x=1, y=1, relative_position_id="ABC_root"),
    )

    mod.update_focus("ABC_tree", "ABC_root", x="2")  # type: ignore[arg-type]

    issues = mod.validate()
    assert isinstance(issues, list)
    unresolved = [i for i in issues if i.code == "unresolved_focus_position"]
    assert {i.focus_id for i in unresolved} == {"ABC_root", "ABC_child"}

    with pytest.raises(ValueError, match="Cannot resolve focus positions"):
        mod.assert_no_visual_overlap("ABC_tree")


@pytest.mark.parametrize("bad_coord", ["abc", None, True, 1.5])
def test_resolve_focus_positions_marks_invalid_child_without_breaking_parent(
    bad_coord: object,
) -> None:
    """#240: an invalid coordinate on a child leaves the parent resolved."""
    tree = FocusTree(
        id="t",
        focuses=[
            Focus(id="child", x=bad_coord, y=1, relative_position_id="parent"),  # type: ignore[arg-type]
            Focus(id="parent", x=3, y=4),
        ],
    )
    layout = resolve_focus_positions(tree)
    assert layout.positions == {"parent": (3, 4)}
    assert "child" in layout.unresolved


# ── #361: Updating empty focus lists preserves order ─────────────────────────


def test_update_focus_tree_shared_focuses_preserves_order_from_empty(tmp_path: Path) -> None:
    """#361: adding multiple shared_focuses to a tree with none preserves list order."""
    mod = Mod(tmp_path)
    mod.create_country("AAA", "Alpha")
    mod.create_focus_tree("aaa_tree", "AAA")
    mod.add_focus("aaa_tree", Focus(id="AAA_f1", x=0, y=0))
    mod.save()

    fresh = Mod(tmp_path)
    fresh.update_focus_tree("aaa_tree", shared_focuses=["SH_1", "SH_2", "SH_3"])
    fresh.save()

    reloaded = Mod(tmp_path).get_focus_tree("aaa_tree")
    assert reloaded.shared_focuses == ["SH_1", "SH_2", "SH_3"]


def test_update_focus_ref_groups_preserve_order_from_empty(tmp_path: Path) -> None:
    """#361: adding multiple prerequisites/mutually_exclusive from none preserves order."""
    mod = Mod(tmp_path)
    mod.create_country("AAA", "Alpha")
    mod.create_focus_tree("aaa_tree", "AAA")
    mod.add_focus("aaa_tree", Focus(id="AAA_f1", x=0, y=0))
    mod.add_focus("aaa_tree", Focus(id="AAA_f2", x=2, y=0))
    mod.add_focus("aaa_tree", Focus(id="AAA_f3", x=4, y=0))
    mod.save()

    fresh = Mod(tmp_path)
    fresh.update_focus(
        "aaa_tree",
        "AAA_f1",
        prerequisites=[["AAA_f2"], ["AAA_f3"]],
        mutually_exclusive=[["AAA_f2"], ["AAA_f3"]],
    )
    fresh.save()

    reloaded = Mod(tmp_path).get_focus("aaa_tree", "AAA_f1")
    assert reloaded.prerequisites == [["AAA_f2"], ["AAA_f3"]]
    assert reloaded.mutually_exclusive == [["AAA_f2"], ["AAA_f3"]]


def test_update_focus_icon_blocks_preserve_order_with_and_without_plain_icon(
    tmp_path: Path,
) -> None:
    """#361: adding multiple icon_blocks from empty preserves order regardless of plain icon."""
    blocks = [
        "trigger = { tag = AAA }\nvalue = GFX_first",
        "trigger = { tag = BBB }\nvalue = GFX_second",
    ]
    mod = Mod(tmp_path)
    mod.create_country("AAA", "Alpha")
    mod.create_focus_tree("aaa_tree", "AAA")
    mod.add_focus("aaa_tree", Focus(id="AAA_no_plain", icon="", x=0, y=0))
    mod.add_focus("aaa_tree", Focus(id="AAA_with_plain", icon="GFX_fallback", x=2, y=0))
    mod.save()

    fresh = Mod(tmp_path)
    fresh.update_focus("aaa_tree", "AAA_no_plain", icon_blocks=blocks)
    fresh.update_focus("aaa_tree", "AAA_with_plain", icon_blocks=blocks)
    fresh.save()

    reloaded = Mod(tmp_path)
    assert reloaded.get_focus("aaa_tree", "AAA_no_plain").icon_blocks == blocks
    assert reloaded.get_focus("aaa_tree", "AAA_with_plain").icon_blocks == blocks


# ── #393: Focus list edits keep comments on surviving unchanged entries ──────


def test_removing_first_prerequisite_and_mutually_exclusive_keeps_surviving_comments(
    tmp_path: Path,
) -> None:
    """#393: removing earlier ref groups keeps surviving groups and their comments intact."""
    focus_path = _write(
        tmp_path / "common/national_focus/TST.txt",
        "focus_tree = {\n"
        "\tid = TST_tree\n"
        "\tfocus = { id = F_old x = 0 y = 0 }\n"
        "\tfocus = { id = F_keep x = 2 y = 0 }\n"
        "\tfocus = { id = M_old x = 4 y = 0 }\n"
        "\tfocus = { id = M_keep x = 6 y = 0 }\n"
        "\tfocus = {\n"
        "\t\tid = TST_target\n"
        "\t\tprerequisite = { focus = F_old } # removed req note\n"
        "\t\tprerequisite = { focus = F_keep } # kept req note\n"
        "\t\tmutually_exclusive = { focus = M_old } # removed mutex note\n"
        "\t\tmutually_exclusive = { focus = M_keep } # kept mutex note\n"
        "\t\tx = 1\n"
        "\t\ty = 1\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.update_focus(
        "TST_tree",
        "TST_target",
        prerequisites=[["F_keep"]],
        mutually_exclusive=[["M_keep"]],
    )
    mod.save(require_changes=True)

    saved = focus_path.read_text(encoding="utf-8")
    assert "\t\tprerequisite = { focus = F_keep } # kept req note\n" in saved
    assert "\t\tmutually_exclusive = { focus = M_keep } # kept mutex note\n" in saved
    assert "F_keep } # removed req note" not in saved
    assert "M_keep } # removed mutex note" not in saved
    reloaded = Mod(tmp_path).get_focus("TST_tree", "TST_target")
    assert reloaded.prerequisites == [["F_keep"]]
    assert reloaded.mutually_exclusive == [["M_keep"]]


def test_removing_or_prepending_shared_focus_keeps_surviving_comments(tmp_path: Path) -> None:
    """#393: removing or prepending shared_focus entries keeps comments on surviving ones."""
    source = (
        "focus_tree = {\n"
        "\tid = TST_tree\n"
        "\tshared_focus = SH_old # old branch\n"
        "\tshared_focus = SH_keep # keep shared note\n"
        "\tfocus = { id = F1 x = 0 y = 0 }\n"
        "}\n"
    )
    focus_path = _write(tmp_path / "common/national_focus/TST.txt", source)
    mod = Mod(tmp_path)
    mod.update_focus_tree("TST_tree", shared_focuses=["SH_keep"])
    mod.save(require_changes=True)

    saved = focus_path.read_text(encoding="utf-8")
    assert "\tshared_focus = SH_keep # keep shared note\n" in saved
    assert "SH_keep # old branch" not in saved
    assert Mod(tmp_path).get_focus_tree("TST_tree").shared_focuses == ["SH_keep"]

    focus_path.write_text(source, encoding="utf-8")
    mod2 = Mod(tmp_path)
    mod2.update_focus_tree("TST_tree", shared_focuses=["SH_new", "SH_old", "SH_keep"])
    mod2.save(require_changes=True)

    saved2 = focus_path.read_text(encoding="utf-8")
    assert "\tshared_focus = SH_old # old branch\n" in saved2
    assert "\tshared_focus = SH_keep # keep shared note\n" in saved2
    assert Mod(tmp_path).get_focus_tree("TST_tree").shared_focuses == [
        "SH_new",
        "SH_old",
        "SH_keep",
    ]


def test_removing_first_icon_block_keeps_second_icon_block_comment(tmp_path: Path) -> None:
    """#393: removing an earlier conditional icon block keeps the surviving block's comment."""
    focus_path = _write(
        tmp_path / "common/national_focus/TST.txt",
        "focus_tree = {\n"
        "\tid = TST_tree\n"
        "\tfocus = {\n"
        "\t\tid = TST_a\n"
        "\t\ticon = { trigger = { has_war = yes } value = GFX_war } # old icon note\n"
        "\t\ticon = { trigger = { always = yes } value = GFX_peace } # kept icon note\n"
        "\t\ticon = GFX_default\n"
        "\t\tx = 0\n"
        "\t\ty = 0\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.update_focus(
        "TST_tree",
        "TST_a",
        icon_blocks=["trigger = { always = yes } value = GFX_peace"],
    )
    mod.save(require_changes=True)

    saved = focus_path.read_text(encoding="utf-8")
    assert "\t\ticon = { trigger = { always = yes } value = GFX_peace } # kept icon note\n" in saved
    assert "GFX_peace } # old icon note" not in saved
    assert Mod(tmp_path).get_focus("TST_tree", "TST_a").icon_blocks == [
        "trigger = { always = yes } value = GFX_peace"
    ]
