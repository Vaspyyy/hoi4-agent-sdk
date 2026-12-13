"""Regression tests for core Mod engine issues (Wave 3C).

Covers issues:
#103, #107, #110, #136, #150, #152, #163, #164, #167, #171, #180, #191, #198,
#205, #206, #208, #261, #272, #278, #279, #292, #305, #309, #314, #317, #320,
#321, #339, #364, #374, #383, #385, #397, plus the _preview.py half of #406.
"""

from __future__ import annotations

import os
import stat
import warnings
from collections.abc import Callable
from pathlib import Path

import pytest

from hoi4 import (
    AlreadyExistsError,
    Character,
    EquipmentVariant,
    ExternalModificationError,
    Focus,
    LoadError,
    Mod,
    NotFoundError,
    ParseError,
    SaveRefusedError,
)
from hoi4.tags import load_mod_tags


def _write(root: Path, relative: str, text: str, *, encoding: str = "utf-8") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)
    return path


def _write_yml(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    return path


# ── Issue #103: empty localisation override with plain hoi4_install ──────────


def test_last_loc_entry_deletion_keeps_empty_override_hiding_game_file(tmp_path: Path) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    relative = "localisation/english/00_shared_l_english.yml"
    _write_yml(game, relative, 'l_english:\n KEY_GAME:0 "Game text"\n')
    target = _write_yml(
        mod_root, relative, 'l_english:\n KEY_MOD:0 "Mod text"\n # a comment\n'
    )

    mod = Mod(mod_root, hoi4_install=game)
    assert mod.get_loc("KEY_GAME", default=None) is None
    assert mod.get_loc("KEY_MOD") == "Mod text"

    mod.delete_loc("KEY_MOD")
    mod.save(require_changes=True)

    assert target.is_file()
    assert target.read_text(encoding="utf-8-sig") == "l_english:\n # a comment\n"
    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.get_loc("KEY_GAME", default=None) is None


def test_last_loc_entry_deletion_removes_file_when_standalone_replace_path_hides_game(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    relative = "localisation/english/00_shared_l_english.yml"
    _write_yml(game, relative, 'l_english:\n KEY_GAME:0 "Game text"\n')
    _write(mod_root, "descriptor.mod", 'replace_path = "localisation"\n')
    target = _write_yml(mod_root, relative, 'l_english:\n KEY_MOD:0 "Mod text"\n')

    mod = Mod(mod_root, hoi4_install=game)
    mod.delete_loc("KEY_MOD")
    mod.save(require_changes=True)

    assert not target.exists()
    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.get_loc("KEY_GAME", default=None) is None


# ── Issue #107: event namespace case folding in loading & inherited import ───


def _event_file(namespace: str, number: int = 1) -> str:
    return (
        f"add_namespace = {namespace}\n"
        "country_event = {\n"
        f"\tid = {namespace}.{number}\n"
        "\ttitle = t\n"
        "\tdesc = d\n"
        "\toption = { name = a }\n"
        "}\n"
    )


def test_validate_reports_duplicate_event_id_across_namespace_case(tmp_path: Path) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    _write(game, "events/game.txt", _event_file("Game"))
    _write(root, "events/one.txt", _event_file("Mine", 7))
    _write(root, "events/two.txt", _event_file("mine", 7))

    mod = Mod(root, hoi4_install=game)
    assert mod.list_events() == ["Mine.7"]
    codes = {issue.code for issue in mod.validate() if issue.severity == "error"}
    assert "duplicate_event_id" in codes

    with pytest.raises(LoadError):
        Mod(root, hoi4_install=game, strict_loading=True)


def test_load_inherited_content_rejects_event_id_differing_only_in_namespace_case(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    _write(game, "events/game.txt", _event_file("Game"))
    _write(root, "events/mine.txt", _event_file("game"))

    mod = Mod(root, hoi4_install=game)
    with pytest.raises(ValueError, match="conflicts"):
        mod.load_inherited_content("events/game.txt")
    assert mod.list_events() == ["game.1"]


def test_load_inherited_content_rejects_internal_event_namespace_case_duplicate(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "events/game.txt",
        "add_namespace = Game\n"
        "country_event = { id = Game.1 title = t desc = d option = { name = a } }\n"
        "country_event = { id = game.1 title = t desc = d option = { name = a } }\n",
    )

    mod = Mod(root, hoi4_install=game)
    with pytest.raises(ValueError, match="conflicts"):
        mod.load_inherited_content("events/game.txt")
    assert mod.list_events() == []


# ── Issues #110, #191, #397: vacated unsaved content files ───────────────────


def test_moving_or_deleting_new_focus_tree_before_save_does_not_shadow_inherited_file(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(game, "common/country_tags/00_countries.txt", 'POL = "countries/Poland.txt"\n')
    _write(game, "common/countries/Poland.txt", "color = { 197 92 106 }\n")
    _write(game, "history/countries/POL - Poland.txt", "capital = 10\n")
    _write(
        game,
        "common/national_focus/POL_focus.txt",
        "focus_tree = {\n"
        "\tid = polish_focus\n"
        "\tcountry = { factor = 0 modifier = { add = 10 tag = POL } }\n"
        "\tfocus = { id = POL_start x = 0 y = 0 }\n"
        "}\n",
    )

    # Case 1: create then move (#110)
    mod = Mod(mod_root, hoi4_install=game)
    mod.create_focus_tree("custom_pol", "POL")
    mod.update_focus_tree("custom_pol", path="common/national_focus/custom_pol.txt")
    assert "POL_focus.txt" not in mod.preview()
    result = mod.save(require_changes=True)
    shadow_path = mod_root / "common/national_focus/POL_focus.txt"
    assert not shadow_path.exists()
    assert shadow_path not in result.written_files

    reloaded = Mod(mod_root, hoi4_install=game)
    assert "polish_focus" in reloaded.list_focus_trees(include_vanilla=True)
    assert "custom_pol" in reloaded.list_focus_trees()

    # Case 2: create then delete (#110)
    mod_root2 = tmp_path / "mod2"
    mod_root2.mkdir()
    mod2 = Mod(mod_root2, hoi4_install=game)
    mod2.create_focus_tree("custom_pol", "POL")
    mod2.delete_focus_tree("custom_pol")
    assert mod2.preview() == ""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        result2 = mod2.save()
    assert not (mod_root2 / "common/national_focus/POL_focus.txt").exists()
    assert result2.written_files == []


def test_moving_new_focus_tree_before_save_keeps_base_mod_file(tmp_path: Path) -> None:
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(
        base,
        "common/national_focus/GER_focus.txt",
        "focus_tree = {\n"
        "\tid = ger_base_tree\n"
        "\tcountry = { factor = 0 modifier = { add = 10 tag = GER } }\n"
        "\tfocus = { id = ger_base_focus x = 0 y = 0 }\n"
        "}\n",
    )

    mod = Mod(mod_root, base_mod_paths=[base])
    mod.create_focus_tree("ger_new_tree", "GER")
    mod.update_focus_tree("ger_new_tree", path="common/national_focus/mine.txt")
    mod.add_focus("ger_new_tree", Focus(id="ger_new_focus"))

    assert "common/national_focus/GER_focus.txt" not in mod.preview()
    mod.save(require_changes=True)
    assert not (mod_root / "common/national_focus/GER_focus.txt").exists()

    reloaded = Mod(mod_root, base_mod_paths=[base])
    assert reloaded.get_focus_tree("ger_base_tree", default=None) is not None
    assert reloaded.get_focus_tree("ger_new_tree", default=None) is not None


def test_create_then_delete_before_save_writes_no_empty_files(tmp_path: Path) -> None:
    mod = Mod(tmp_path)

    mod.create_focus_tree("tmp_tree", "GER")
    mod.delete_focus_tree("tmp_tree")

    mod.create_idea("tmp_idea")
    mod.delete_idea("tmp_idea")

    mod.create_bookmark("TMP_BM", date="1936.1.1.12")
    mod.delete_bookmark("TMP_BM")

    mod.create_ideology("tmp_ideo")
    mod.delete_ideology("tmp_ideo")

    mod.create_dynamic_modifier("tmp_dyn")
    mod.delete_dynamic_modifier("tmp_dyn")

    assert mod.preview() == ""
    assert mod.preview_summary() == "No semantic changes detected"
    result = mod.save(require_changes=False)
    assert result.written_files == []
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


@pytest.mark.parametrize("action", ["delete", "move"])
def test_create_and_discard_at_game_path_preserves_inherited_content(
    tmp_path: Path, action: str
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()

    _write(
        game,
        "common/national_focus/game.txt",
        "focus_tree = { id = g_tree focus = { id = g_focus x = 0 y = 0 } }\n",
    )
    _write(
        game,
        "common/ideas/game.txt",
        "ideas = { country = { g_idea = { modifier = { stability_factor = 0.05 } } } }\n",
    )
    _write(
        game,
        "common/bookmarks/game.txt",
        "bookmarks = { bookmark = { name = G_BM date = 1936.1.1.12 } }\n",
    )
    _write(
        game,
        "common/ideologies/game.txt",
        "ideologies = { g_ideo = { color = { 10 20 30 } } }\n",
    )

    mod = Mod(root, hoi4_install=game)
    mod.create_focus_tree("tmp_tree", "GER")
    mod.update_focus_tree("tmp_tree", path="common/national_focus/game.txt")
    mod.create_idea("tmp_idea", path="common/ideas/game.txt")
    mod.create_bookmark("TMP_BM", date="1936.1.1.12", path="common/bookmarks/game.txt")
    mod.create_ideology("tmp_ideo", path="common/ideologies/game.txt")

    if action == "delete":
        mod.delete_focus_tree("tmp_tree")
        mod.delete_idea("tmp_idea")
        mod.delete_bookmark("TMP_BM")
        mod.delete_ideology("tmp_ideo")
        assert mod.preview() == ""
        mod.save(require_changes=False)
        assert [path for path in root.rglob("*") if path.is_file()] == []
    else:
        mod.update_focus_tree("tmp_tree", path="common/national_focus/mine.txt")
        mod.update_idea("tmp_idea", path="common/ideas/mine.txt")
        mod.update_bookmark("TMP_BM", path="common/bookmarks/mine.txt")
        mod.update_ideology("tmp_ideo", path="common/ideologies/mine.txt")
        mod.save(require_changes=True)
        assert not (root / "common/national_focus/game.txt").exists()
        assert not (root / "common/ideas/game.txt").exists()
        assert not (root / "common/bookmarks/game.txt").exists()
        assert not (root / "common/ideologies/game.txt").exists()

    reloaded = Mod(root, hoi4_install=game)
    assert reloaded.get_focus_tree("g_tree", default=None) is not None
    assert reloaded.get_idea("g_idea", default=None) is not None
    assert reloaded.get_bookmark("G_BM", default=None) is not None
    assert reloaded.get_ideology("g_ideo", default=None) is not None


# ── Issue #136: preview_summary() on copied-in inherited focus trees ─────────


def test_preview_summary_diffs_copied_in_inherited_focus_tree(tmp_path: Path) -> None:
    game, root = tmp_path / "game", tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "common/national_focus/game.txt",
        "focus_tree = { id = tree focus = { id = one x = 0 y = 0 } "
        "focus = { id = two x = 1 y = 0 } }\n",
    )

    mod = Mod(root, hoi4_install=game)
    mod.load_inherited_content("common/national_focus/game.txt")
    mod.remove_focus("tree", "two")
    summary = mod.preview_summary()
    assert "focus two: removed" in summary
    assert "focus one: added" not in summary

    mod.discard()
    mod.load_inherited_content("common/national_focus/game.txt")
    mod.update_focus_tree("tree", continuous_focus_position="x = 50 y = 1000")
    summary2 = mod.preview_summary()
    assert "continuous_focus_position" in summary2
    assert "focus one: added" not in summary2


# ── Issues #150, #320, #385: layered country rename keeps shadow history ─────


def test_renaming_overridden_country_with_base_mod_keeps_inherited_history_path(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    base = tmp_path / "base"
    top = tmp_path / "mod"
    top.mkdir()

    _write(game, "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(
        game,
        "common/countries/Germany.txt",
        "graphical_culture = western_european_gfx\n"
        "graphical_culture_2d = western_european_2d\n"
        "color = { 100 100 100 }\n",
    )
    _write(
        game,
        "history/countries/GER - Germany.txt",
        "capital = 64\n"
        "set_popularities = {\n\tdemocratic = 100\n}\n"
        "set_politics = {\n\truling_party = democratic\n\telections_allowed = yes\n}\n",
    )
    _write(base, "descriptor.mod", 'name = "Base"\n')
    _write(
        base,
        "history/countries/GER - Germany.txt",
        "capital = 64\n"
        "set_popularities = {\n\tneutrality = 100\n}\n"
        "set_politics = {\n\truling_party = neutrality\n\telections_allowed = no\n}\n",
    )

    mod = Mod(top, hoi4_install=game, base_mod_paths=[base])
    mod.update_country("GER", capital=65)
    mod.save(require_changes=True)
    assert (top / "history/countries/GER - Germany.txt").is_file()

    reopened = Mod(top, hoi4_install=game, base_mod_paths=[base])
    reopened.update_country("GER", name="Prussia")
    reopened.save(require_changes=True)

    assert (top / "history/countries/GER - Germany.txt").is_file()
    assert not (top / "history/countries/GER - Prussia.txt").exists()
    ger_history_files = [
        rel
        for rel in reopened.content_files("history/countries")
        if Path(rel).name.startswith("GER")
    ]
    assert ger_history_files == ["history/countries/GER - Germany.txt"]

    final = Mod(top, hoi4_install=game, base_mod_paths=[base])
    country = final.get_country("GER")
    assert country.capital == 65
    assert country.name == "Prussia"


def test_renaming_existing_mod_shadow_country_in_layered_mod_keeps_shadow_path(
    tmp_path: Path,
) -> None:
    hoi4_install = tmp_path / "hoi4"
    base_mod = tmp_path / "base_mod"
    mod_dir = tmp_path / "mod"

    (hoi4_install / "common").mkdir(parents=True)
    _write(base_mod, "common/country_tags/00_countries.txt", 'TST = "countries/Testland.txt"\n')
    _write(
        base_mod,
        "common/countries/Testland.txt",
        "graphical_culture = western_european_gfx\ncolor = { 10 20 30 }\n",
    )
    _write(
        base_mod,
        "history/countries/TST - Testland.txt",
        "capital = 1\nset_politics = {\n    ruling_party = democratic\n}\n",
    )
    shadow_history = _write(
        mod_dir,
        "history/countries/TST - Testland.txt",
        "capital = 1\nset_politics = {\n    ruling_party = neutrality\n}\n",
    )

    mod = Mod(mod_dir, hoi4_install=hoi4_install, base_mod_paths=[base_mod])
    mod.update_country("TST", name="New Testland")
    mod.save(require_changes=True)

    assert shadow_history.is_file()
    assert not (mod_dir / "history/countries/TST - New_Testland.txt").exists()


def test_layered_country_rename_with_empty_base_keeps_game_history_override_path(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    base.mkdir()
    mod_root.mkdir()

    _write(game, "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(game, "common/countries/Germany.txt", "color = { 10 20 30 }\n")
    _write(
        game,
        "history/countries/GER - Germany.txt",
        "capital = 1\nset_politics = { ruling_party = neutrality elections_allowed = no }\n",
    )
    _write_yml(
        game,
        "localisation/english/countries_l_english.yml",
        'l_english:\n GER:0 "Germany"\n GER_ADJ:0 "German"\n',
    )

    mod = Mod(mod_root, hoi4_install=game, base_mod_paths=[base])
    mod.update_country("GER", stability=0.7)
    mod.save(require_changes=True)
    override_path = mod_root / "history/countries/GER - Germany.txt"
    assert override_path.is_file()

    reloaded = Mod(mod_root, hoi4_install=game, base_mod_paths=[base])
    reloaded.update_country("GER", name="German Republic")
    reloaded.save(require_changes=True)

    assert override_path.is_file()
    assert not (mod_root / "history/countries/GER - German_Republic.txt").exists()


# ── Issue #152: overriding inherited ideology file skips mod-defined IDs ─────


def test_overriding_inherited_ideology_file_skips_ideologies_already_in_mod(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "common/ideologies/00_ideologies.txt",
        "ideologies = {\n"
        "\tdemocratic = { color = { 0 0 255 } }\n"
        "\tfascism = { color = { 150 75 0 } }\n"
        "\tcommunism = { color = { 255 0 0 } }\n"
        "}\n",
    )

    mod = Mod(root, hoi4_install=game)
    mod.update_ideology("democratic", color=(10, 20, 30))
    mod.update_ideology(
        "fascism", color=(40, 50, 60), path="common/ideologies/00_ideologies.txt"
    )
    mod.save(require_changes=True)

    assert mod.load_diagnostics == ()
    assert not [
        issue for issue in mod.validate(stage="build") if issue.code == "duplicate_ideology_id"
    ]
    assert mod.get_ideology("democratic").color == (10, 20, 30)
    assert mod.get_ideology("fascism").color == (40, 50, 60)
    assert mod.get_ideology("communism").color == (255, 0, 0)

    reloaded = Mod(root, hoi4_install=game)
    assert reloaded.load_diagnostics == ()
    assert reloaded.get_ideology("democratic").color == (10, 20, 30)
    assert reloaded.get_ideology("fascism").color == (40, 50, 60)
    assert reloaded.get_ideology("communism").color == (255, 0, 0)


# ── Issues #163, #278, #279: atomic commit rollback on BaseException/modes ───


def test_interrupted_save_restores_all_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = Mod(tmp_path)
    mod.set_loc("key", "old")
    mod.set_loc("key", "alt", language="german")
    mod.save()
    files = list(tmp_path.rglob("*.yml"))
    assert len(files) == 2
    before = {path: path.read_bytes() for path in files}

    mod.set_loc("key", "new")
    mod.set_loc("key", "neu", language="german")

    replace = os.replace
    calls = 0

    def interrupt_second_replace(
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        destination: str | bytes | os.PathLike[str] | os.PathLike[bytes],
    ) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt()
        replace(source, destination)

    monkeypatch.setattr(os, "replace", interrupt_second_replace)
    with pytest.raises(KeyboardInterrupt):
        mod.save()

    assert {path: path.read_bytes() for path in files} == before


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="requires non-root POSIX permissions"
)
@pytest.mark.parametrize("readonly_first", [True, False])
def test_failed_save_restores_all_files_even_with_readonly_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readonly_first: bool
) -> None:
    folder = tmp_path / "common" / "scripted_triggers"
    folder.mkdir(parents=True)
    paths = [folder / "a.txt", folder / "b.txt"]
    for path in paths:
        path.write_text(f"{path.stem} = {{ always = yes }}\n", encoding="utf-8")
    originals = {path: path.read_bytes() for path in paths}

    readonly = paths[0] if readonly_first else paths[1]
    other = paths[1] if readonly_first else paths[0]
    readonly.chmod(0o444)
    other.chmod(0o644)
    try:
        mod = Mod(tmp_path)
        mod.update_definition("scripted_trigger", other.stem, "always = no")
        mod.update_definition("scripted_trigger", readonly.stem, "always = no")

        replace = os.replace
        calls = 0

        def fail_second(
            source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
            destination: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        ) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated commit failure")
            replace(source, destination)

        monkeypatch.setattr(os, "replace", fail_second)
        with pytest.raises(OSError, match="simulated commit failure"):
            mod.save(require_changes=True)

        assert calls == 2
        assert {path: path.read_bytes() for path in paths} == originals
        assert stat.S_IMODE(readonly.stat().st_mode) == 0o444
        assert stat.S_IMODE(other.stat().st_mode) == 0o644
    finally:
        readonly.chmod(0o644)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_failed_and_successful_save_preserve_original_file_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "common" / "scripted_triggers"
    folder.mkdir(parents=True)
    first = folder / "first.txt"
    second = folder / "second.txt"
    first.write_text("first = { always = yes }\n", encoding="utf-8")
    second.write_text("second = { always = yes }\n", encoding="utf-8")
    first.chmod(0o644)
    second.chmod(0o644)
    before = {
        path: (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        for path in (first, second)
    }

    mod = Mod(tmp_path)
    mod.update_definition("scripted_trigger", "first", "always = no")
    mod.update_definition("scripted_trigger", "second", "always = no")

    real_replace = os.replace
    calls = 0

    def fail_second(
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        destination: str | bytes | os.PathLike[str] | os.PathLike[bytes],
    ) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated commit failure")
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second)
    with pytest.raises(OSError, match="simulated commit failure"):
        mod.save(require_changes=True)

    assert calls == 2
    for path in (first, second):
        assert path.read_bytes() == before[path][0]
        assert stat.S_IMODE(path.stat().st_mode) == before[path][1]

    # Successful save also preserves existing modes.
    monkeypatch.setattr(os, "replace", real_replace)
    mod.save(require_changes=True)
    for path in (first, second):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644


# ── Issue #164: transaction rollback on BaseException ────────────────────────


@pytest.mark.parametrize("exc_cls", [KeyboardInterrupt, SystemExit])
def test_interrupted_transaction_restores_pending_changes(
    tmp_path: Path, exc_cls: type[BaseException]
) -> None:
    mod = Mod(tmp_path)
    mod.set_loc("before", "kept")
    before = mod.preview()

    with pytest.raises(exc_cls), mod.transaction():
        mod.set_loc("inside", "discarded")
        raise exc_cls()

    assert mod.preview() == before
    assert not mod._edit_failed


# ── Issues #167, #321, #383: standalone replace_path hides vanilla tags ──────


def _setup_replaced_country_tags(tmp_path: Path) -> tuple[Path, Path, Path]:
    game = tmp_path / "game"
    base = tmp_path / "base"
    mod_dir = tmp_path / "mod"
    base.mkdir()
    _write(game, "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(game, "common/countries/Germany.txt", "color = { 10 20 30 }\n")
    _write(
        game,
        "history/countries/GER - Germany.txt",
        "capital = 1\nset_politics = { ruling_party = fascism elections_allowed = no }\n",
    )
    _write(
        game,
        "history/states/1-Berlin.txt",
        (
            'state = { id = 1 name = "STATE_1" manpower = 100 state_category = rural '
            "provinces = { 1 } history = { owner = GER add_core_of = GER } }\n"
        ),
    )
    _write(mod_dir, "descriptor.mod", 'replace_path = "common/country_tags"\n')
    return game, base, mod_dir


def test_replace_path_country_tags_hides_vanilla_tags_without_base_mods(
    tmp_path: Path,
) -> None:
    game, base, mod_dir = _setup_replaced_country_tags(tmp_path)

    layered = Mod(mod_dir, hoi4_install=game, base_mod_paths=[base])
    mod = Mod(mod_dir, hoi4_install=game)

    assert mod.content_files("common/country_tags") == {}
    assert mod.is_country_tag_available("GER") is layered.is_country_tag_available("GER") is True
    assert mod.list_countries(include_vanilla=True) == []
    with pytest.raises(NotFoundError):
        mod.get_country("GER")

    created = mod.create_country("GER", "New Republic", capital=1)
    assert created.tag == "GER"
    result = mod.save(require_changes=True)
    assert result.written_files

    reloaded = Mod(mod_dir, hoi4_install=game)
    assert reloaded.get_country("GER", include_vanilla=False).name == "New Republic"
    assert "GER" in load_mod_tags(mod_dir)


def test_replace_path_overwrite_vanilla_still_registers_tag(tmp_path: Path) -> None:
    game, _, mod_dir = _setup_replaced_country_tags(tmp_path)
    mod = Mod(mod_dir, hoi4_install=game)

    mod.create_country("GER", "New Republic", capital=1, overwrite_vanilla=True)
    mod.save(require_changes=True)

    assert "GER" in load_mod_tags(mod_dir)


def test_partial_country_tag_override_excludes_hidden_vanilla_tag_and_refreshes_on_discard(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_dir = tmp_path / "mod"
    _write(game, "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(game, "common/country_tags/01_other.txt", 'FRA = "countries/France.txt"\n')
    _write(game, "common/countries/Germany.txt", "color = { 10 20 30 }\n")
    _write(game, "common/countries/France.txt", "color = { 30 40 50 }\n")
    _write(game, "history/countries/GER - Germany.txt", "capital = 1\n")
    _write(game, "history/countries/FRA - France.txt", "capital = 1\n")
    _write(
        game,
        "history/states/1-State.txt",
        'state = { id = 1 name = "STATE_1" manpower = 100 state_category = rural '
        "provinces = { 1 } history = { owner = FRA } }\n",
    )
    # Override 00_countries.txt without GER, keeping 01_other.txt (FRA) inherited.
    _write(mod_dir, "common/country_tags/00_countries.txt", "# GER removed\n")

    mod = Mod(mod_dir, hoi4_install=game)
    assert mod.is_country_tag_available("GER") is True
    assert mod.is_country_tag_available("FRA") is False
    assert mod.list_countries(include_vanilla=True) == ["FRA"]
    with pytest.raises(NotFoundError):
        mod.set_state_owner(1, "GER")

    # Adding replace_path to descriptor.mod takes effect on discard().
    _write(mod_dir, "descriptor.mod", 'replace_path = "common/country_tags"\n')
    mod.discard()
    assert mod.is_country_tag_available("FRA") is True
    assert mod.list_countries(include_vanilla=True) == []


# ── Issues #171, #309: moving decision category preserves inherited shadow ───


def test_moving_overridden_decision_category_keeps_empty_shadow_file(tmp_path: Path) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    rel_old = "common/decisions/categories/cats.txt"
    rel_new = "common/decisions/categories/00_cats.txt"

    _write(
        game,
        rel_old,
        "my_cat = {\n\ticon = old_icon\n}\nvanilla_hidden_cat = {\n\ticon = vanilla_icon\n}\n",
    )
    _write(mod_root, rel_old, "my_cat = {\n\ticon = mod_icon\n}\n")

    mod = Mod(mod_root, hoi4_install=game)
    assert "vanilla_hidden_cat" not in mod.list_decision_categories(include_vanilla=True)

    mod.update_decision_category("my_cat", icon="moved_icon", category_path=rel_new)
    mod.save(require_changes=True)

    assert (mod_root / rel_new).is_file()
    assert (mod_root / rel_old).is_file()

    reloaded = Mod(mod_root, hoi4_install=game)
    assert "vanilla_hidden_cat" not in reloaded.list_decision_categories(include_vanilla=True)
    assert reloaded.get_decision_category("my_cat").icon == "moved_icon"


def test_moving_sole_category_from_loaded_inherited_file_writes_empty_override(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(
        game,
        "common/decisions/categories/00_game_cats.txt",
        "vanilla_cat = {\n\ticon = generic_political_actions\n\tpriority = 10\n}\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.load_inherited_content("common/decisions/categories/00_game_cats.txt")
    mod.update_decision_category(
        "vanilla_cat",
        category_path="common/decisions/categories/moved_cats.txt",
    )
    mod.save(require_changes=True)

    shadow = mod_root / "common/decisions/categories/00_game_cats.txt"
    moved = mod_root / "common/decisions/categories/moved_cats.txt"
    assert moved.is_file()
    assert shadow.is_file()
    assert shadow.read_text(encoding="utf-8").strip() == ""

    reloaded = Mod(mod_root, hoi4_install=game)
    assert reloaded.resolve_content_path("common/decisions/categories/00_game_cats.txt") == shadow
    assert reloaded.list_decision_categories(include_vanilla=True) == ["vanilla_cat"]


def test_moving_sole_category_from_existing_layered_override_keeps_shadow_file(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    _write(base, "common/decisions/categories/00_base_cats.txt", "base_cat = {\n\ticon = x\n}\n")
    _write(mod_root, "common/decisions/categories/00_base_cats.txt", "base_cat = {\n\ticon = y\n}\n")

    mod = Mod(mod_root, base_mod_paths=[base])
    mod.update_decision_category(
        "base_cat",
        category_path="common/decisions/categories/moved_cats.txt",
    )
    mod.save(require_changes=True)

    shadow = mod_root / "common/decisions/categories/00_base_cats.txt"
    assert shadow.is_file()

    reloaded = Mod(mod_root, base_mod_paths=[base])
    assert reloaded.resolve_content_path("common/decisions/categories/00_base_cats.txt") == shadow
    assert reloaded.get_decision_category("base_cat").icon == "y"


# ── Issues #180, #292, #364: preview_summary() reports staged deletions ──────


def _mod_with_deletable_content(tmp_path: Path) -> Mod:
    root = tmp_path / "mod"
    _write(
        root,
        "common/ideas/TST_ideas.txt",
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tTST_spirit = {\n"
        "\t\t\tpicture = generic_political_support\n"
        "\t\t\tmodifier = { stability_factor = 0.05 }\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
    )
    _write(
        root,
        "events/TST_events.txt",
        "add_namespace = tst\n"
        "country_event = {\n"
        "\tid = tst.1\n"
        "\ttitle = tst.1.t\n"
        "\tdesc = tst.1.d\n"
        "\toption = { name = tst.1.a }\n"
        "}\n",
    )
    _write(
        root,
        "common/national_focus/TST_focus.txt",
        "focus_tree = {\n"
        "\tid = tst_focus\n"
        "\tcountry = { factor = 0 modifier = { add = 10 original_tag = TST } }\n"
        "\tfocus = { id = TST_one icon = GFX_goal_generic_production x = 0 y = 0 cost = 10 }\n"
        "}\n",
    )
    _write(
        root,
        "common/ideologies/TST_ideologies.txt",
        "ideologies = {\n\ttst_ideo = { color = { 10 20 30 } }\n}\n",
    )
    mod = Mod(root)
    mod.create_country("TST", "Testland")
    mod.save(require_changes=True)
    return Mod(root)


@pytest.mark.parametrize(
    ("delete", "item_id"),
    [
        pytest.param(lambda mod: mod.delete_idea("TST_spirit"), "TST_spirit", id="idea"),
        pytest.param(lambda mod: mod.delete_event("tst.1"), "tst.1", id="event"),
        pytest.param(lambda mod: mod.delete_focus_tree("tst_focus"), "tst_focus", id="focus-tree"),
        pytest.param(lambda mod: mod.delete_ideology("tst_ideo"), "tst_ideo", id="ideology"),
        pytest.param(lambda mod: mod.delete_country("TST"), "country TST: delete", id="country"),
    ],
)
def test_staged_deletion_is_reported_by_preview_summary(
    tmp_path: Path, delete: Callable[[Mod], None], item_id: str
) -> None:
    mod = _mod_with_deletable_content(tmp_path)
    delete(mod)

    assert mod.preview() != ""
    summary = mod.preview_summary()
    assert summary != "No semantic changes detected"
    assert item_id in summary

    result = mod.save(require_changes=True)
    assert result.written_files


def test_moving_objects_does_not_report_them_as_deleted_in_preview_summary(
    tmp_path: Path,
) -> None:
    mod = _mod_with_deletable_content(tmp_path)
    mod.update_event("tst.1", path="events/moved_events.txt")
    mod.update_idea("TST_spirit", path="common/ideas/moved_ideas.txt")
    mod.update_focus_tree("tst_focus", path="common/national_focus/moved_focus.txt")

    summary = mod.preview_summary()
    assert "event tst.1: delete" not in summary
    assert "idea TST_spirit: delete" not in summary
    assert "focus tree tst_focus: delete" not in summary


# ── Issues #198, #317: failed-edit recovery before later edits and no-op save ─


def test_rejected_update_country_edit_is_not_written_by_later_save(tmp_path: Path) -> None:
    grey = (128, 128, 128)
    leaked = (10, 20, 30)

    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abcland", color=grey)
    mod.save()
    mod = Mod(tmp_path)
    assert mod.get_country("ABC").color == grey

    with pytest.raises(ParseError):
        mod.update_country(
            "ABC",
            color=leaked,
            technologies={"not a technology": 1},
        )

    mod.update_country(
        "ABC",
        technologies={"infantry_weapons": 1},
        leader_name="New Leader",
    )
    mod.save()

    reloaded = Mod(tmp_path)
    assert reloaded.get_country("ABC").color == grey
    assert reloaded.get_country("ABC").technologies == {"infantry_weapons": 1}


def test_rejected_edit_preserves_prior_dirty_section_while_clearing_clean_section(
    tmp_path: Path,
) -> None:
    grey = (128, 128, 128)
    leaked = (10, 20, 30)

    mod = Mod(tmp_path)
    mod.create_country("ABC", "Abcland", color=grey)
    mod.save()
    mod = Mod(tmp_path)

    mod.set_loc("KEEP_ME", "kept")
    with pytest.raises(ParseError):
        mod.update_country(
            "ABC",
            color=leaked,
            technologies={"not a technology": 1},
        )
    mod.update_country("ABC", leader_name="Valid Leader")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert reloaded.get_loc("KEEP_ME") == "kept"
    assert reloaded.get_country("ABC").color == grey


def test_save_with_no_dirty_sections_clears_edit_failed(tmp_path: Path) -> None:
    mod = Mod(tmp_path)

    with pytest.raises(NotFoundError):
        mod.update_event("missing.1", title="x")
    assert mod._edit_failed

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        result = mod.save()

    assert result.no_changes
    assert not mod._edit_failed


def test_save_with_no_dirty_sections_reloads_partial_mutation_after_failed_edit(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(game_root, "common/country_tags/00_countries.txt", 'GER = "countries/Germany.txt"\n')
    _write(game_root, "common/countries/Germany.txt", "color = { 100 100 100 }\n")
    _write(
        game_root,
        "history/countries/GER - Germany.txt",
        'capital = 64\ncreate_equipment_variant = {\n\tname = "Panzer I"\n\ttype = light_tank_chassis_1\n}\n',
    )

    mod = Mod(mod_root, hoi4_install=game_root)
    original_history_path = mod.get_country("GER").history_path
    assert original_history_path is not None and original_history_path.is_relative_to(game_root)

    with pytest.raises(AlreadyExistsError):
        mod.create_equipment_variant(
            "GER",
            EquipmentVariant(name="Panzer I", equipment_type="light_tank_chassis_1"),
        )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        result = mod.save()

    assert result.no_changes
    assert not mod._edit_failed
    assert mod.get_country("GER").history_path == original_history_path


# ── Issue #205: malformed state files without a parseable ID ─────────────────


def test_malformed_state_without_parseable_id_is_reported_as_load_failure(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "history/states/1-Broken.txt",
        'state = {\n\tname = "Broken\n\tid = 1\n\tprovinces = { 1 }\n}\n',
    )

    mod = Mod(tmp_path)
    assert [d.section for d in mod.load_diagnostics] == ["state"]
    assert any(f.code == "load_failure" and f.severity == "error" for f in mod.validate())


def test_malformed_state_without_id_triggers_strict_loading(tmp_path: Path) -> None:
    _write(tmp_path, "history/states/999-Garbage.txt", "state = {\n\tmanpower = 500\n")

    with pytest.raises(LoadError):
        Mod(tmp_path, strict_loading=True)


def test_malformed_state_without_id_blocks_shadowing_state_override(tmp_path: Path) -> None:
    vanilla = tmp_path / "vanilla"
    _write(
        vanilla,
        "history/states/1-Vanilla.txt",
        "state = {\n\tid = 1\n\tmanpower = 1000\n\tprovinces = { 1 }\n}\n",
    )
    mod_dir = tmp_path / "mod"
    _write(mod_dir, "history/states/999-Garbage.txt", "state = {\n\tmanpower = 500\n")

    mod = Mod(mod_dir, hoi4_install=vanilla)
    mod.set_state_owner(1, "GER")
    with pytest.raises(SaveRefusedError):
        mod.save()


# ── Issue #206: transaction rollback restores read baselines ─────────────────


def test_rolled_back_transaction_does_not_pin_stale_read_baseline_for_unloaded_section(
    tmp_path: Path,
) -> None:
    events_path = _write(
        tmp_path,
        "events/tst_events.txt",
        "add_namespace = tst\n"
        "country_event = {\n"
        "\tid = tst.1\n"
        '\ttitle = "old_title"\n'
        '\tdesc = "old_desc"\n'
        "\toption = { name = tst.1.a }\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    with mod.transaction():
        mod.update_event("tst.1", title="trial_title")
        assert "trial_title" in mod.preview()

    _write(
        tmp_path,
        "events/tst_events.txt",
        "add_namespace = tst\n"
        "country_event = {\n"
        "\tid = tst.1\n"
        '\ttitle = "external_title"\n'
        '\tdesc = "old_desc"\n'
        "\toption = { name = tst.1.a }\n"
        "}\n",
    )

    assert mod.get_event("tst.1").title == "external_title"
    mod.update_event("tst.1", description="updated_desc")
    mod.save(require_changes=True)

    saved = events_path.read_text(encoding="utf-8")
    assert "external_title" in saved
    assert "updated_desc" in saved


def test_failed_transaction_does_not_pin_stale_target_baseline(tmp_path: Path) -> None:
    target = _write(
        tmp_path,
        "common/scripted_effects/custom.txt",
        "my_effect = {\n\tadd_political_power = 5\n}\n",
    )
    src = _write(tmp_path, "source.txt", "my_effect = {\n\tadd_political_power = 25\n}\n")

    mod = Mod(tmp_path)
    with pytest.raises(RuntimeError, match="abort trial"), mod.transaction():
        mod.import_script_file(src, "common/scripted_effects/custom.txt", overwrite=True)
        raise RuntimeError("abort trial")

    _write(
        tmp_path,
        "common/scripted_effects/custom.txt",
        "my_effect = {\n\tadd_political_power = 10\n}\n",
    )

    mod.import_script_file(src, "common/scripted_effects/custom.txt", overwrite=True)
    mod.save(require_changes=True)

    assert "add_political_power = 25" in target.read_text(encoding="utf-8")


def test_rolled_back_transaction_preserves_preexisting_read_baseline(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "events/tst_events.txt",
        "add_namespace = tst\n"
        "country_event = {\n"
        "\tid = tst.1\n"
        '\ttitle = "old_title"\n'
        '\tdesc = "old_desc"\n'
        "\toption = { name = tst.1.a }\n"
        "}\n",
    )

    mod = Mod(tmp_path)
    # Load events BEFORE the transaction so its baseline predates the transaction.
    assert mod.get_event("tst.1").title == "old_title"
    with mod.transaction():
        mod.update_event("tst.1", title="trial_title")

    _write(
        tmp_path,
        "events/tst_events.txt",
        "add_namespace = tst\n"
        "country_event = {\n"
        "\tid = tst.1\n"
        '\ttitle = "external_title"\n'
        '\tdesc = "old_desc"\n'
        "\toption = { name = tst.1.a }\n"
        "}\n",
    )

    mod.update_event("tst.1", description="updated_desc")
    with pytest.raises(ExternalModificationError):
        mod.save(require_changes=True)


# ── Issues #208, #314: editing loc preserves untouched shadowed keys ─────────


def test_editing_a_key_keeps_a_shadowed_key_of_the_same_file(tmp_path: Path) -> None:
    first = _write_yml(
        tmp_path,
        "localisation/english/a_l_english.yml",
        'l_english:\n SHARED_KEY:0 "from a"\n A_ONLY:0 "a only"\n',
    )
    second = _write_yml(
        tmp_path,
        "localisation/english/b_l_english.yml",
        'l_english:\n SHARED_KEY:0 "from b"\n B_ONLY:0 "b only"\n',
    )

    mod = Mod(tmp_path)
    shadowed = second if mod.get_loc("SHARED_KEY") == "from a" else first
    relative = shadowed.relative_to(tmp_path).as_posix()
    own_key = "B_ONLY" if shadowed is second else "A_ONLY"
    shared_line = next(
        line
        for line in shadowed.read_text(encoding="utf-8-sig").splitlines()
        if "SHARED_KEY" in line
    )

    mod.set_loc(own_key, "changed", path=relative)
    mod.save(require_changes=True)

    text = shadowed.read_text(encoding="utf-8-sig")
    assert "changed" in text
    assert shared_line in text.splitlines()


def test_editing_a_key_keeps_shadowed_duplicates_across_six_files(tmp_path: Path) -> None:
    paths: list[Path] = []
    for index in range(6):
        path = _write_yml(
            tmp_path,
            f"localisation/english/{index:02d}_l_english.yml",
            "l_english:\n"
            f' shared:0 "from file {index}" # keep this line\n'
            f' unique_{index}:0 "own {index}"\n',
        )
        paths.append(path)

    mod = Mod(tmp_path)
    for index, path in enumerate(paths):
        mod.set_loc(f"unique_{index}", f"changed {index}", path=path)
    mod.save(require_changes=True)

    lost = {
        path.name: path.read_text(encoding="utf-8")
        for index, path in enumerate(paths)
        if f'shared:0 "from file {index}" # keep this line'
        not in path.read_text(encoding="utf-8")
    }
    assert lost == {}


# ── Issue #261: inherited decision category conflict detection ───────────────


def test_load_inherited_decision_categories_rejects_mod_defined_id(tmp_path: Path) -> None:
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(
        base,
        "common/decisions/categories/00_categories.txt",
        "shared_cat = {\n\ticon = GFX_base_icon\n}\n",
    )

    mod = Mod(mod_root, base_mod_paths=[base])
    mod.create_decision_category("shared_cat", icon="GFX_mod_icon")

    with pytest.raises(ValueError, match="conflicts"):
        mod.load_inherited_content("common/decisions/categories/00_categories.txt")
    assert mod.get_decision_category("shared_cat").icon == "GFX_mod_icon"


def test_load_inherited_decision_categories_rejects_empty_disk_block_and_self_dup(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    _write(
        game,
        "common/decisions/categories/00_game.txt",
        "empty_cat = {\n\ticon = GFX_game_icon\n}\n",
    )
    _write(
        game,
        "common/decisions/categories/01_dup.txt",
        "dup_cat = { icon = a }\ndup_cat = { icon = b }\n",
    )
    _write(mod_root, "common/decisions/categories/mod_cats.txt", "empty_cat = { }\n")

    mod = Mod(mod_root, hoi4_install=game)
    with pytest.raises(ValueError, match="conflicts"):
        mod.load_inherited_content("common/decisions/categories/00_game.txt")
    with pytest.raises(ValueError, match="conflicts"):
        mod.load_inherited_content("common/decisions/categories/01_dup.txt")


def test_load_inherited_decision_categories_merges_with_decisions_only_category(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    _write(
        game,
        "common/decisions/categories/00_game.txt",
        "shared_cat = {\n\ticon = GFX_game_icon\n}\n",
    )
    _write(
        mod_root,
        "common/decisions/extra.txt",
        "shared_cat = {\n\tmy_dec = { cost = 10 }\n}\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.load_inherited_content("common/decisions/categories/00_game.txt")
    category = mod.get_decision_category("shared_cat")
    assert category.icon == "GFX_game_icon"
    assert [d.id for d in category.decisions] == ["my_dec"]


# ── Issues #272, #339: deleting sole inherited definition writes empty override


@pytest.mark.parametrize(
    ("kind", "relative", "definition_id", "content"),
    [
        (
            "scripted_effect",
            "common/scripted_effects/vanilla_solo.txt",
            "vanilla_solo_effect",
            "vanilla_solo_effect = {\n\tadd_political_power = 10\n}\n",
        ),
        (
            "scripted_trigger",
            "common/scripted_triggers/game.txt",
            "one",
            "one = { always = yes }\n",
        ),
    ],
)
def test_delete_sole_inherited_definition_writes_override_and_persists(
    tmp_path: Path, kind: str, relative: str, definition_id: str, content: str
) -> None:
    game_root = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(game_root, relative, content)

    mod = Mod(mod_root, hoi4_install=game_root)
    mod.delete_definition(kind, definition_id)

    override = mod_root / relative
    assert Path(relative).name in mod.preview()
    result = mod.save(require_changes=True)
    assert override in result.written_files
    assert override.is_file()

    reloaded = Mod(mod_root, hoi4_install=game_root)
    assert reloaded.get_definition(kind, definition_id, default=None) is None


# ── Issue #305: subdirectory output paths survive save and reload ────────────


def test_created_character_in_subdirectory_survives_save(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_character(
        "ABC",
        Character(id="ABC_extra", name="Extra"),
        recruit=False,
        path="common/characters/sub/extra.txt",
    )
    mod.save(require_changes=True)

    assert (tmp_path / "common/characters/sub/extra.txt").is_file()
    assert "ABC_extra" in mod.list_characters()
    assert "ABC_extra" in Mod(tmp_path).list_characters()


def test_nested_paths_survive_save_across_peer_content_sections(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_idea("ABC_nested_idea", path="common/ideas/sub/extra.txt")
    mod.create_event("nested.1", title="t", description="d")
    mod.update_event("nested.1", path="events/sub/extra.txt")
    mod.create_focus_tree("nested_tree", "ABC")
    mod.update_focus_tree("nested_tree", path="common/national_focus/sub/extra.txt")
    mod.create_bookmark("NESTED_BM", date="1936.1.1.12", path="common/bookmarks/sub/extra.txt")
    mod.create_ideology("nested_ideo", path="common/ideologies/sub/extra.txt")
    mod.create_dynamic_modifier("nested_dyn", path="common/dynamic_modifiers/sub/extra.txt")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert "ABC_nested_idea" in reloaded.list_ideas()
    assert "nested.1" in reloaded.list_events()
    assert "nested_tree" in reloaded.list_focus_trees()
    assert "NESTED_BM" in reloaded.list_bookmarks()
    assert "nested_ideo" in reloaded.list_ideologies()
    assert "nested_dyn" in reloaded.list_dynamic_modifiers()


# ── Issue #374: directory output paths refused at edit time ──────────────────


def test_directory_output_paths_are_refused_by_edits(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_country("ABC", "Test Country")
    mod.create_focus_tree("abc_focus", "ABC")
    mod.save(require_changes=True)

    ideas_dir = tmp_path / "common" / "ideas"
    ideas_dir.mkdir(parents=True, exist_ok=True)
    focus_dir = tmp_path / "common" / "national_focus"
    focus_dir.mkdir(parents=True, exist_ok=True)

    with pytest.raises((ValueError, IsADirectoryError)):
        mod.create_idea("ABC_industry", path="common/ideas")
    with pytest.raises((ValueError, IsADirectoryError)):
        mod.update_focus_tree("abc_focus", path="common/national_focus")
    with pytest.raises((ValueError, IsADirectoryError)):
        mod.create_idea("ABC_trailing", path="common/ideas/")

    assert mod.preview() == ""
    assert ideas_dir.is_dir()
    assert focus_dir.is_dir()


# ── Issue #406 (_preview.py half): digit-leading country tags in summaries ───


def test_preview_summary_recognizes_digit_leading_country_tags(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_focus_tree("num_tree", "1ST")
    mod.add_focus(
        "num_tree",
        Focus(
            id="1ST_expand",
            completion_reward=(
                "1ST = { transfer_state = 10 }\n"
                "10 = { add_core_of = 1ST }\n"
                "10 = { remove_core_of = 00A }\n"
                "1ST = { end_puppet = 00A }\n"
                "1ST = { add_to_faction = 00A }\n"
                "1ST = { declare_war_on = { target = 00A type = annex_everything } }\n"
            ),
        ),
    )

    summary = mod.preview_summary()
    assert "transfer state 10 to 1ST" in summary
    assert "add 1ST core on state 10" in summary
    assert "remove 00A core from state 10" in summary
    assert "end puppet 00A under 1ST" in summary
    assert "00A joins 1ST faction" in summary
    assert "1ST declares war on 00A" in summary
