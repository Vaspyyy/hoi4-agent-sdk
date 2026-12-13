"""Regression tests for validation, script analysis, game log, effects, release gate, and website docs."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from hoi4 import (
    BookmarkCountry,
    Country,
    Focus,
    Mod,
    effects,
    parse_hoi4_error_log,
)
from hoi4.compatibility_audit import read_game_version
from hoi4.content_validation import validate_ideology
from hoi4.country_package import CountryPackageReport
from hoi4.diff import unified_diff
from hoi4.ideologies import Ideology
from hoi4.release_gate import measure_unified_diff, run_release_gate
from hoi4.script_references import is_country_tag
from hoi4.validation import VALIDATION_SEVERITIES, validate_country

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _load_website_extractor() -> Any:
    script = REPO_ROOT / "website" / "scripts" / "extract_sdk_data.py"
    spec = importlib.util.spec_from_file_location("extract_sdk_data", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── Game log: #99, #130, #230 ─────────────────────────────────────────────────


def test_game_log_attributes_unicode_runtime_path_line_error(tmp_path: Path) -> None:
    """Issue #99: runtime path:line records with non-ASCII paths are attributed."""
    mod = tmp_path / "mod"
    _write(mod, "events/café.txt", "country_event = {}\n")
    _write(mod, "history/states/1 - São Paulo.txt", "state = { id = 1 }\n")
    log = tmp_path / "error.log"
    log.write_text(
        "[12:00:00][no_game_date][effectimplementation.cpp:5524]: "
        "events/café.txt:24: recruit_character should only happen in "
        "game/history files in order to be executed only at game start\n"
        "[12:00:01][no_game_date][effectimplementation.cpp:5524]: "
        "'history/states/1 - São Paulo.txt:12: set_state_flag': broken\n"
        "[12:00:02][no_game_date][effectimplementation.cpp:5524]: "
        "../outside/café.txt:3: traversal must remain ignored\n",
        encoding="utf-8",
    )

    report = parse_hoi4_error_log(log, mod)

    assert [(entry.relative_path, entry.line) for entry in report.entries] == [
        ("events/café.txt", 24),
        ("history/states/1 - São Paulo.txt", 12),
    ]
    assert report.ignored_entry_count == 1


def test_game_log_name_generation_matches_complete_country_name(tmp_path: Path) -> None:
    """Issue #130: unscoped name-generation errors must not substring-match other countries."""
    mod = tmp_path / "mod"
    _write(mod, "history/countries/GER - Germany.txt", "capital = 1\n")
    _write(mod, "history/countries/ABC - Test_Country.txt", "capital = 2\n")
    log = tmp_path / "error.log"
    log.write_text(
        "[12:00:02][1936.01.01.12][character_manager.cpp:261]: Failed to "
        "generate a name for a character of origins East Germany and for "
        "country East Germany\n"
        "[12:00:03][1936.01.01.12][character_manager.cpp:261]: Failed to "
        "generate a name for a character of origins Test Country and for "
        "country Test Country\n"
        "[12:00:04][1936.01.01.12][character_manager.cpp:261]: Failed to "
        "generate a name for a character in Germany\n",
        encoding="utf-8",
    )

    report = parse_hoi4_error_log(log, mod)

    assert [entry.relative_path for entry in report.entries] == [
        "history/countries/ABC - Test_Country.txt"
    ]
    assert report.unscoped_entry_count == 2


def test_game_log_name_generation_leaves_ambiguous_country_names_unscoped(
    tmp_path: Path,
) -> None:
    """Issue #130: duplicate country display names remain unscoped instead of guessing."""
    mod = tmp_path / "mod"
    _write(mod, "history/countries/AAA - Union.txt", "capital = 1\n")
    _write(mod, "history/countries/BBB - Union.txt", "capital = 2\n")
    log = tmp_path / "error.log"
    log.write_text(
        "[12:00:02][1936.01.01.12][character_manager.cpp:261]: Failed to "
        "generate a name for a character of origins Union and for country Union\n",
        encoding="utf-8",
    )

    report = parse_hoi4_error_log(log, mod)

    assert not report.entries
    assert report.unscoped_entry_count == 1


