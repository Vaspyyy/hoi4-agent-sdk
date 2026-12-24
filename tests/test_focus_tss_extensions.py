"""Tests for Focus / FocusTree TSS extensions, DNF lowering, layout offsets, and validation."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import get_type_hints

import pytest

import hoi4
from hoi4 import Focus, FocusTree, Mod, lower_dnf_prerequisites
from hoi4.fields import FocusFields, FocusTreeFields
from hoi4.focus import (
    load_focus_tree,
    lower_dnf_prerequisites as focus_lower_dnf_prerequisites,
    serialize_focus_tree,
)
from hoi4.focus_layout import resolve_focus_positions, visual_overlap_issues
from hoi4.script_vocabulary import (
    GameScriptVocabulary,
    ScriptTokenInfo,
    script_sources,
    validate_script_sources,
)
from hoi4.syntax import Block, parse
from hoi4.validation import validate_focus_tree


def _write(tmp_path: Path, text: str | bytes, name: str = "TST_focus.txt") -> Path:
    path = tmp_path / "common" / "national_focus" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def _changed_lines(before: str, after: str) -> list[tuple[str, str]]:
    old, new = before.split("\n"), after.split("\n")
    assert len(old) == len(new), "lines were added or removed"
    return [(a, b) for a, b in zip(old, new, strict=True) if a != b]


def _eval_dnf(clauses: list[list[str]], assignment: dict[str, bool]) -> bool:
    if not clauses:
        return True
    return any(all(assignment[fid] for fid in clause) for clause in clauses)


def _eval_cnf(groups: list[list[str]], assignment: dict[str, bool]) -> bool:
    return all(any(assignment[fid] for fid in group) for group in groups)


def _eval_trigger_block(block: Block, assignment: dict[str, bool]) -> bool:
    """Evaluate a HOI4 trigger block containing AND/OR/has_completed_focus."""
    for item in block.assignments():
        key = item.name.upper()
        if key == "HAS_COMPLETED_FOCUS":
            assert item.scalar is not None
            if not assignment[item.scalar]:
                return False
        elif key == "AND":
            assert item.block is not None
            if not _eval_trigger_block(item.block, assignment):
                return False
        elif key == "OR":
            assert item.block is not None
            sub_results: list[bool] = []
            for child in item.block.assignments():
                child_key = child.name.upper()
                if child_key == "HAS_COMPLETED_FOCUS":
                    assert child.scalar is not None
                    sub_results.append(assignment[child.scalar])
                elif child_key == "AND":
                    assert child.block is not None
                    sub_results.append(_eval_trigger_block(child.block, assignment))
                elif child_key == "OR":
                    assert child.block is not None
                    # Evaluate nested OR by wrapping into a virtual single-item check.
                    sub_results.append(_eval_or_block(child.block, assignment))
                else:
                    raise AssertionError(f"Unexpected trigger key inside OR: {child.name}")
            if not any(sub_results):
                return False
        else:
            raise AssertionError(f"Unexpected trigger key: {item.name}")
    return True


def _eval_or_block(block: Block, assignment: dict[str, bool]) -> bool:
    results: list[bool] = []
    for child in block.assignments():
        key = child.name.upper()
        if key == "HAS_COMPLETED_FOCUS":
            assert child.scalar is not None
            results.append(assignment[child.scalar])
        elif key == "AND":
            assert child.block is not None
            results.append(_eval_trigger_block(child.block, assignment))
        elif key == "OR":
            assert child.block is not None
            results.append(_eval_or_block(child.block, assignment))
        else:
            raise AssertionError(f"Unexpected trigger key inside OR: {child.name}")
    return any(results)


def _eval_trigger(trigger_text: str, assignment: dict[str, bool]) -> bool:
    if not trigger_text.strip():
        return True
    doc = parse(trigger_text)
    assert not doc.problems, f"Malformed trigger script: {doc.problems}"
    return _eval_trigger_block(doc.root, assignment)


def _assert_truth_table_equivalent(
    clauses: list[list[str]],
    prereqs: list[list[str]],
    extra_trigger: str,
) -> None:
    variables = sorted({fid for clause in clauses for fid in clause})
    for bits in itertools.product((False, True), repeat=len(variables)):
        assignment = dict(zip(variables, bits, strict=True))
        expected = _eval_dnf(clauses, assignment)
        actual = _eval_cnf(prereqs, assignment) and _eval_trigger(extra_trigger, assignment)
        assert actual is expected, (
            f"Truth-table mismatch for {clauses} on {assignment}: "
            f"expected={expected}, actual={actual} "
            f"(prereqs={prereqs}, trigger={extra_trigger!r})"
        )


# ── 1. FocusTree: reset_on_civilwar & initial_show_position ──────────────────


TREE_SOURCE = """\
focus_tree = {
	id = TSS_tree
	country = {
		factor = 0
		modifier = {
			add = 10
			tag = TST
		}
	}
	default = no
	reset_on_civilwar = no # preserve civil war progress
	initial_show_position = {
		x = 12
		y = 0 # starting camera row
	}
	continuous_focus_position = { x = 50 y = 1200 }
	focus = {
		id = TST_root
		icon = GFX_goal_generic_construct_civilian
		x = 0
		y = 0
		cost = 5
	}
}
"""


def test_focus_tree_new_fields_parse_and_round_trip_losslessly(tmp_path: Path) -> None:
    path = _write(tmp_path, TREE_SOURCE)
    mod = Mod(tmp_path)
    tree = mod.get_focus_tree("TSS_tree")
    assert tree.reset_on_civilwar is False
    assert tree.initial_show_position == "x = 12\ny = 0 # starting camera row"

    # Editing an unrelated focus leaves reset_on_civilwar and initial_show_position untouched.
    mod.update_focus("TSS_tree", "TST_root", x=3)
    mod.save()
    assert _changed_lines(TREE_SOURCE, path.read_text(encoding="utf-8")) == [
        ("\t\tx = 0", "\t\tx = 3")
    ]


def test_focus_tree_span_patch_reset_on_civilwar_and_initial_show_position(tmp_path: Path) -> None:
    path = _write(tmp_path, TREE_SOURCE)
    mod = Mod(tmp_path)
    mod.update_focus_tree(
        "TSS_tree",
        reset_on_civilwar=True,
        initial_show_position="x = 24\ny = 0",
    )
    mod.save()
    after = path.read_text(encoding="utf-8")
    assert _changed_lines(TREE_SOURCE, after) == [
        (
            "\treset_on_civilwar = no # preserve civil war progress",
            "\treset_on_civilwar = yes # preserve civil war progress",
        ),
        ("\t\tx = 12", "\t\tx = 24"),
    ]
    reloaded = Mod(tmp_path).get_focus_tree("TSS_tree")
    assert reloaded.reset_on_civilwar is True
    assert "x = 24" in reloaded.initial_show_position
    assert "# starting camera row" in reloaded.initial_show_position


def test_focus_tree_clear_and_set_new_fields_and_crlf_bom(tmp_path: Path) -> None:
    raw = b"\xef\xbb\xbf" + TREE_SOURCE.replace("\n", "\r\n").encode("utf-8")
    path = _write(tmp_path, raw)
    mod = Mod(tmp_path)
    mod.update_focus_tree("TSS_tree", reset_on_civilwar=True)
    mod.save()
    assert path.read_bytes() == raw.replace(
        b"reset_on_civilwar = no # preserve civil war progress\r\n",
        b"reset_on_civilwar = yes # preserve civil war progress\r\n",
    )

    # Clear both fields completely.
    mod2 = Mod(tmp_path)
    mod2.update_focus_tree("TSS_tree", reset_on_civilwar=None, initial_show_position="")
    mod2.save()
    text = path.read_text(encoding="utf-8-sig")
    assert "reset_on_civilwar" not in text
    assert "initial_show_position" not in text
    reloaded = Mod(tmp_path).get_focus_tree("TSS_tree")
    assert reloaded.reset_on_civilwar is None
    assert reloaded.initial_show_position == ""


def test_focus_tree_ensure_and_serialize_nested_initial_show_position(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland")
    nested_pos = "x = 10\ny = 0\noffset = {\n\tx = 5\n\ttrigger = {\n\t\thas_war = yes\n\t}\n}"
    tree = mod.ensure_focus_tree(
        "tst_new_tree",
        "TST",
        reset_on_civilwar=False,
        initial_show_position=nested_pos,
    )
    assert tree.reset_on_civilwar is False
    assert tree.initial_show_position == nested_pos
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path).get_focus_tree("tst_new_tree")
    assert reloaded.reset_on_civilwar is False
    assert reloaded.initial_show_position == nested_pos

    # Calling ensure_focus_tree again patches the existing tree cleanly.
    mod2 = Mod(tmp_path)
    mod2.ensure_focus_tree(
        "tst_new_tree",
        "TST",
        reset_on_civilwar=True,
        initial_show_position="focus = TST_start",
    )
    mod2.save(require_changes=True)
    reloaded2 = Mod(tmp_path).get_focus_tree("tst_new_tree")
    assert reloaded2.reset_on_civilwar is True
    assert reloaded2.initial_show_position == "focus = TST_start"


def test_file_container_rejects_new_tree_only_fields(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "shared_focus = {\n\tid = SH_a\n\tx = 0\n\ty = 0\n\tcost = 5\n}\n",
        name="shared.txt",
    )
    mod = Mod(tmp_path)
    for field_name, value in (
        ("reset_on_civilwar", False),
        ("initial_show_position", "x = 0 y = 0"),
    ):
        with pytest.raises(ValueError, match=field_name):
            mod.update_focus_tree("shared", **{field_name: value})


def test_field_typed_dicts_expose_new_focus_and_tree_fields() -> None:
    tree_hints = get_type_hints(FocusTreeFields)
    assert "reset_on_civilwar" in tree_hints
    assert "initial_show_position" in tree_hints

    focus_hints = get_type_hints(FocusFields)
    for field_name in ("offsets", "cancel", "cancel_effect", "bypass_effect", "dynamic"):
        assert field_name in focus_hints


# ── 2. Focus: offsets, cancel, cancel_effect, bypass_effect, dynamic ─────────


RICH_FOCUS_SOURCE = """\
focus_tree = {
	id = TSS_rich
	country = { factor = 0 modifier = { add = 10 tag = TST } }
	focus = {
		id = TST_rich_focus
		icon = GFX_goal_generic_construct_civilian
		x = 2
		y = 1
		cost = 7.2
		dynamic = yes # dynamic localization enabled
		offset = {
			x = 4
			y = 0
			trigger = {
				has_country_flag = shift_a
			}
		} # first offset
		offset = {
			x = 8
			y = 1
			trigger = {
				has_country_flag = shift_b
			}
		} # second offset
		cancel = {
			is_subject = yes # cancel trigger note
		}
		cancel_effect = {
			add_political_power = -25 # refund penalty
		}
		bypass_effect = {
			set_country_flag = bypassed_rich # bypass note
		}
		completion_reward = {
			add_political_power = 50
		}
		unknown_custom_block = { keep = untouched }
	}
}
"""


def test_focus_new_fields_parse_and_untouched_edit_is_byte_preserving(tmp_path: Path) -> None:
    path = _write(tmp_path, RICH_FOCUS_SOURCE)
    mod = Mod(tmp_path)
    focus = mod.get_focus("TSS_rich", "TST_rich_focus")
    assert focus.dynamic is True
    assert len(focus.offsets) == 2
    assert "has_country_flag = shift_a" in focus.offsets[0]
    assert "has_country_flag = shift_b" in focus.offsets[1]
    assert focus.cancel == "is_subject = yes # cancel trigger note"
    assert focus.cancel_effect == "add_political_power = -25 # refund penalty"
    assert focus.bypass_effect == "set_country_flag = bypassed_rich # bypass note"

    # Edit only x: every other line (including offsets, cancel, dynamic, comments) stays exact.
    mod.update_focus("TSS_rich", "TST_rich_focus", x=5)
    mod.save()
    assert _changed_lines(RICH_FOCUS_SOURCE, path.read_text(encoding="utf-8")) == [
        ("\t\tx = 2", "\t\tx = 5")
    ]


def test_focus_span_patch_individual_new_fields_preserves_comments(tmp_path: Path) -> None:
    path = _write(tmp_path, RICH_FOCUS_SOURCE)
    mod = Mod(tmp_path)
    focus = mod.get_focus("TSS_rich", "TST_rich_focus")
    # Remove the first offset block while keeping the second untouched with its comment.
    mod.update_focus(
        "TSS_rich",
        "TST_rich_focus",
        dynamic=False,
        offsets=[focus.offsets[1]],
        cancel="has_war = yes",
        cancel_effect="add_political_power = -50",
        bypass_effect="set_country_flag = bypassed_v2",
    )
    mod.save()
    written = path.read_text(encoding="utf-8")
    assert "\t\tdynamic = no # dynamic localization enabled\n" in written
    assert "has_country_flag = shift_a" not in written
    assert "} # second offset\n" in written
    assert "has_country_flag = shift_b" in written
    assert "has_war = yes" in written
    assert "add_political_power = -50" in written
    assert "set_country_flag = bypassed_v2" in written
    assert "unknown_custom_block = { keep = untouched }" in written

    reloaded = Mod(tmp_path).get_focus("TSS_rich", "TST_rich_focus")
    assert reloaded.dynamic is False
    assert len(reloaded.offsets) == 1
    assert "has_country_flag = shift_b" in reloaded.offsets[0]
    assert reloaded.cancel == "has_war = yes"
    # Updating values inside cancel_effect and bypass_effect preserves inline comments.
    assert reloaded.cancel_effect == "add_political_power = -50 # refund penalty"
    assert reloaded.bypass_effect == "set_country_flag = bypassed_v2 # bypass note"


def test_focus_new_fields_add_ensure_serialize_and_clear(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_focus_tree("tst_tree", "TST")
    created = Focus(
        id="TST_f1",
        x=1,
        y=0,
        dynamic=True,
        offsets=[
            "x = 4\ny = 0\ntrigger = {\n\thas_country_flag = reveal_branch\n}",
            "x = -2\ny = 0\ntrigger = {\n\thas_country_flag = alt_branch\n}",
        ],
        cancel="is_subject = yes",
        cancel_effect="add_stability = -0.05",
        bypass_effect="set_country_flag = f1_bypassed",
        completion_reward="add_political_power = 25",
    )
    mod.add_focus("tst_tree", created)
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path).get_focus("tst_tree", "TST_f1")
    assert reloaded.dynamic is True
    assert len(reloaded.offsets) == 2
    assert "has_country_flag = reveal_branch" in reloaded.offsets[0]
    assert "has_country_flag = alt_branch" in reloaded.offsets[1]
    assert reloaded.cancel == "is_subject = yes"
    assert reloaded.cancel_effect == "add_stability = -0.05"
    assert reloaded.bypass_effect == "set_country_flag = f1_bypassed"

    # ensure_focus updates modeled fields including clearing them cleanly.
    mod2 = Mod(tmp_path)
    mod2.ensure_focus(
        "tst_tree",
        Focus(
            id="TST_f1",
            x=1,
            y=0,
            dynamic=None,
            offsets=[],
            cancel="",
            cancel_effect="",
            bypass_effect="",
            completion_reward="add_political_power = 25",
        ),
    )
    mod2.save(require_changes=True)
    reloaded2 = Mod(tmp_path).get_focus("tst_tree", "TST_f1")
    assert reloaded2.dynamic is None
    assert reloaded2.offsets == []
    assert reloaded2.cancel == ""
    assert reloaded2.cancel_effect == ""
    assert reloaded2.bypass_effect == ""


def test_focus_offsets_in_place_edit_and_insertion(tmp_path: Path) -> None:
    base = """\
