"""Regression tests for the states, bookmarks, and ideologies issue batch.

Covers:
- #66 (verified already fixed: bookmark country-list replacement & empty list)
- #117 / #316 (rejected update_ideology does not leak vanilla override)
- #124 (require_bookmark_date rejects non-ASCII Unicode digits)
- #138 / #218 / #288 (moving bookmark across files preserves target slots & indentation)
- #142 / #276 / #363 (update_state(history=...) replaces modeled fields cleanly)
- #161 (copied BookmarkCountry models serialize current field values)
- #181 (inserting into comment-only state blocks preserves comments)
- #182 / #333 (state_index reflects pending created/split/updated states and cache invalidation before save)
- #196 (clearing is_demilitarized_zone on a session-created state persists)
- #215 (appending a statement to a state block keeps trailing whitespace on previous line)
- #224 (bookmark updates reject bookkeeping fields with documented TypeError)
- #228 (clearing ideology mappings retains comments and unmodeled nested blocks)
- #244 (create_bookmark rejects empty and whitespace-only names)
- #290 (owned subset: bookmarks & ideologies avoid double indentation on raw_block)
- #315 (update_state add_cores matches existing cores case-insensitively)
- #319 (updating an ideology colour preserves rgb tag and internal comments)
- #332 (bookmark repeated scalar/block assignments update the effective last entry)
- #340 (update_bookmark(countries=...) persists reordered loaded countries)
- #346 (unknown ideology ai_behavior is rejected instead of silently dropping existing flag)
- #382 (victory_points patching matches by pair identity and preserves comments)
- #394 (state core patching matches by value and preserves comments/positions)
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from hoi4 import BookmarkCountry, Focus, Mod, ReadOnlyError, effects
from hoi4.bookmarks import (
    Bookmark,
    load_bookmarks_file,
    require_bookmark_date,
    serialize_bookmark,
    serialize_bookmarks_file,
)
from hoi4.content_validation import validate_bookmark
from hoi4.ideologies import load_ideologies_file, serialize_ideologies_file
from hoi4.parser import parse_pdx
from hoi4.states import read_state, serialize_state


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ── #66 (verified fixed) ─────────────────────────────────────────────────


def test_issue_66_update_bookmark_countries_empty_and_rejection_preserve_pending(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path,
        "common/bookmarks/start.txt",
        "bookmarks = {\n"
        "\tbookmark = {\n"
        "\t\tname = TEST_START\n"
        "\t\tdate = 1936.1.1.12\n"
        '\t\t"GER" = { history = GER_DESC }\n'
        "\t\teffect = { randomize_weather = 22345 }\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.set_loc("TEST_START", "Test Start")

    with pytest.raises(ValueError):
        mod.update_bookmark("TEST_START", countries=[BookmarkCountry(tag="not-a-tag")])
    # Unrelated pending localization edit still previews cleanly.
    assert "TEST_START" in mod.preview()

    mod.update_bookmark("TEST_START", countries=[])
    assert mod.preview() != ""
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    reloaded = Mod(tmp_path)
    assert reloaded.get_bookmark("TEST_START").countries == []
    assert reloaded.get_loc("TEST_START") == "Test Start"


# ── #117 / #316: Rejected ideology update must not leak vanilla override ─


VANILLA_IDEOLOGIES = (
    "ideologies = {\n"
    "\tdemocratic = {\n"
    "\t\tcolor = { 10 20 30 }\n"
    "\t\ttypes = {\n"
    "\t\t\tliberalism = { }\n"
    "\t\t}\n"
    "\t}\n"
    "}\n"
)


def test_issue_117_rejected_update_ideology_does_not_leak_vanilla_ideology(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    game_root = tmp_path / "game"
    _write(game_root, "common/ideologies/00_ideologies.txt", VANILLA_IDEOLOGIES)
    mod = Mod(mod_root, hoi4_install=game_root)

    with pytest.raises(ValueError, match=r"Output path escapes mod root"):
        mod.update_ideology("democratic", color=(1, 2, 3), path="../outside.txt")

    assert mod.list_ideologies() == []
    assert mod.get_ideology("democratic", include_vanilla=False, default=None) is None
    assert mod.get_ideology("democratic").is_vanilla is True
    with pytest.raises(ReadOnlyError):
        mod.delete_ideology("democratic")


def test_issue_117_and_316_rejected_update_ideology_not_written_by_save(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    game_root = tmp_path / "game"
    _write(game_root, "common/ideologies/00_ideologies.txt", VANILLA_IDEOLOGIES)
    mod = Mod(mod_root, hoi4_install=game_root)

    # Staging another ideology before the failing update (issue #316)
    mod.create_ideology("custom_ideo", color=(4, 5, 6))
    with pytest.raises(ValueError, match=r"Output path escapes mod root"):
        mod.update_ideology("democratic", color=(1, 2, 3), path="../outside.txt")

    mod.save(require_changes=True)
    written = (mod_root / "common/ideologies/00_mod_ideologies.txt").read_text(encoding="utf-8")
    parse_pdx(written)
    assert "custom_ideo" in written
    assert "democratic" not in written
    assert mod.list_ideologies(include_vanilla=False) == ["custom_ideo"]
    assert mod.get_ideology("democratic").is_vanilla is True


# ── #124: require_bookmark_date rejects non-ASCII digits ─────────────────


@pytest.mark.parametrize(
    "bad_date",
    ["١٩٣٦.١.١", "١٩٣٦.١.١.١٢", "１９３６.１.１", "1936.١.1", "1936.1.1.１２"],
)
def test_issue_124_bookmark_date_rejects_non_ascii_digits(bad_date: str) -> None:
    with pytest.raises(ValueError):
        require_bookmark_date(bad_date)
    issues = validate_bookmark(Bookmark(name="BM", date=bad_date))
    assert any(issue.code == "invalid_bookmark_date" for issue in issues)


def test_issue_124_set_bookmark_date_range_rejects_unicode_digits(tmp_path: Path) -> None:
    mod = Mod(tmp_path / "mod")
    with pytest.raises(ValueError):
        mod.set_bookmark_date_range("١٩٣٦.١.١", "١٩٦٠.١.١")
    assert mod.preview() == ""
    assert require_bookmark_date("1936.1.1.12") == "1936.1.1.12"


# ── #138 / #218 / #288: Moving bookmark preserves target slots & indent ──


def test_issue_138_moving_bookmark_preserves_target_bookmark_and_indentation(
    tmp_path: Path,
) -> None:
    first_path = _write(
        tmp_path,
        "common/bookmarks/00_first.txt",
        "bookmarks = {\n"
        "\tbookmark = {\n"
        "\t\tname = BM_A\n"
        "\t\tdate = 1936.1.1.12\n"
        "\t\t# keep BM_A comment\n"
        "\t}\n"
        "}\n",
    )
    second_path = _write(
        tmp_path,
        "common/bookmarks/01_second.txt",
        "bookmarks = {\n"
        "\tbookmark = {\n"
        "\t\tname = BM_B\n"
        "\t\tdate = 1939.8.14.12\n"
        "\t\t# keep BM_B comment\n"
        "\t}\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    mod.update_bookmark("BM_A", path="common/bookmarks/01_second.txt")
    mod.save(require_changes=True)

    assert "BM_A" not in first_path.read_text(encoding="utf-8")
    second_saved = second_path.read_text(encoding="utf-8")
    parse_pdx(second_saved)
    assert second_saved.index("BM_B") < second_saved.index("BM_A")
    assert "\t\t\t\t" not in second_saved
    assert "\t\tname = BM_B\n\t\tdate = 1939.8.14.12\n\t\t# keep BM_B comment\n" in second_saved
    assert "\t\tname = BM_A\n\t\tdate = 1936.1.1.12\n\t\t# keep BM_A comment\n" in second_saved


def test_issue_218_moving_bookmark_into_multi_container_file_appends_at_end(
    tmp_path: Path,
) -> None:
    file_a = _write(
        tmp_path,
        "common/bookmarks/01_a.txt",
        "bookmarks = {\n"
        "\tbookmark = {\n"
        "\t\tname = BM_A\n"
        "\t\tdate = 1936.1.1.12\n"
        "\t\t# comment A\n"
        "\t\tcustom_a = 1\n"
        "\t}\n"
        "}\n",
    )
    file_b = _write(
        tmp_path,
        "common/bookmarks/02_b.txt",
        "bookmarks = {\n"
        "\tbookmark = {\n"
        "\t\tname = BM_B1\n"
        "\t\tdate = 1939.8.14.12\n"
        "\t\t# keep comment B1\n"
        "\t\tcustom_b1 = 1\n"
        "\t}\n"
        "}\n"
        "bookmarks = {\n"
        "\tbookmark = {\n"
        "\t\tname = BM_B2\n"
        "\t\tdate = 1940.1.1.12\n"
        "\t\tcustom_b2 = 2\n"
        "\t}\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    mod.update_bookmark("BM_A", path="common/bookmarks/02_b.txt")
    mod.save(require_changes=True)

    assert "BM_A" not in file_a.read_text(encoding="utf-8")
    b_text = file_b.read_text(encoding="utf-8")
    parse_pdx(b_text)
    assert b_text.index("name = BM_B1") < b_text.index("name = BM_B2") < b_text.index("name = BM_A")
    assert "# keep comment B1" in b_text
    assert "\t\tname = BM_B1\n" in b_text
    assert "\t\t\t\tname = BM_B1\n" not in b_text
    reloaded = Mod(tmp_path)
    assert reloaded.get_bookmark("BM_A").path == file_b
    assert reloaded.get_bookmark("BM_B1").date == "1939.8.14.12"
    assert reloaded.get_bookmark("BM_B2").date == "1940.1.1.12"


def test_issue_288_moving_second_bookmark_keeps_slot_headers(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "common/bookmarks/00_first.txt",
        "bookmarks = {\n"
        '\tbookmark = {\n\t\tname = "BM_ZERO"\n\t\tdate = 1935.1.1.12\n\t}\n'
        '\tbookmark = {\n\t\tname = "BM_ONE"\n\t\tdate = 1936.1.1.12\n\t}\n'
        "}\n",
    )
    second_path = _write(
        tmp_path,
        "common/bookmarks/01_second.txt",
        "bookmarks = {\n"
        "\t# Keep second slot header\n"
        '\tbookmark = {\n\t\tname = "BM_SECOND"\n\t\tdate = 1939.8.14.12\n\t}\n'
        "\t# Keep third slot header\n"
        '\tbookmark = {\n\t\tname = "BM_THIRD"\n\t\tdate = 1940.1.1.12\n\t}\n'
        "}\n",
    )

    mod = Mod(tmp_path)
    mod.update_bookmark("BM_ONE", path="common/bookmarks/01_second.txt")
    mod.save(require_changes=True)

    saved = second_path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert saved.index("# Keep second slot header") < saved.index('name = "BM_SECOND"')
    assert saved.index('name = "BM_SECOND"') < saved.index("# Keep third slot header")
    assert saved.index("# Keep third slot header") < saved.index('name = "BM_THIRD"')
    assert saved.index('name = "BM_THIRD"') < saved.index('name = "BM_ONE"')
    assert '\t\tname = "BM_THIRD"' in saved.splitlines()


# ── #142 / #276 / #363: State history replacement ────────────────────────


STATE_HISTORY_SOURCE = (
    "state = {\n"
    "\tid = 1\n"
    '\tname = "STATE_1"\n'
    "\tmanpower = 100\n"
    "\tstate_category = rural\n"
    "\thistory = {\n"
    "\t\towner = GER\n"
    "\t\tadd_core_of = GER\n"
    "\t}\n"
    "\tprovinces = { 1 2 }\n"
    "}\n"
)


def test_issue_142_and_363_history_replacement_writes_supplied_owner_and_cores(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, "history/states/1-Test.txt", STATE_HISTORY_SOURCE)
    mod = Mod(tmp_path)

    updated = mod.update_state(
        1,
        history="owner = FRA\nadd_core_of = FRA\nadd_claim_by = FRA",
    )
    assert updated.owner == "FRA"
    assert updated.cores == ["FRA"]
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "owner = FRA" in saved
    assert "add_core_of = FRA" in saved
    assert "add_claim_by = FRA" in saved
    assert "owner = GER" not in saved
    assert "add_core_of = GER" not in saved

    reloaded = Mod(tmp_path).get_state(1)
    assert reloaded.owner == "FRA"
    assert reloaded.cores == ["FRA"]
    assert "add_claim_by = FRA" in reloaded.history


def test_issue_142_and_276_history_replacement_only_changing_owner_is_saved(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, "history/states/1-Test.txt", STATE_HISTORY_SOURCE)
    mod = Mod(tmp_path)

    mod.update_state(1, history="owner = FRA\nadd_core_of = FRA")
    assert mod.preview() != ""
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "owner = FRA" in saved
    assert "owner = GER" not in saved
    reloaded = Mod(tmp_path).get_state(1)
    assert (reloaded.owner, reloaded.cores) == ("FRA", ["FRA"])


def test_issue_276_history_replacement_can_omit_owner_and_cores_and_keep_order(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, "history/states/1-Test.txt", STATE_HISTORY_SOURCE)
    mod = Mod(tmp_path)

    mod.update_state(1, history="add_claim_by = FRA")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "add_claim_by = FRA" in saved
    assert "owner =" not in saved
    assert "add_core_of =" not in saved
    assert Mod(tmp_path).get_state(1).owner == ""
    assert Mod(tmp_path).get_state(1).cores == []

    # Clearing history keeps the history block in place before provinces.
    mod2 = Mod(tmp_path)
    mod2.update_state(1, history="", owner="", cores=[])
    mod2.save(require_changes=True)
    cleared = path.read_text(encoding="utf-8")
    parse_pdx(cleared)
    assert cleared.index("history = {") < cleared.index("provinces = {")


def test_issue_276_explicit_owner_overrides_replacement_history_owner(tmp_path: Path) -> None:
    path = _write(tmp_path, "history/states/1-Test.txt", STATE_HISTORY_SOURCE)
    mod = Mod(tmp_path)

    mod.update_state(1, history="owner = FRA\nadd_core_of = FRA", owner="ITA")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    reloaded = Mod(tmp_path).get_state(1)
    assert reloaded.owner == "ITA"
    assert reloaded.cores == ["FRA"]


# ── #161 / #340: BookmarkCountry round-trip values and ordering ──────────


BOOKMARK_COPY_SOURCE = (
    "bookmarks = {\n"
    "\tbookmark = {\n"
    "\t\tname = BM_OLD\n"
    "\t\tdate = 1936.1.1.12\n"
    "\t\tFRA = {\n"
    "\t\t\thistory = FRA_history\n"
    "\t\t\tideas = { F_idea }\n"
    "\t\t\tunknown_keep = yes # keep\n"
    "\t\t}\n"
    "\t}\n"
    "\tbookmark = {\n"
    "\t\tname = BM_NEW\n"
    "\t\tdate = 1939.1.1.12\n"
    "\t\tTST = {\n"
    "\t\t\thistory = TST_history\n"
    "\t\t}\n"
    "\t}\n"
    "}\n"
)


def _copied_country(mod: Mod) -> BookmarkCountry:
    country = mod.get_bookmark("BM_OLD").countries[0]
    country.ideas = ["F_idea", "F_extra"]
    country.history = "FRA_history_new"
    return country


def test_issue_161_added_and_created_copied_bookmark_country_writes_current_values(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, "common/bookmarks/start_dates.txt", BOOKMARK_COPY_SOURCE)
    mod = Mod(tmp_path)

    mod.add_bookmark_country("BM_NEW", _copied_country(mod))
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    reloaded = Mod(tmp_path).get_bookmark("BM_NEW")
    assert [country.tag for country in reloaded.countries] == ["TST", "FRA"]
    assert reloaded.countries[1].history == "FRA_history_new"
    assert reloaded.countries[1].ideas == ["F_idea", "F_extra"]
    assert "unknown_keep = yes # keep" in saved
    # Source bookmark in the same file stayed untouched.
    assert Mod(tmp_path).get_bookmark("BM_OLD").countries[0].history == "FRA_history"

    mod2 = Mod(tmp_path)
    mod2.create_bookmark(
        "BM_1939",
        date="1939.1.1.12",
        countries=[_copied_country(mod2)],
    )
    mod2.save(require_changes=True)

    created = Mod(tmp_path).get_bookmark("BM_1939")
    assert [country.tag for country in created.countries] == ["FRA"]
    assert created.countries[0].history == "FRA_history_new"
    assert created.countries[0].ideas == ["F_idea", "F_extra"]


def test_issue_340_update_bookmark_saves_reordered_loaded_countries(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "common/bookmarks/a.txt",
        "bookmarks = {\n"
        "\tbookmark = {\n"
        '\t\tname = "A"\n'
        "\t\tdate = 1936.1.1.12\n"
        '\t\tGER = { history = "GER_A" }\n'
        '\t\tFRA = { history = "FRA_A" }\n'
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    bookmark = mod.get_bookmark("A")

    mod.update_bookmark("A", countries=[bookmark.countries[1], bookmark.countries[0]])

    assert [country.tag for country in mod.get_bookmark("A").countries] == ["FRA", "GER"]
    assert mod.preview() != ""
    mod.save(require_changes=True)
    parse_pdx(path.read_text(encoding="utf-8"))
    reloaded = Mod(tmp_path).get_bookmark("A")
    assert [country.tag for country in reloaded.countries] == ["FRA", "GER"]
    assert [country.history for country in reloaded.countries] == ["FRA_A", "GER_A"]


# ── #181 / #215: State block insertion comments & trailing whitespace ────


def test_issue_181_inserting_into_comment_only_state_block_preserves_comments(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path,
        "history/states/1.txt",
        "state = {\n"
        "\tid = 1\n"
        "\tprovinces = { 1 }\n"
        "\thistory = {\n"
        "\t\t# ownership assigned later\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.set_state_owner(1, "POL", add_core=False)
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "# ownership assigned later" in saved
    assert Mod(tmp_path).get_state(1).owner == "POL"


def test_issue_215_appending_state_statement_keeps_previous_line_trailing_whitespace() -> None:
    source = (
        "state = {\n"
        "\tid = 1\n"
        '\tname = "STATE_1"\n'
        "\thistory = {\n"
        "\t\towner = GER\t\n"
        "\t}\n"
        "\tprovinces = { 1 2 }\n"
        "}\n"
    )
    expected = (
        "state = {\n"
        "\tid = 1\n"
        '\tname = "STATE_1"\n'
        "\thistory = {\n"
        "\t\towner = GER\t\n"
        "\t\tvictory_points = { 1 5 }\n"
        "\t}\n"
        "\tprovinces = { 1 2 }\n"
        "}\n"
    )
    state = read_state(Path("<memory-state>"), text=source)
    state.victory_points = "1 5"

    rendered = serialize_state(state)
    parse_pdx(rendered)
    assert rendered == expected


# ── #196: Clearing is_demilitarized_zone on a session-created state ──────


def test_issue_196_clearing_zone_flag_on_new_state_persists(tmp_path: Path) -> None:
    game = tmp_path / "game"
    _write(
        game,
        "map/definition.csv",
        "0;0;0;0;land;false;unknown;0\n"
        "1;10;10;10;land;false;plains;1\n"
        "2;20;20;20;land;false;plains;1\n"
        "3;30;30;30;land;false;plains;1\n",
    )
    _write(
        game,
        "history/states/1-Alpha.txt",
        "state={\n"
        "\tid=1\n"
        '\tname="STATE_1"\n'
        "\tmanpower=10\n"
        "\tstate_category=town\n"
        "\thistory={\n"
        "\t\towner=ABC\n"
        "\t\tadd_core_of=ABC\n"
        "\t}\n"
        "\tprovinces={\n"
        "\t\t1 2 3\n"
        "\t}\n"
        "}\n",
    )

    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root, hoi4_install=game)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        state_id = mod.create_state([3], name="Gamma", allow_empty_source=True).id

    mod.update_state(state_id, history="owner = ABC\nset_demilitarized_zone = yes")
    assert mod.get_state(state_id).is_demilitarized_zone is True

    state = mod.update_state(state_id, is_demilitarized_zone=False)
    assert state.is_demilitarized_zone is False
    assert mod.get_state(state_id).is_demilitarized_zone is False

    mod.save(require_changes=True)
    written = (root / "history" / "states" / f"{state_id}-Gamma.txt").read_text(encoding="utf-8")
    parse_pdx(written)
    assert "set_demilitarized_zone" not in written
    assert Mod(root, hoi4_install=game).get_state(state_id).is_demilitarized_zone is False


# ── #224: Bookmark bookkeeping fields raise documented TypeError ─────────


@pytest.mark.parametrize("field_name", ["raw_block", "source_index", "touched_fields"])
def test_issue_224_update_bookmark_rejects_bookkeeping_fields_with_type_error(
    tmp_path: Path, field_name: str
) -> None:
    mod = Mod(tmp_path)
    mod.create_bookmark("bm")

    with pytest.raises(TypeError, match="update_bookmark"):
        mod.update_bookmark("bm", **{field_name: "x"})  # type: ignore[misc]


@pytest.mark.parametrize("field_name", ["tag", "raw_block", "source_index", "touched_fields"])
def test_issue_224_update_bookmark_country_rejects_bookkeeping_fields_with_type_error(
    tmp_path: Path, field_name: str
) -> None:
    mod = Mod(tmp_path)
    mod.create_bookmark("bm")
    mod.add_bookmark_country("bm", BookmarkCountry(tag="GER"))

    with pytest.raises(TypeError, match="update_bookmark_country"):
        mod.update_bookmark_country("bm", "GER", **{field_name: "x"})  # type: ignore[misc]


# ── #228: Clearing ideology mapping retains comments & nested blocks ─────


def test_issue_228_clearing_ideology_mappings_preserves_unmodeled_content(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path,
        "common/ideologies/custom.txt",
        "ideologies = {\n"
        "    custom = {\n"
        "        rules = {\n"
        "            can_puppet = yes\n"
        "            # Keep future rule and its explanation.\n"
        "            future_rule = { enabled = yes }\n"
        "        }\n"
        "        faction_modifiers = {\n"
        "            faction_trade_opinion_factor = 0.5\n"
        "            # Keep faction note\n"
        "            future_faction = { enabled = yes }\n"
        "        }\n"
        "        modifiers = {\n"
        "            hidden_modifier = {\n"
        "                political_power_factor = 0.2\n"
        "                # Keep hidden note\n"
        "                future_hidden = { enabled = yes }\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    assert mod.get_ideology("custom").rules == {"can_puppet": "yes"}
    mod.update_ideology("custom", rules={}, faction_modifiers={}, hidden_modifiers={})
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "can_puppet = yes" not in saved
    assert "faction_trade_opinion_factor" not in saved
    assert "political_power_factor" not in saved
    assert "# Keep future rule and its explanation." in saved
    assert "future_rule = { enabled = yes }" in saved
    assert "# Keep faction note" in saved
    assert "future_faction = { enabled = yes }" in saved
    assert "# Keep hidden note" in saved
    assert "future_hidden = { enabled = yes }" in saved


# ── #244: create_bookmark refuses empty / whitespace names ───────────────


@pytest.mark.parametrize("bad_name", ["", "   ", "\t\n"])
def test_issue_244_create_bookmark_refuses_empty_name(tmp_path: Path, bad_name: str) -> None:
    mod = Mod(tmp_path)
    with pytest.raises(ValueError, match="non-empty name"):
        mod.create_bookmark(bad_name)
    assert mod.list_bookmarks() == []
    assert mod.preview() == ""


# ── #290 (owned subset: bookmarks & ideologies single-level indentation) ─


def test_issue_290_owned_serializers_preserve_single_level_indentation(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "common/ideologies/a.txt",
        "ideologies = {\n"
        "\tdemocratic = {\n"
        "\t\ttypes = {\n"
        "\t\t\tconservatism = {\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t\tcolor = { 0 0 255 }\n"
        "\t}\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.update_ideology("democratic", path="common/ideologies/b.txt")
    mod.save(require_changes=True)

    saved_text = (tmp_path / "common/ideologies/b.txt").read_text(encoding="utf-8")
    parse_pdx(saved_text)
    saved_lines = saved_text.splitlines()
    assert "\t\ttypes = {" in saved_lines
    assert "\t\t\tconservatism = {" in saved_lines

    bm_path = _write(
        tmp_path,
        "bookmarks_direct.txt",
        "bookmarks = {\n"
        "\tbookmark = {\n"
        '\t\tname = "BM_A"\n'
        "\t\tdate = 1936.1.1.12\n"
        "\t}\n"
        "}\n",
    )
    bm_lines = serialize_bookmark(load_bookmarks_file(bm_path)[0]).splitlines()
    assert '\tname = "BM_A"' in bm_lines
    assert "\tdate = 1936.1.1.12" in bm_lines


# ── #315: update_state add_cores case-insensitive deduplication ──────────


def test_issue_315_adding_existing_core_with_different_case_does_not_duplicate(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path,
        "history/states/1-Test.txt",
        "state = {\n id = 1\n name = STATE_1\n manpower = 100\n"
        " history = { owner = GER add_core_of = ger }\n}\n",
    )
    mod = Mod(tmp_path)
    mod.update_state(1, manpower="200", add_cores=["GER"])
    mod.save(require_changes=True)

    parse_pdx(path.read_text(encoding="utf-8"))
    state = Mod(tmp_path).get_state(1)
    assert state.manpower == "200"
    assert [core.upper() for core in state.cores] == ["GER"]


# ── #319: Ideology colour edit keeps rgb tag and internal comments ───────


@pytest.mark.parametrize("prefix", ["rgb ", ""])
def test_issue_319_ideology_color_edit_keeps_tag_and_comment(
    tmp_path: Path, prefix: str
) -> None:
    path = _write(
        tmp_path,
        "common/ideologies/00_mod_ideologies.txt",
        "ideologies = {\n"
        "    custom = {\n"
        f"        color = {prefix}{{\n"
        "            12 34 56 # channel note\n"
        "        }\n"
        "        rules = { can_send_volunteers = yes }\n"
        "        unknown_future_key = { keep = yes }\n"
        "    }\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.update_ideology("custom", color=(90, 80, 70))
    mod.save(require_changes=True)

    rendered = path.read_text(encoding="utf-8")
    parse_pdx(rendered)
    assert "# channel note" in rendered
    if prefix:
        assert "color = rgb" in rendered
    assert "90 80 70" in rendered
    assert "        rules = { can_send_volunteers = yes }\n" in rendered
    assert "        unknown_future_key = { keep = yes }\n" in rendered


# ── #332: Bookmark repeated scalar/block assignments ─────────────────────


def test_issue_332_bookmark_repeated_scalar_and_block_updates_persist(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "common/bookmarks/start.txt",
        "bookmarks = {\n"
        "  bookmark = {\n"
        "    name = START\n"
        "    date = 1936.1.1.12 # old date\n"
        "    date = 1939.8.14.12 # effective date\n"
        "    GER = {\n"
        "      history = OLD_HIST # old hist\n"
        "      history = EFF_HIST # effective hist\n"
        '      required_dlc = "DLC A"\n'
        '      required_dlc = "DLC B"\n'
        "    }\n"
        "    effect = { randomize_weather = 11111 } # old effect\n"
        "    effect = { randomize_weather = 22222 } # effective effect\n"
        "  }\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    assert mod.get_bookmark("START").date == "1939.8.14.12"
    mod.update_bookmark("START", date="1940.1.1.12", effect="randomize_weather = 33333")
    mod.update_bookmark_country("START", "GER", history="NEW_HIST", required_dlc=["DLC C"])
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "# old date" in saved
    assert "# effective date" in saved
    assert "# old effect" in saved
    assert "# effective effect" in saved

    reloaded = Mod(tmp_path).get_bookmark("START")
    assert reloaded.date == "1940.1.1.12"
    assert "33333" in reloaded.effect
    assert reloaded.countries[0].history == "NEW_HIST"
    assert reloaded.countries[0].required_dlc == ["DLC C"]


# ── #346: Unknown ideology ai_behavior is rejected before mutation ───────


def test_issue_346_unknown_ai_behavior_rejected_without_dropping_existing(
    tmp_path: Path,
) -> None:
    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root)
    with pytest.raises(ValueError, match="ai_behavior"):
        mod.create_ideology("bad_ideo", ai_behavior="communism")
    assert mod.list_ideologies() == []

    mod.create_ideology("testism", ai_behavior="democratic")
    mod.save(require_changes=True)

    fresh = Mod(root)
    with pytest.raises(ValueError, match="ai_behavior"):
        fresh.update_ideology("testism", ai_behavior="communism")
    assert fresh.preview() == ""
    assert fresh.get_ideology("testism").ai_behavior == "democratic"
    assert Mod(root).get_ideology("testism").ai_behavior == "democratic"


# ── #382: victory_points matching preserves untouched blocks & comments ──


def test_issue_382_move_province_preserves_unmoved_victory_point_block(tmp_path: Path) -> None:
    unchanged = "victory_points = { 200 3 # port city\n        }"
    source = _write(
        tmp_path,
        "history/states/1-Source.txt",
        "state = {\n    id = 1\n    provinces = { 100 200 }\n"
        "    history = {\n        owner = AAA\n"
        "        victory_points = { 100 5 }\n        " + unchanged + "\n    }\n}\n",
    )
    _write(
        tmp_path,
        "history/states/2-Target.txt",
        "state = { id = 2 provinces = { 300 } history = { owner = AAA } }\n",
    )

    mod = Mod(tmp_path)
    mod.move_provinces([100], 2)
    mod.save(require_changes=True)

    saved_source = source.read_text(encoding="utf-8")
    parse_pdx(saved_source)
    reloaded = Mod(tmp_path)
    assert reloaded.get_state(1).victory_points == "200 3"
    assert reloaded.get_state(2).victory_points == "100 5"
    assert unchanged in saved_source


# ── #394: State core patching matches by value instead of position ───────


def test_issue_394_remove_state_core_keeps_comment_on_subsequent_core(tmp_path: Path) -> None:
    state_path = _write(
        tmp_path,
        "history/states/1-Test.txt",
        "state = {\n"
        "\tid = 1\n"
        '\tname = "STATE_1"\n'
        "\tmanpower = 100\n"
        "\tstate_category = town\n"
        "\thistory = {\n"
        "\t\towner = FRA\n"
        "\t\tadd_core_of = GER # German claim\n"
        "\t\tadd_core_of = FRA # French homeland\n"
        "\t}\n"
        "\tprovinces = { 1 }\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.remove_state_core(1, "GER")
    mod.save(require_changes=True)

    saved = state_path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "\t\tadd_core_of = FRA # French homeland\n" in saved
    assert "add_core_of = FRA # German claim" not in saved
    assert Mod(tmp_path).get_state(1).cores == ["FRA"]


def test_issue_394_update_state_cores_keeps_surviving_core_position_around_dated_block(
    tmp_path: Path,
) -> None:
    state_path = _write(
        tmp_path,
        "history/states/1-Test.txt",
        "state = {\n"
        "\tid = 1\n"
        '\tname = "STATE_1"\n'
        "\tmanpower = 100\n"
        "\tstate_category = town\n"
        "\thistory = {\n"
        "\t\towner = POL\n"
        "\t\tadd_core_of = GER\n"
        "\t\t1939.1.1 = {\n"
        "\t\t\towner = GER\n"
        "\t\t}\n"
        "\t\tadd_core_of = POL # Polish core\n"
        "\t}\n"
        "\tprovinces = { 1 }\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.update_state(1, cores=["POL"])
    mod.save(require_changes=True)

    saved = state_path.read_text(encoding="utf-8")
    parse_pdx(saved)
    assert "\t\tadd_core_of = POL # Polish core\n" in saved
    assert saved.index("1939.1.1 = {") < saved.index("add_core_of = POL # Polish core")
    assert Mod(tmp_path).get_state(1).cores == ["POL"]


# ── Serializer round-trip invariants (BOM, CRLF, byte identity) ──────────


def test_serializer_invariants_bom_crlf_and_byte_identity(tmp_path: Path) -> None:
    bom = b"\xef\xbb\xbf"
    state_src = (
        "# header\r\n"
        "state = {\r\n"
        "\tid = 1\r\n"
        "\tprovinces = { 1 }\r\n"
        "\thistory = {\r\n"
        "\t\towner = GER\r\n"
        "\t\tadd_core_of = GER # first\r\n"
        "\t\tadd_core_of = FRA # second\r\n"
        "\t}\r\n"
        "}\r\n"
    )
    bm_src = (
        "# header\r\n"
        "bookmarks = {\r\n"
        "\tbookmark = {\r\n"
        "\t\tname = START\r\n"
        "\t\tdate = 1936.1.1.12\r\n"
        "\t\teffect = { randomize_weather = 22345 }\r\n"
        "\t}\r\n"
        "}\r\n"
    )
    ideo_src = (
        "# header\r\n"
        "ideologies = {\r\n"
        "\tcustom = {\r\n"
        "\t\tcolor = rgb {\r\n"
        "\t\t\t10 20 30 # note\r\n"
        "\t\t}\r\n"
        "\t\tunknown_future = yes\r\n"
        "\t}\r\n"
        "}\r\n"
    )
    state_file = tmp_path / "history/states/1-Test.txt"
    bm_file = tmp_path / "common/bookmarks/start.txt"
    ideo_file = tmp_path / "common/ideologies/custom.txt"
    for p, txt in ((state_file, state_src), (bm_file, bm_src), (ideo_file, ideo_src)):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(bom + txt.encode("utf-8"))

    # 1. Unchanged input serializes byte-for-byte identically.
    assert serialize_state(read_state(state_file)) == state_src.replace("\r\n", "\n")
    assert serialize_bookmarks_file(
        load_bookmarks_file(bm_file), original=bm_src.replace("\r\n", "\n")
    ) == bm_src.replace("\r\n", "\n")
    assert serialize_ideologies_file(
        load_ideologies_file(ideo_file), original=ideo_src.replace("\r\n", "\n")
    ) == ideo_src.replace("\r\n", "\n")

    # 2 & 3. One-field edits keep BOM, CRLF, comments, unknown keys, and parse/validate.
    mod = Mod(tmp_path)
    mod.remove_state_core(1, "GER")
    mod.update_bookmark("START", date="1939.1.1.12")
    mod.update_ideology("custom", color=(40, 50, 60))
    mod.save(require_changes=True)

    for p in (state_file, bm_file, ideo_file):
        raw = p.read_bytes()
        assert raw.startswith(bom)
        assert b"\r\n" in raw
        assert raw.count(b"\r\n") == raw.count(b"\n")
        parse_pdx(raw.decode("utf-8-sig"))

    reloaded = Mod(tmp_path)
    assert reloaded.load_diagnostics == ()
    assert [issue for issue in reloaded.validate(stage="build") if issue.severity == "error"] == []


# ── #182 & #333: state_index reflects pending states before save ─────────


def _setup_mod_with_two_province_state(tmp_path: Path) -> Path:
    root = tmp_path / "mod"
    _write(
        root,
        "map/definition.csv",
        (
            "1;1;1;1;land;false;plains;1\n"
            "2;2;2;2;land;false;plains;1\n"
            "3;3;3;3;land;false;plains;1\n"
        ),
    )
    mod = Mod(root)
    mod.create_state([1, 2], owner="TST", cores=["TST"], name="Core Land")
    mod.create_country("TST", "Testland", capital=1)
    mod.create_focus_tree("tst_tree", "TST")
    mod.save(require_changes=True)
    return root


def test_issue_182_created_and_split_states_visible_to_index_search_and_validation_before_save(
    tmp_path: Path,
) -> None:
    root = _setup_mod_with_two_province_state(tmp_path)
    mod = Mod(root)
    # Warm cache before transactional edits.
    assert [entry["id"] for entry in mod.state_index()] == [1]

    with mod.transaction():
        created = mod.create_state([3], owner="TST", cores=["TST"], name="New Bavaria")
        mod.update_country("TST", capital=created.id)
        mod.add_focus(
            "tst_tree",
            Focus(
                id="TST_develop_new",
                x=0,
                y=0,
                completion_reward=f"{created.id} = {{ add_extra_state_shared_building_slots = 1 }}",
            ),
        )

        assert created.id in {entry["id"] for entry in mod.state_index()}
        assert created.id in {entry["id"] for entry in mod.state_index(include_vanilla=False)}
        assert [entry["id"] for entry in mod.find_state("New Bavaria")] == [created.id]
        assert mod.get_state_name_map()[created.id] == "New Bavaria"

        codes = [issue.code for issue in mod.validate(stage="build")]
        assert "capital_ref" not in codes
        assert "unknown_state_reference" not in codes

    # Transaction rollback removes pending state from index and search.
    assert [entry["id"] for entry in mod.state_index()] == [1]
    assert mod.find_state("New Bavaria") == []

    with mod.transaction():
        split = mod.split_state(1, [2], name="Split Capital")
        mod.update_country("TST", capital=split.id)
        mod.add_focus(
            "tst_tree",
            Focus(
                id="TST_develop_split",
                x=0,
                y=0,
                completion_reward=f"{split.id} = {{ add_extra_state_shared_building_slots = 1 }}",
            ),
        )

        assert split.id in {entry["id"] for entry in mod.state_index()}
        assert [entry["id"] for entry in mod.find_state("Split Capital")] == [split.id]

        codes = [issue.code for issue in mod.validate(stage="build")]
        assert "capital_ref" not in codes
        assert "unknown_state_reference" not in codes

    assert [entry["id"] for entry in mod.state_index()] == [1]


def test_issue_333_state_index_and_validate_see_pending_creations_and_updates_before_save(
    tmp_path: Path,
) -> None:
    root = tmp_path / "mod"
    _write(
        root,
        "map/definition.csv",
        (
            "0;0;0;0;land;false;unknown;0\n"
            "1;10;0;0;land;false;plains;1\n"
            "2;20;0;0;land;false;plains;1\n"
        ),
    )
    _write(
        root,
        "history/states/1-Alpha.txt",
        (
            "state = {\n"
            "\tid = 1\n"
            '\tname = "STATE_1"\n'
            "\tmanpower = 1000\n"
            "\tstate_category = rural\n"
            "\tprovinces = { 1 }\n"
            "\thistory = {\n"
            "\t\towner = AAA\n"
            "\t\tadd_core_of = AAA\n"
            "\t}\n"
            "}\n"
        ),
    )
    setup = Mod(root)
    setup.set_loc("STATE_1", "Alpha")
    setup.create_country("AAA", "Alpha", capital=1)
    setup.create_country("BBB", "Beta", capital=1)
    setup.save(require_changes=True)

    mod = Mod(root)
    # Warm _state_index_cache before mutating states.
    assert [entry["id"] for entry in mod.state_index()] == [1]
    assert [entry["id"] for entry in mod.state_index(include_vanilla=False)] == [1]

    created = mod.create_state([2], name="New Beta", owner="BBB", cores=["BBB"], state_id=2)
    assert created.id == 2
    mod.update_country("BBB", capital=2)

    by_id = {entry["id"]: entry for entry in mod.state_index()}
    assert 2 in by_id
    assert by_id[2]["owner"] == "BBB"
    assert by_id[2]["display_name"] == "New Beta"
    assert mod.get_state_name_map()[2] == "New Beta"
    assert [entry["id"] for entry in mod.find_state("New Beta")] == [2]

    issues = mod.validate(stage="build")
    assert not [issue for issue in issues if issue.code == "capital_ref"]
    effect_issues = mod.validate_effect(effects.transfer_state(2, "AAA"))
    assert not [issue for issue in effect_issues if issue.code == "unknown_state_reference"]

    # Mutators invalidate both include_vanilla=True and include_vanilla=False caches.
    mod.set_loc("STATE_NEW", "Renamed Alpha")
    assert mod.state_index(include_vanilla=True)[0]["owner"] == "AAA"
    assert mod.state_index(include_vanilla=False)[0]["owner"] == "AAA"

    mod.set_state_owner(1, "BBB")
    mod.update_state(1, name="STATE_NEW")

    entry = mod.state_index(include_vanilla=False)[0]
    assert entry["owner"] == "BBB"
    assert entry["name"] == "STATE_NEW"
    assert entry["display_name"] == "Renamed Alpha"
    assert mod.get_state_name_map()[1] == "Renamed Alpha"
    matches = mod.find_state("Renamed Alpha")
    assert len(matches) == 1
    assert matches[0]["id"] == 1
    assert matches[0]["owner"] == "BBB"

    # update_state(history=...) and core mutators also invalidate cached index.
    mod.update_state(1, history="owner = AAA\nadd_core_of = AAA\n")
    assert mod.state_index(include_vanilla=False)[0]["owner"] == "AAA"
    mod.add_state_core(1, "BBB")
    assert mod._state_index_cache == {}
    mod.state_index(include_vanilla=False)
    mod.remove_state_core(1, "BBB")
    assert mod._state_index_cache == {}


def test_issue_333_state_index_reflects_materialized_vanilla_and_base_mod_overrides_and_deletions(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    _write(
        game,
        "map/definition.csv",
        "1;1;1;1;land;false;plains;1\n2;2;2;2;land;false;plains;1\n",
    )
    _write(
        game,
        "history/states/1-Berlin.txt",
        'state = { id = 1 name = "STATE_1" provinces = { 1 } history = { owner = GER add_core_of = GER } }\n',
    )
    _write(
        base,
        "history/states/2-Rome.txt",
        'state = { id = 2 name = "STATE_2" provinces = { 2 } history = { owner = ITA add_core_of = ITA } }\n',
    )
    _write(game, "common/country_tags/00_tags.txt", 'GER = "countries/GER.txt"\nITA = "countries/ITA.txt"\n')
    _write(game, "common/countries/GER.txt", "color = { 10 20 30 }\n")
    _write(game, "common/countries/ITA.txt", "color = { 40 50 60 }\n")

    mod = Mod(mod_root, hoi4_install=game, base_mod_paths=[base])
    before_all = {entry["id"]: entry for entry in mod.state_index(include_vanilla=True)}
    assert before_all[1]["source_layer"] == "vanilla"
    assert before_all[2]["source_layer"] == "base_mod"
    assert mod.state_index(include_vanilla=False) == []

    # Materializing a base_mod override updates source_layer and appears in mod-only index.
    mod.set_state_owner(2, "GER")
    after_all = {entry["id"]: entry for entry in mod.state_index(include_vanilla=True)}
    assert after_all[1]["source_layer"] == "vanilla"
    assert after_all[2]["source"] == "mod"
    assert after_all[2]["source_layer"] == "mod"
    assert after_all[2]["owner"] == "GER"
    assert [entry["id"] for entry in mod.state_index(include_vanilla=False)] == [2]

    # Deleting state 2 removes it from state_index() immediately before save().
    mod.move_provinces([2], 1, delete_empty_states=True, reassign_map_buildings=False)
    assert [entry["id"] for entry in mod.state_index(include_vanilla=True)] == [1]
    assert [entry["id"] for entry in mod.state_index(include_vanilla=False)] == [1]