def test_game_log_parses_first_record_with_utf8_bom_oneshot_and_incremental(
    tmp_path: Path,
) -> None:
    """Issue #230: leading UTF-8 BOM must not hide record 1 in one-shot or incremental mode."""
    mod_root = tmp_path / "mod"
    _write(mod_root, "common/ideas/OWN_ideas.txt", "ideas = { country = { } }\n")

    first = (
        b'[12:00:00][no_game_date][persistent.cpp:67]: Error in file: '
        b'"common/ideas/OWN_ideas.txt" near line: 5\n'
    )
    second = (
        b'[12:00:01][no_game_date][persistent.cpp:67]: Error in file: '
        b'"common/ideas/OWN_ideas.txt" near line: 9\n'
    )

    log_path = tmp_path / "error.log"
    log_path.write_bytes(b"\xef\xbb\xbf" + first)

    report = parse_hoi4_error_log(log_path, mod_root)
    assert len(report.entries) == 1
    assert report.entries[0].relative_path == "common/ideas/OWN_ideas.txt"
    assert report.entries[0].line == 5
    assert [issue.code for issue in Mod(mod_root).validate_game_log(log_path)] == [
        "game_log_error"
    ]
    assert not run_release_gate(mod_root, min_probes=0, error_log=log_path).success

    # Incremental mode with BOM: first record flushed once second header arrives.
    log_path.write_bytes(b"\xef\xbb\xbf" + first)
    pending_first = parse_hoi4_error_log(log_path, mod_root, incremental=True)
    assert pending_first.entries == ()
    assert pending_first.next_offset == 0

    log_path.write_bytes(b"\xef\xbb\xbf" + first + second)
    incremental = parse_hoi4_error_log(log_path, mod_root, incremental=True)
    assert [entry.line for entry in incremental.entries] == [5]
    assert incremental.next_offset == 3 + len(first)
    tail = parse_hoi4_error_log(log_path, mod_root, start_offset=incremental.next_offset)
    assert [entry.line for entry in incremental.entries + tail.entries] == [5, 9]


# ── Pending states in validation: #109, #265, #403 ────────────────────────────


def _setup_mod_with_state_and_map(tmp_path: Path) -> Mod:
    root = tmp_path / "mod"
    _write(
        root,
        "map/definition.csv",
        (
            "0;0;0;0;land;false;unknown;0\n"
            "1;10;10;10;land;false;plains;1\n"
            "2;20;20;20;land;false;plains;1\n"
            "3;30;30;30;land;false;plains;1\n"
        ),
    )
    _write(
        root,
        "history/states/1-Base.txt",
        "state = {\n"
        "\tid = 1\n"
        '\tname = "STATE_1"\n'
        "\tmanpower = 1000\n"
        "\tstate_category = town\n"
        "\thistory = {\n"
        "\t\towner = BAS\n"
        "\t\tadd_core_of = BAS\n"
        "\t}\n"
        "\tprovinces = { 1 2 }\n"
        "}\n",
    )
    _write(root, "common/country_tags/00_countries.txt", 'BAS = "countries/Base.txt"\n')
    _write(root, "common/countries/Base.txt", "color = { 100 100 100 }\n")
    _write(root, "history/countries/BAS - Base.txt", "capital = 1\n")
    return Mod(root)


def test_validate_and_validate_effect_recognize_pending_split_and_created_states(
    tmp_path: Path,
) -> None:
    """Issues #109, #265, #403: pending states created/split before save are known to validation."""
    mod = _setup_mod_with_state_and_map(tmp_path)
    # Warm state_index cache before mutating states.
    assert [entry["id"] for entry in mod.state_index()] == [1]

    with mod.transaction():
        created = mod.create_state(
            [3],
            name="New Territory",
            owner="TST",
            cores=["TST"],
            state_id=2,
        )
        split = mod.split_state(1, [2], name="Split Province", owner="SPL", cores=["SPL"])
        mod.create_country("TST", name="Testland", capital=created.id)
        mod.create_country("SPL", name="Splitland", capital=split.id)
        mod.create_focus_tree("TST_tree", "TST")
        mod.add_focus(
            "TST_tree",
            Focus(
                id="TST_develop_new_state",
                completion_reward=(
                    f"{created.id} = {{ add_extra_state_shared_building_slots = 1 }}\n"
                    f"{split.id} = {{ add_extra_state_shared_building_slots = 1 }}\n"
                    f"start_civil_war = {{ ideology = fascism capital = {created.id} }}"
                ),
            ),
        )
        mod.create_event(
            "spl.1",
            immediate=effects.spawn_civil_war_with_focus_tree(
                "democratic",
                "TST_tree",
                capital=split.id,
            ),
        )

        issues = mod.validate(stage="build")
        codes = {issue.code for issue in issues}
        assert "capital_ref" not in codes
        assert "unknown_state_reference" not in codes
        assert "civil_war_capital_ref" not in codes

        effect_issues = mod.validate_effect(
            effects.spawn_civil_war_with_focus_tree(
                "democratic",
                "TST_tree",
                capital=split.id,
            )
        )
        assert "civil_war_capital_ref" not in {issue.code for issue in effect_issues}