focus_tree = {
	id = t1
	focus = {
		id = f1
		x = 0
		y = 0
		offset = {
			x = 2
			y = 0 # keep me
			trigger = { has_country_flag = a }
		}
	}
}
"""
    path = _write(tmp_path, base)
    mod = Mod(tmp_path)
    mod.update_focus(
        "t1",
        "f1",
        offsets=[
            "x = 6\ny = 0\ntrigger = { has_country_flag = a }",
            "x = 10\ny = 0\ntrigger = { has_country_flag = b }",
        ],
    )
    mod.save()
    written = path.read_text(encoding="utf-8")
    assert "\t\t\tx = 6\n" in written
    assert "\t\t\ty = 0 # keep me\n" in written
    assert "has_country_flag = b" in written
    reloaded = Mod(tmp_path).get_focus("t1", "f1")
    assert len(reloaded.offsets) == 2


# ── 3. Focus.offsets wired into focus_layout.py ──────────────────────────────


def test_newly_authored_focus_with_offsets_passes_visual_overlap_without_raw_block(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_focus_tree("layout_off", "TST")
    # Newly authored focuses have raw_block == "".
    root = Focus(
        id="TST_branch_root",
        x=5,
        y=0,
        offsets=["x = 4\ny = 0\ntrigger = {\n\thas_country_flag = hidden_branch_open\n}"],
    )
    child = Focus(id="TST_branch_child", x=0, y=1, relative_position_id="TST_branch_root")
    hidden = Focus(
        id="TST_hidden_focus",
        x=5,
        y=1,
        allow_branch="has_country_flag = hidden_branch_open",
    )
    assert root.raw_block == ""
    for f in (root, child, hidden):
        mod.add_focus("layout_off", f)

    tree = mod.get_focus_tree("layout_off")
    layout = resolve_focus_positions(tree)
    assert visual_overlap_issues(tree, layout) == []
    mod.assert_no_visual_overlap("layout_off")
    assert not [i for i in validate_focus_tree(tree) if i.code == "visual_overlap"]
    assert not [i for i in mod.validate(stage="build") if i.code == "visual_overlap"]


def test_newly_authored_zero_offset_and_always_drawn_still_report_overlap(tmp_path: Path) -> None:
    # Zero movement offset excuses nothing.
    tree_zero = FocusTree(
        id="t_zero",
        focuses=[
            Focus(
                id="R",
                x=5,
                y=0,
                offsets=["x = 0\ny = 0\ntrigger = { has_country_flag = f }"],
            ),
            Focus(id="C", x=0, y=1, relative_position_id="R"),
            Focus(id="D", x=5, y=1, allow_branch="has_country_flag = f"),
        ],
    )
    layout_zero = resolve_focus_positions(tree_zero)
    assert visual_overlap_issues(tree_zero, layout_zero) == ["D overlaps C at x=5, y=1"]

    # Real offset, but both focuses are always drawn (neither has allow_branch).
    tree_both = FocusTree(
        id="t_both",
        focuses=[
            Focus(
                id="R",
                x=5,
                y=0,
                offsets=["x = 4\ny = 0\ntrigger = { has_country_flag = f }"],
            ),
            Focus(id="C", x=0, y=1, relative_position_id="R"),
            Focus(id="D", x=5, y=1),
        ],
    )
    layout_both = resolve_focus_positions(tree_both)
    assert visual_overlap_issues(tree_both, layout_both) == ["D overlaps C at x=5, y=1"]

    # Variable offset counts as moving.
    tree_var = FocusTree(
        id="t_var",
        focuses=[
            Focus(
                id="R",
                x=5,
                y=0,
                offsets=["x = @shift_x\ntrigger = { has_country_flag = f }"],
            ),
            Focus(id="C", x=0, y=1, relative_position_id="R"),
            Focus(id="D", x=5, y=1, allow_branch="has_country_flag = f"),
        ],
    )
    assert visual_overlap_issues(tree_var, resolve_focus_positions(tree_var)) == []


def test_clearing_offsets_on_loaded_focus_updates_overlap_before_and_after_save(
    tmp_path: Path,
) -> None:
    text = """\
focus_tree = {
	id = t_off
	country = { factor = 0 }
	focus = {
		id = R
		x = 5
		y = 0
		cost = 5
		offset = { x = 4 y = 0 trigger = { has_country_flag = f } }
	}
	focus = { id = C x = 0 y = 1 relative_position_id = R cost = 5 }
	focus = { id = D x = 5 y = 1 cost = 5 allow_branch = { has_country_flag = f } }
}
"""
    _write(tmp_path, text)
    mod = Mod(tmp_path)
    mod.assert_no_visual_overlap("t_off")

    # Clearing offsets must be reflected immediately before save().
    mod.update_focus("t_off", "R", offsets=[])
    with pytest.raises(ValueError, match="D overlaps C"):
        mod.assert_no_visual_overlap("t_off")
    assert [i.focus_id for i in mod.validate(stage="build") if i.code == "visual_overlap"] == ["D"]

    mod.save(require_changes=True)
    reloaded = Mod(tmp_path)
    with pytest.raises(ValueError, match="D overlaps C"):
        reloaded.assert_no_visual_overlap("t_off")


# ── 4. Lossless DNF prerequisite lowering ────────────────────────────────────


def test_lower_dnf_prerequisites_exported_from_hoi4_and_focus() -> None:
    assert hoi4.lower_dnf_prerequisites is focus_lower_dnf_prerequisites


@pytest.mark.parametrize(
    ("clauses", "expected_prereqs"),
    [
        ([], []),
        ([[]], []),
        ([[], ["A"]], []),
        ([["A"]], [["A"]]),
        ([["A", "B", "C"]], [["A"], ["B"], ["C"]]),
        ([["A", "A", "B"]], [["A"], ["B"]]),
        ([["A"], ["B"], ["C"]], [["A", "B", "C"]]),
        ([["A"], ["B"], ["A"]], [["A", "B"]]),
        ([["A"], ["A", "B"]], [["A"]]),
        ([["A", "B"], ["A"]], [["A"]]),
        ([["A", "B"], ["B", "A"]], [["A"], ["B"]]),
        ([["A", "C"], ["B", "C"]], [["A", "B"], ["C"]]),
        ([["C", "A"], ["C", "B"]], [["C"], ["A", "B"]]),
        ([["A", "C"], ["A", "D"], ["B", "C"], ["B", "D"]], [["A", "B"], ["C", "D"]]),
        ([["A", "C", "E"], ["B", "C", "E"]], [["A", "B"], ["C"], ["E"]]),
    ],
)
def test_lower_dnf_factorizable_cases_map_purely_to_cnf(
    clauses: list[list[str]], expected_prereqs: list[list[str]]
) -> None:
    for anchor in (False, True):
        prereqs, trigger = lower_dnf_prerequisites(clauses, visual_anchor=anchor)
        assert prereqs == expected_prereqs
        assert trigger == ""
        _assert_truth_table_equivalent(clauses, prereqs, trigger)


def test_lower_dnf_irreducible_never_flattens_or_of_ands() -> None:
    # [A] OR [B AND C] must NEVER flatten to [[A, B, C]] without trigger or to [[A], [B, C]].
    clauses = [["A"], ["B", "C"]]
    prereqs, trigger = lower_dnf_prerequisites(clauses)
    assert prereqs == []
    assert trigger == (
        "OR = {\n"
        "\thas_completed_focus = A\n"
        "\tAND = {\n"
        "\t\thas_completed_focus = B\n"
        "\t\thas_completed_focus = C\n"
        "\t}\n"
        "}"
    )
    # Explicitly confirm B alone does NOT satisfy [A] OR [B AND C].
    assert not _eval_trigger(trigger, {"A": False, "B": True, "C": False})
    assert not _eval_trigger(trigger, {"A": False, "B": False, "C": True})
    assert _eval_trigger(trigger, {"A": True, "B": False, "C": False})
    assert _eval_trigger(trigger, {"A": False, "B": True, "C": True})
    _assert_truth_table_equivalent(clauses, prereqs, trigger)

    # Optional visual anchor connects all focuses while preserving the exact truth table.
    prereqs_anchor, trigger_anchor = lower_dnf_prerequisites(clauses, visual_anchor=True)
    assert prereqs_anchor == [["A", "B", "C"]]
    assert trigger_anchor == trigger
    _assert_truth_table_equivalent(clauses, prereqs_anchor, trigger_anchor)


@pytest.mark.parametrize(
    ("clauses", "expected_prereqs_no_anchor", "expected_prereqs_anchor"),
    [
        (
            [["A", "B"], ["C", "D"]],
            [],
            [["A", "B", "C", "D"]],
        ),
        (
            [["A", "D"], ["B", "C", "D"]],
            [["D"]],
            [["A", "B", "C"], ["D"]],
        ),
        (
            [["A", "B", "E"], ["A", "B", "F"], ["C", "E"], ["C", "F"]],
            [["E", "F"]],
            [["A", "B", "C"], ["E", "F"]],
        ),
        (
            [["A", "B"], ["A", "C"], ["B", "C"]],
            [],
            [["A", "B", "C"]],
        ),
        (
            [["A"], ["B", "C"], ["D", "E", "F"]],
            [],
            [["A", "B", "C", "D", "E", "F"]],
        ),
    ],
)
def test_lower_dnf_irreducible_and_partially_factorizable_truth_tables(
    clauses: list[list[str]],
    expected_prereqs_no_anchor: list[list[str]],
    expected_prereqs_anchor: list[list[str]],
) -> None:
    prereqs, trigger = lower_dnf_prerequisites(clauses)
    assert prereqs == expected_prereqs_no_anchor
    assert trigger.startswith("OR = {")
    _assert_truth_table_equivalent(clauses, prereqs, trigger)

    prereqs_a, trigger_a = lower_dnf_prerequisites(clauses, visual_anchor=True)
    assert prereqs_a == expected_prereqs_anchor
    assert trigger_a == trigger
    _assert_truth_table_equivalent(clauses, prereqs_a, trigger_a)


def test_lower_dnf_quotes_special_focus_ids_and_validates_inputs() -> None:
    prereqs, trigger = lower_dnf_prerequisites([["focus a"], ["focus b", "focus#c"]])
    assert prereqs == []
    assert 'has_completed_focus = "focus a"' in trigger
    assert 'has_completed_focus = "focus#c"' in trigger
    _assert_truth_table_equivalent([["focus a"], ["focus b", "focus#c"]], prereqs, trigger)

    with pytest.raises(TypeError):
        lower_dnf_prerequisites("FOCUS_A")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        lower_dnf_prerequisites(["FOCUS_A", "FOCUS_B"])  # type: ignore[list-item]
    with pytest.raises(TypeError):
        lower_dnf_prerequisites([[123]])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        lower_dnf_prerequisites([[""]])
    with pytest.raises(ValueError):
        lower_dnf_prerequisites([["   "]])


def test_lower_dnf_round_trip_in_focus_tree(tmp_path: Path) -> None:
    prereqs, trigger = lower_dnf_prerequisites([["F_A", "F_D"], ["F_B", "F_C", "F_D"]])
    tree = FocusTree(
        id="dnf_tree",
        country_tag="TST",
        reset_on_civilwar=False,
        focuses=[
            Focus(id="F_A", x=0, y=0),
            Focus(id="F_B", x=2, y=0),
            Focus(id="F_C", x=4, y=0),
            Focus(id="F_D", x=6, y=0),
            Focus(id="F_JOIN", x=3, y=2, prerequisites=prereqs, available=trigger),
        ],
    )
    rendered = serialize_focus_tree(tree)
    path = _write(tmp_path, rendered)
    reloaded = load_focus_tree(path)
    assert reloaded is not None
    joined = next(f for f in reloaded.focuses if f.id == "F_JOIN")
    assert joined.prerequisites == [["F_D"]]
    assert joined.available == trigger
    assert not validate_focus_tree(reloaded)


# ── 5. Script validation for cancel, cancel_effect, bypass_effect, offsets ───


def test_script_validation_checks_cancel_cancel_effect_bypass_effect_and_offsets(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland")
    mod.create_focus_tree("val_tree", "TST")
    mod.add_focus(
        "val_tree",
        Focus(
            id="TST_val_focus",
            x=0,
            y=0,
            cancel="has_idea = missing_cancel_idea",
            cancel_effect="add_ideas = missing_cancel_effect_idea\nadd_core_of = TST",
            bypass_effect=(
                "add_ideas = missing_bypass_effect_idea\n"
                "recruit_character = TST_bad_runtime_char"
            ),
            offsets=[
                "x = 4\ny = 0\ntrigger = {\n\thas_idea = missing_offset_idea\n}"
            ],
            completion_reward="add_political_power = 10",
        ),
    )

    # Must catch issues BEFORE save() (pending edits) AND after save().
    for phase in ("pending", "saved"):
        issues = mod.validate(stage="build")
        idea_refs = {i.idea_id for i in issues if i.code == "unknown_idea_reference"}
        assert {
            "missing_cancel_idea",
            "missing_cancel_effect_idea",
            "missing_bypass_effect_idea",
            "missing_offset_idea",
        } <= idea_refs, f"{phase}: got {idea_refs}"
        assert any(
            i.code == "country_scope_core_effect" and i.focus_id == "TST_val_focus"
            for i in issues
        ), phase
        assert any(
            i.code == "runtime_recruit_character" and i.focus_id == "TST_val_focus"
            for i in issues
        ), phase
        if phase == "pending":
            mod.save(require_changes=True)
            mod = Mod(tmp_path)


def test_validate_focus_tree_checks_state_refs_and_warnings_in_new_fields() -> None:
    tree = FocusTree(
        id="t_state",
        focuses=[
            Focus(
                id="F_bad",
                x=0,
                y=0,
                cancel="991 = { is_owned_by = ROOT }",
                cancel_effect="992 = { add_core_of = ROOT }\nset_owner = TST",
                bypass_effect="993 = { add_core_of = ROOT }",
                offsets=["x = 4\ny = 0\ntrigger = {\n\t994 = { is_owned_by = ROOT }\n}"],
            )
        ],
    )
    issues = validate_focus_tree(tree, known_state_ids={1, 2})
    bad_states = {i.state_id for i in issues if i.code == "unknown_state_reference"}
    assert bad_states == {991, 992, 993, 994}
    assert any(i.code == "history_set_owner_in_effect" for i in issues)


def test_script_vocabulary_and_scope_checks_cover_new_focus_blocks() -> None:
    vocab = GameScriptVocabulary(
        hoi4_install=Path("/fake"),
        effects={
            "add_political_power": ScriptTokenInfo(
                "add_political_power", "effect", supported_scopes=("COUNTRY",), usage_count=10
            ),
            "set_demilitarized_zone": ScriptTokenInfo(
                "set_demilitarized_zone", "effect", supported_scopes=("STATE",), usage_count=10
            ),
        },
        triggers={
            "has_war": ScriptTokenInfo(
                "has_war", "trigger", supported_scopes=("COUNTRY",), usage_count=10
            ),
            "is_core_of": ScriptTokenInfo(
                "is_core_of", "trigger", supported_scopes=("STATE",), usage_count=10
            ),
        },
        modifiers={},
    )
    text = """\