# ── Digit-like Unicode tokens: #143 ───────────────────────────────────────────


def test_validate_country_history_survives_unicode_digit_like_capital(
    tmp_path: Path,
) -> None:
    """Issue #143: non-ASCII digit-like tokens like U+00B2 must not crash capital validation."""
    mod_root = tmp_path / "mod"
    _write(mod_root, "common/country_tags/00_countries.txt", 'TST = "countries/Test.txt"\n')
    _write(mod_root, "common/countries/Test.txt", "color = { 10 20 30 }\n")
    _write(mod_root, "history/countries/TST - Test.txt", "capital = \u00b2\n")
    _write(
        mod_root,
        "common/national_focus/tst.txt",
        "focus_tree = {\n"
        "\tid = tst_tree\n"
        "\tcountry = { factor = 0 modifier = { add = 10 tag = TST } }\n"
        "\tfocus = {\n"
        "\t\tid = TST_f1\n"
        "\t\tx = 0\n"
        "\t\ty = 0\n"
        "\t\tcost = 5\n"
        "\t\tcompletion_reward = {\n"
        "\t\t\t\u00b2 = { add_core_of = TST }\n"
        "\t\t\tstart_civil_war = { ideology = democratic capital = \u00b2 }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )

    issues = Mod(mod_root).validate(stage="build")
    assert isinstance(issues, list)


# ── Digit-leading country tags: #149 (and scope part of #406) ─────────────────


def test_digit_leading_tags_are_recognized_by_script_references_and_scopes(
    tmp_path: Path,
) -> None:
    """Issues #149 and scope portion of #406: digit-leading tags work as country scopes."""
    mod = Mod(tmp_path / "mod")
    suggested = mod.suggest_tags("7th Army", count=5)
    assert suggested
    for tag in suggested:
        mod.create_country(tag, f"Test {tag}")
        assert is_country_tag(tag), (
            f"suggest_tags() returned {tag!r} and create_country() accepted it, "
            "but script_references.is_country_tag() rejected it"
        )

    # All-digit numbers remain state IDs, never country tags.
    assert not is_country_tag("123")
    assert is_country_tag("1AB")
    assert is_country_tag("3RD")

    mod.create_country("1AB", name="Alpha", capital=5)
    mod.create_country("AAB", name="Beta", capital=5)
    letter_codes = {
        issue.code for issue in mod.validate_effect("AAB = { add_core_of = 5 }")
    }
    digit_codes = {
        issue.code for issue in mod.validate_effect("1AB = { add_core_of = 5 }")
    }
    assert "country_scope_core_effect" in letter_codes
    assert digit_codes == letter_codes

    # Three-digit state scope must still resolve as STATE (no country_scope_core_effect or unknown tag).
    state_codes = {
        issue.code for issue in mod.validate_effect("115 = { add_core_of = 1AB }")
    }
    assert "country_scope_core_effect" not in state_codes
    assert "unknown_country_scope" not in state_codes

    # Chained state.owner scope still resolves to COUNTRY, not mistaken for country tag.
    chained_codes = {
        issue.code for issue in mod.validate_effect("115.owner = { add_core_of = 1AB }")
    }
    assert "country_scope_core_effect" in chained_codes


# ── Effects iterator materialization: #153 ────────────────────────────────────


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_revolt_effect_builders_materialize_and_guard_iterators() -> None:
    """Issue #153: empty iterators raise ValueError and non-empty iterators are not exhausted."""
    with pytest.raises(ValueError, match="at least one state ID"):
        effects.spawn_revolution("SLV", (state for state in ()))

    with pytest.raises(ValueError, match="at least one state ID"):
        effects.convert_existing_or_spawn_revolt("SLV", (state for state in ()))

    with pytest.raises(ValueError, match="at least two idea IDs"):
        effects.upgrade_idea_chain(idea for idea in ("only_one",))

    # Non-empty one-shot generator must populate both if and else branches.
    revolt_script = effects.convert_existing_or_spawn_revolt(
        "SLV",
        (state for state in (10, 11)),
        manpower=1000,
        units=(unit for unit in ('division = "name = \\"1st\\" start_experience_factor = 0.2"',)),
    )
    assert revolt_script.count("transfer_state = 10") == 2
    assert revolt_script.count("transfer_state = 11") == 2
    assert revolt_script.count("create_unit") == 2


# ── Release gate: #158 and #255 ───────────────────────────────────────────────


def test_release_gate_idea_probe_preserves_valid_icons_without_modifier(
    tmp_path: Path,
) -> None:
    """Issue #158: idea probe does not invent an unresolvable _sdk_gate sprite."""
    root = tmp_path / "mod"
    _write(
        root,
        "common/ideas/00_test.txt",
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tresearch_spirit = {\n"
        "\t\t\tresearch_bonus = { infantry_weapons = 0.1 }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    _write(
        root,
        "interface/test.gfx",
        "spriteTypes = {\n"
        "\tspriteType = {\n"
        '\t\tname = "GFX_idea_generic_political_support"\n'
        '\t\ttexturefile = "gfx/interface/ideas/generic.dds"\n'
        "\t}\n"
        "}\n",
    )

    report = run_release_gate(
        root,
        validate_icons=True,
        required_probes=("idea",),
        min_probes=1,
    )
    idea_probe = next(probe for probe in report.probes if probe.name == "idea")
    assert idea_probe.status == "passed", idea_probe.reason

    # Also test an idea with neither modifier nor research_bonus (uses removal_cost).
    root2 = tmp_path / "mod2"
    _write(
        root2,
        "common/ideas/00_test.txt",
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\teffect_only_spirit = {\n"
        "\t\t\ton_add = { add_political_power = 10 }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    _write(
        root2,
        "interface/test.gfx",
        "spriteTypes = {\n"
        "\tspriteType = {\n"
        '\t\tname = "GFX_idea_generic_political_support"\n'
        '\t\ttexturefile = "gfx/interface/ideas/generic.dds"\n'
        "\t}\n"
        "}\n",
    )
    report2 = run_release_gate(
        root2,
        validate_icons=True,
        required_probes=("idea",),
        min_probes=1,
    )
    idea_probe2 = next(probe for probe in report2.probes if probe.name == "idea")
    assert idea_probe2.status == "passed", idea_probe2.reason


def test_measure_unified_diff_counts_deleted_lua_comments_and_plus_content() -> None:
    """Issue #255: content lines starting with '-- ' or '++ ' inside hunks are counted."""
    original = (
        'NDefines.NGame.START_DATE = "1936.1.1.12"\n'
        "-- an old date override\n"
    )
    modified = 'NDefines.NGame.START_DATE = "1936.1.1.12"\n'
    diff = unified_diff(original, modified, "common/defines/zz_dates.lua")
    assert "\n--- an old date override\n" in diff

    stats = measure_unified_diff(diff)
    assert stats.deletions == 1
    assert stats.additions == 0
    assert stats.changed_lines == 1
    assert stats.files == ("common/defines/zz_dates.lua",)

    # Multi-file diff where file 1 deletes "-- comment" and file 2 adds "++ marker".
    diff2 = unified_diff("a\n", "a\n++ marker\n", "common/defines/other.lua")
    combined = measure_unified_diff(diff + diff2)
    assert combined.files == ("common/defines/zz_dates.lua", "common/defines/other.lua")
    assert combined.deletions == 1
    assert combined.additions == 1
    assert combined.changed_lines == 2
    assert combined.hunks == 2


# ── Content validation: #160, #318, #194, #310, #235, #362 ────────────────────


def test_created_ideology_and_dynamic_modifier_ids_agree_with_validation(
    tmp_path: Path,
) -> None:
    """Issues #160 and #318: IDs accepted by require_script_id pass content validation."""
    mod = Mod(tmp_path / "mod")
    mod.create_ideology("4th_international", color=(10, 20, 30))
    mod.create_ideology("1st_ideology", color=(40, 50, 60))
    mod.create_dynamic_modifier("2front_bonus", modifier={"stability_factor": 0.1})
    mod.create_dynamic_modifier("1st_modifier")

    codes = {issue.code for issue in mod.validate(stage="build")}
    assert "invalid_ideology_id" not in codes
    assert "invalid_dynamic_modifier_id" not in codes


def test_validate_ideology_reports_non_integer_color_channels_without_crashing(
    tmp_path: Path,
) -> None:
    """Issues #194 and #310: non-integer colour channels report invalid_ideology_color."""
    ideology = Ideology(id="custom", color=("a", "b", "c"))  # type: ignore[arg-type]
    issues = validate_ideology(ideology)
    assert [issue.code for issue in issues] == ["invalid_ideology_color"]

    bool_ideology = Ideology(id="bool_color", color=(True, 0, 0))  # type: ignore[arg-type]
    assert [issue.code for issue in validate_ideology(bool_ideology)] == [
        "invalid_ideology_color"
    ]

    mod = Mod(tmp_path)
    mod.create_ideology("bad_colour", color=("red", "green", "blue"))  # type: ignore[arg-type]
    mod_issues = mod.validate(stage="build")
    assert "invalid_ideology_color" in {issue.code for issue in mod_issues}


def test_bookmark_warnings_set_bookmark_name_and_support_id_suppression(
    tmp_path: Path,
) -> None:
    """Issues #235 and #362: bookmark warnings populate bookmark_name for code:ID suppression."""
    mod = Mod(tmp_path)
    mod.create_country("AAA", name="Alpha", capital=1)
    mod.create_bookmark(
        "BM_FIRST",
        date="1936.1.1.12",
        default_country="ZZZ",
        countries=[
            BookmarkCountry(tag="AAA", history="BM_AAA_HIST_1"),
            BookmarkCountry(tag="AAA", history="BM_AAA_HIST_2"),
        ],
    )
    mod.create_bookmark(
        "BM_SECOND",
        date="1939.1.1.12",
        default_country="YYY",
        countries=[
            BookmarkCountry(tag="AAA", history="BM_AAA_HIST_1"),
            BookmarkCountry(tag="AAA", history="BM_AAA_HIST_2"),
        ],
    )

    unfiltered_missing = [
        issue
        for issue in mod.validate(stage="build")
        if issue.code == "bookmark_default_country_missing"
    ]
    assert {issue.bookmark_name for issue in unfiltered_missing} == {
        "BM_FIRST",
        "BM_SECOND",
    }

    suppressed_missing = [
        issue
        for issue in mod.validate(
            stage="build",
            suppress=["bookmark_default_country_missing:BM_FIRST"],
        )
        if issue.code == "bookmark_default_country_missing"
    ]
    assert [issue.bookmark_name for issue in suppressed_missing] == ["BM_SECOND"]

    suppressed_dup = [
        issue
        for issue in mod.validate(
            stage="build",
            suppress=["duplicate_bookmark_country_variant:BM_FIRST"],
        )
        if issue.code == "duplicate_bookmark_country_variant"
    ]
    assert [issue.bookmark_name for issue in suppressed_dup] == ["BM_SECOND"]


# ── Pending non-string icons & non-numeric popularities: #311 & #239 defense ──


def test_pending_non_string_decision_and_category_icons_do_not_crash_validate(
    tmp_path: Path,
) -> None:
    """Issue #311: non-string decision/category icons must not raise AttributeError."""
    mod = Mod(tmp_path)
    _write(
        tmp_path,
        "interface/icons.gfx",
        'spriteTypes = { spriteType = { name = "GFX_decision_valid" texturefile = "gfx/a.dds" } }\n',
    )
    mod.create_decision_category("test_category", icon=7)  # type: ignore[arg-type]
    mod.create_decision("test_category", "test_decision", icon=5)  # type: ignore[arg-type]

    issues = mod.validate(stage="build", validate_icons=True)
    assert isinstance(issues, list)
    assert "unknown_decision_icon" in {issue.code for issue in issues}


def test_validate_country_handles_non_numeric_popularities_without_crashing() -> None:
    """Defensive guard in validate_country() for non-numeric popularities (part of #239)."""
    country = Country(
        tag="ABC",
        name="Abc",
        popularities={"democratic": "sixty"},  # type: ignore[dict-item]
    )
    issues = validate_country(country)
    assert "country_popularity_sum" in {issue.code for issue in issues}


# ── Legacy national_ideas & content liveness: #352, #355, #356, #404 ──────────


def test_national_ideas_are_validated_and_indexed_like_ideas_folder(
    tmp_path: Path,
) -> None:
    """Issue #352: common/national_ideas/*.txt receives full validation and liveness lines."""
    game = tmp_path / "game"
    _write(
        game,
        "documentation/effects_documentation.md",
        "# Effects\n## add_ideas\n* Supported Scopes: country\n"
        "## add_core_of\n* Supported Scopes: state\n",
    )
    _write(
        game,
        "documentation/triggers_documentation.md",
        "# Triggers\n## has_country_flag\n* Supported Scopes: country\n",
    )
    _write(
        game,
        "documentation/modifiers_documentation.md",
        "# Modifiers\n## political_power_gain\n* Categories: country\n",
    )

    mod_root = tmp_path / "mod"
    idea_template = (
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\t__IDEA_ID__ = {\n"
        "\t\t\tavailable = { has_country_flag = ready_flag }\n"
        "\t\t\ton_add = {\n"
        "\t\t\t\tadd_core_of = ABC\n"
        "\t\t\t\tbogus_unknown_effect = yes\n"
        "\t\t\t}\n"
        "\t\t\tmodifier = { bogus_unknown_modifier = 0.5 }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )
    for folder, idea_id in (
        ("ideas", "ABC_modern_spirit"),
        ("national_ideas", "ABC_legacy_spirit"),
    ):
        _write(
            mod_root,
            f"common/{folder}/{folder}.txt",
            idea_template.replace("__IDEA_ID__", idea_id),
        )

    mod = Mod(mod_root, hoi4_install=game)
    assert set(mod.list_ideas()) == {"ABC_modern_spirit", "ABC_legacy_spirit"}

    issues = mod.validate(stage="build")
    by_code_and_dir = {
        (issue.code, Path(issue.file_path).parent.name)
        for issue in issues
        if issue.file_path
    }
    for code in (
        "country_scope_core_effect",
        "unknown_effect_token",
        "unknown_modifier_token",
    ):
        assert (code, "ideas") in by_code_and_dir
        assert (code, "national_ideas") in by_code_and_dir

    liveness = mod.analyze_content_liveness()
    ungranted_lines = {
        issue.idea_id: issue.line
        for issue in liveness.findings
        if issue.code == "ungranted_idea"
    }
    assert ungranted_lines["ABC_modern_spirit"] == 3
    assert ungranted_lines["ABC_legacy_spirit"] == 3


def test_liveness_respects_pending_removal_of_starting_idea(tmp_path: Path) -> None:
    """Issue #355: update_country(ideas=[]) must not be masked by stale raw_history."""
    _write(tmp_path, "common/country_tags/00_countries.txt", 'ABC = "countries/Abcland.txt"\n')
    _write(tmp_path, "common/countries/Abcland.txt", "color = { 1 2 3 }\n")
    _write(
        tmp_path,
        "history/countries/ABC - Abcland.txt",
        "capital = 1\nadd_ideas = { ABC_spirit }\n",
    )
    _write(tmp_path, "common/ideas/abc.txt", "ideas = { country = { ABC_spirit = { } } }\n")

    mod = Mod(tmp_path)
    assert "ABC_spirit" in mod.analyze_content_liveness().granted_ideas

    mod.update_country("ABC", ideas=[])

    pending = mod.analyze_content_liveness()
    assert "ABC_spirit" in pending.ungranted_ideas
    assert "ABC_spirit" not in pending.granted_ideas

    mod.save(require_changes=True)
    reloaded = Mod(tmp_path).analyze_content_liveness()
    assert "ABC_spirit" in reloaded.ungranted_ideas


def test_focus_liveness_checks_each_tree_independently_and_keeps_shared_focuses(
    tmp_path: Path,
) -> None:
    """Issue #356: duplicate focus IDs in separate trees do not mask cycles."""
    mod = Mod(tmp_path)
    mod.create_focus_tree("first_tree", "AAA")
    mod.add_focus("first_tree", Focus(id="shared_id", requires="first_cycle"))
    mod.add_focus("first_tree", Focus(id="first_cycle", requires="shared_id"))
    mod.create_focus_tree("second_tree", "BBB")
    mod.add_focus("second_tree", Focus(id="shared_id"))

    report = mod.analyze_content_liveness()

    assert "first_cycle" in report.unreachable_focuses
    assert "shared_id" in report.unreachable_focuses
    assert "shared_id" in report.reachable_focuses
    assert any(
        finding.code == "unreachable_focus" and finding.focus_id == "first_cycle"
        for finding in report.findings
    )
    assert any(
        finding.code == "unreachable_focus"
        and finding.focus_id == "shared_id"
        and finding.focus_tree_id == "first_tree"
        for finding in report.findings
    )

    # Shared focuses in kind == "file" files still satisfy prerequisites in focus trees.
    shared_root = tmp_path / "shared_mod"
    _write(
        shared_root,
        "common/national_focus/shared_branch.txt",
        "shared_focus = { id = SH_root x = 0 y = 0 cost = 5 }\n"
        "shared_focus = { id = SH_child x = 0 y = 1 cost = 5 prerequisite = { focus = SH_root } }\n",
    )
    _write(
        shared_root,
        "common/national_focus/tree_a.txt",
        "focus_tree = {\n"
        "\tid = tree_a\n"
        "\tcountry = { factor = 0 }\n"
        "\tfocus = { id = A_after_shared x = 0 y = 2 cost = 5 prerequisite = { focus = SH_child } }\n"
        "}\n",
    )
    shared_report = Mod(shared_root).analyze_content_liveness()
    assert shared_report.unreachable_focuses == ()
    assert {"SH_root", "SH_child", "A_after_shared"} <= set(shared_report.reachable_focuses)


def test_strategic_region_localisation_is_not_reported_unused_before_or_after_save(
    tmp_path: Path,
) -> None:
    """Issue #404: STRATEGICREGION_<id> and custom region names are treated as used loc."""
    game = tmp_path / "game"
    _write(
        game,
        "map/definition.csv",
        "0;0;0;0;land;false;unknown;0\n"
        "1;10;10;10;land;false;plains;1\n"
        "2;20;20;20;land;false;plains;1\n",
    )
    _write(
        game,
        "map/strategicregions/1-Land.txt",
        'strategic_region={\n'
        '\tid=1\n'
        '\tname="STRATEGICREGION_1"\n'
        '\tprovinces={ 1 2 }\n'
        '\tweather={\n'
        '\t\tperiod={\n'
        '\t\t\tbetween={ 0.0 30.0 }\n'
        '\t\t\ttemperature={ -5.0 5.0 }\n'
        '\t\t}\n'
        '\t}\n'
        '}\n',
    )
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(
        mod_root,
        "map/strategicregions/99-Custom.txt",
        'strategic_region={\n\tid=99\n\tname="CUSTOM_REGION_LOC_KEY"\n\tprovinces={ 1 }\n}\n',
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.set_loc("CUSTOM_REGION_LOC_KEY", "Custom Region")
    region = mod.create_strategic_region("Eastern Hills", [2])
    expected_key = f"STRATEGICREGION_{region.id}"
    assert region.name == expected_key
    assert mod.get_loc(expected_key) == "Eastern Hills"

    before_save = mod.analyze_content_liveness()
    assert expected_key not in before_save.unused_localization
    assert "CUSTOM_REGION_LOC_KEY" not in before_save.unused_localization

    mod.save(require_changes=True)
    reloaded = Mod(mod_root, hoi4_install=game)
    after_save = reloaded.analyze_content_liveness()
    assert expected_key not in after_save.unused_localization
    assert "CUSTOM_REGION_LOC_KEY" not in after_save.unused_localization

    release_issues = reloaded.validate(stage="release")
    assert not [
        issue
        for issue in release_issues
        if issue.code == "unused_localization" and expected_key in issue.message
    ]


# ── Website & API checker: #119, #120, #217 ───────────────────────────────────


def test_field_kit_page_uses_only_existing_mod_methods_and_report_attributes(
    tmp_path: Path,
) -> None:
    """Issue #119: FieldKitPage.tsx only emits existing Mod methods and report attributes."""
    page = REPO_ROOT / "website" / "src" / "pages" / "FieldKitPage.tsx"
    text = page.read_text(encoding="utf-8")

    mod_calls = sorted(set(re.findall(r"\b(?:mod|Mod)\.([A-Za-z_][A-Za-z0-9_]*)\s*\(", text)))
    assert mod_calls
    assert [name for name in mod_calls if not hasattr(Mod, name)] == []

    report_attrs = sorted(set(re.findall(r"\breport\.([A-Za-z_][A-Za-z0-9_]*)", text)))
    assert report_attrs
    assert [name for name in report_attrs if not hasattr(CountryPackageReport, name)] == []

    # Verify scripts/check_removed_api_names.py passes on the repo and flags stale TSX code.
    result = subprocess.run(
        [sys.executable, "scripts/check_removed_api_names.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    bad_tsx = tmp_path / "Bad.tsx"
    bad_tsx.write_text(
        "const code = `mod." + "upsert_focus" + "('t', f)`;\n",
        encoding="utf-8",
    )
    bad_result = subprocess.run(
        [sys.executable, "scripts/check_removed_api_names.py", str(bad_tsx)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_result.returncode == 1
    assert "upsert_focus" in bad_result.stdout


def test_website_validation_catalog_matches_documented_severities() -> None:
    """Issue #120: extract_catalogs() preserves error/warning/info severities and suppressibility."""
    extractor = _load_website_extractor()
    codes = extractor.extract_catalogs()["validationCodes"]
    assert codes

    wrong_severity = [
        (entry["code"], entry["severity"], VALIDATION_SEVERITIES[entry["code"]])
        for entry in codes
        if entry["severity"] != VALIDATION_SEVERITIES[entry["code"]]
    ]
    assert wrong_severity == []

    wrong_suppressible = [
        (entry["code"], entry["suppressible"], VALIDATION_SEVERITIES[entry["code"]])
        for entry in codes
        if entry["suppressible"] != (VALIDATION_SEVERITIES[entry["code"]] != "error")
    ]
    assert wrong_suppressible == []
    assert any(entry["severity"] == "info" for entry in codes)


def test_website_published_docs_rewrite_all_relative_links() -> None:
    """Issue #217: all relative links across extracted docs resolve to site routes or repo URLs."""
    extractor = _load_website_extractor()
    docs = extractor.extract_docs()
    slugs = {doc["slug"] for doc in docs}
    assert "validation" in slugs
    assert "internals-script-scopes" in slugs
    assert "internals-sections" in slugs
    assert "internals-disk-cache" in slugs

    api = next(doc for doc in docs if doc["slug"] == "api")
    val_link = re.search(r"\[validation\.md\]\(([^)]+)\)", api["markdown"])
    assert val_link is not None
    assert val_link.group(1) == "/docs/validation"

    unrewritten: list[tuple[str, str]] = []
    for doc in docs:
        for match in re.finditer(r"\[([^\]]+)\]\(([^)]+)\)", doc["markdown"]):
            target = match.group(2)
            if not target.startswith(("http://", "https://", "#", "mailto:", "/")):
                unrewritten.append((doc["slug"], match.group(0)))
    assert unrewritten == []


@pytest.mark.parametrize(
    "payload",
    [
        '["1.15.0"]',
        '"1.15.0"',
        "null",
        "123",
        "true",
    ],
)
def test_read_game_version_rejects_non_object_launcher_settings(
    tmp_path: Path, payload: str
) -> None:
    """Issue #236: non-object launcher-settings.json raises ValueError with path and version."""
    settings_path = tmp_path / "launcher-settings.json"
    settings_path.write_text(payload, encoding="utf-8")

    with pytest.raises(ValueError, match="version") as exc_info:
        read_game_version(tmp_path)
    assert str(settings_path) in str(exc_info.value)


def test_read_game_version_ignores_non_string_version_values(tmp_path: Path) -> None:
    """Issue #236: non-string rawVersion/version entries fall back or raise ValueError."""
    settings_path = tmp_path / "launcher-settings.json"
    settings_path.write_text('{"rawVersion": 123, "version": " 1.15.4 "}', encoding="utf-8")
    assert read_game_version(tmp_path) == "1.15.4"

    settings_path.write_text('{"rawVersion": ["1.15.4"], "version": null}', encoding="utf-8")
    with pytest.raises(ValueError, match="version") as exc_info:
        read_game_version(tmp_path)
    assert str(settings_path) in str(exc_info.value)