focus_tree = {
	id = vocab_tree
	focus = {
		id = TST_vocab
		x = 0
		y = 0
		cancel = {
			is_core_of = TST
			bogus_cancel_trigger = yes
		}
		cancel_effect = {
			set_demilitarized_zone = yes
			bogus_cancel_effect = yes
		}
		bypass_effect = {
			set_demilitarized_zone = yes
			bogus_bypass_effect = yes
		}
		offset = {
			x = 4
			y = 0
			trigger = {
				is_core_of = TST
				bogus_offset_trigger = yes
			}
		}
	}
}
"""
    root = parse(text).root
    sources = script_sources(root, "common/national_focus/vocab.txt", "vocab.txt")
    # Expect 4 blocks: cancel, cancel_effect, bypass_effect, offset.trigger
    assert len(sources) == 4
    findings = validate_script_sources(sources, vocab, custom_tokens={})
    messages = [f.message for f in findings]
    codes = [(f.code, f.message) for f in findings]
    assert any("bogus_cancel_trigger" in m for m in messages), codes
    assert any("bogus_cancel_effect" in m for m in messages), codes
    assert any("bogus_bypass_effect" in m for m in messages), codes
    assert any("bogus_offset_trigger" in m for m in messages), codes
    assert sum(1 for f in findings if f.code == "unsupported_effect_scope") == 2, codes
    assert sum(1 for f in findings if f.code == "unsupported_trigger_scope") == 2, codes

    # Valid blocks in COUNTRY scope produce zero findings.
    valid_text = """\
focus_tree = {
	id = vocab_tree
	focus = {
		id = TST_vocab_ok
		x = 0
		y = 0
		cancel = { has_war = yes }
		cancel_effect = { add_political_power = -10 }
		bypass_effect = { add_political_power = 10 }
		offset = {
			x = 4
			y = 0
			trigger = { has_war = yes }
		}
	}
}
"""
    valid_sources = script_sources(parse(valid_text).root, "common/national_focus/ok.txt", "ok.txt")
    assert validate_script_sources(valid_sources, vocab, custom_tokens={}) == []


def test_idea_mutation_collision_detects_cancel_effect_and_bypass_effect(tmp_path: Path) -> None:
    from hoi4 import EventOption

    mod = Mod(tmp_path)
    mod.create_country("TST", "Testland")
    mod.create_idea("tst_cancel_spirit")
    mod.create_idea("tst_bypass_spirit")
    mod.create_focus_tree("coll_tree", "TST")
    mod.add_focus(
        "coll_tree",
        Focus(
            id="TST_coll_focus",
            x=0,
            y=0,
            cancel_effect="add_ideas = tst_cancel_spirit",
            bypass_effect="add_ideas = tst_bypass_spirit",
        ),
    )
    mod.create_event(
        "tst.1",
        title="tst.1.t",
        description="tst.1.d",
        options=[
            EventOption(
                name="tst.1.a",
                effect="add_ideas = tst_cancel_spirit\nadd_ideas = tst_bypass_spirit",
            )
        ],
    )
    issues = mod.validate(stage="build", advice=True)
    collisions = [i for i in issues if i.code == "idea_mutation_collision"]
    assert len(collisions) == 1
    assert "tst_cancel_spirit" in collisions[0].message
    assert "tst_bypass_spirit" in collisions[0].message
