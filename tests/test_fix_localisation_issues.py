"""Regression tests for localisation issues (#105, #129, #170, #175, #177,
#202, #241, #253, #267, #284, #326, #331, #341, #354, #357, #358).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hoi4 import Mod, NotFoundError, ReadOnlyError
from hoi4.localisation import (
    localisation_header_language,
    localisation_keys_in,
    parse_localization_file,
    serialize_localization_file,
)

BOM = b"\xef\xbb\xbf"


def _write_yml(root: Path, relative: str, body: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(BOM + body.encode("utf-8"))
    return path


# ── #105, #175, #267, #354: invalid / unsafe localisation keys ───────────────


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "   ",
        ":0",
        "#leading_hash",
        "GER_flag text",
        "two words",
        "GER_flag:extra",
        "GER_name\nTST_name",
        "GER_name\rTST_name",
        "GER_name\x00TST_name",
        'OK_KEY:0 "text"\nINJECTED_entry',
        'BAD"QUOTE',
        "BAD\u2028KEY",
    ],
)
def test_set_loc_and_serializer_reject_unrepresentable_keys(
    tmp_path: Path, bad_key: str
) -> None:
    mod = Mod(tmp_path)
    with pytest.raises(ValueError):
        mod.set_loc(bad_key, "Value")
    assert mod.preview() == ""
    assert mod.all_loc() == {}

    with pytest.raises(ValueError):
        serialize_localization_file({bad_key: "Value"})


@pytest.mark.parametrize("key", ["GER_flag#1", "hash#key", "LOC_hash#key"])
def test_set_loc_keys_with_interior_hash_round_trip(tmp_path: Path, key: str) -> None:
    mod = Mod(tmp_path)
    mod.set_loc(key, "Kept text")
    mod.save(require_changes=True)
    reloaded = Mod(tmp_path)
    assert reloaded.get_loc(key) == "Kept text"


def test_set_loc_rejects_none_key(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    with pytest.raises(TypeError):
        mod.set_loc(None, "Value")  # type: ignore[arg-type]


def test_set_loc_still_accepts_version_suffix_keys(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.set_loc("GER_anschluss:0", "Anschluss")
    mod.save(require_changes=True)
    reloaded = Mod(tmp_path)
    assert reloaded.get_loc("GER_anschluss") == "Anschluss"


# ── #253, #326: Unicode / control line separators inside YML values ──────────


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", "\x0c", "\x0b"])
def test_localisation_preserves_unicode_and_control_line_separators(
    tmp_path: Path, separator: str
) -> None:
    value = f"First{separator}Second"
    mod = Mod(tmp_path)
    mod.set_loc("TEST_KEY", value)
    result = mod.save(require_changes=True)
    assert len(result.written_files) == 1

    yml_path = result.written_files[0]
    assert parse_localization_file(yml_path) == {"TEST_KEY": value}
    assert "TEST_KEY" in localisation_keys_in(yml_path.read_text(encoding="utf-8-sig"))
    assert localisation_header_language(yml_path.read_text(encoding="utf-8-sig")) == "english"

    reloaded = Mod(tmp_path)
    assert reloaded.get_loc("TEST_KEY") == value

    # Patching another key in the same file keeps the separator entry intact.
    reloaded.set_loc("OTHER_KEY", "Other", path=yml_path)
    reloaded.save(require_changes=True)
    assert parse_localization_file(yml_path) == {"TEST_KEY": value, "OTHER_KEY": "Other"}


# ── #170, #241: replace/ folder precedence regardless of traversal order ─────


def test_mod_replace_localisation_wins_over_normal_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "localisation" / "english"
    normal = folder / "other" / "normal_l_english.yml"
    normal.parent.mkdir(parents=True)
    normal.write_text('l_english:\n KEY:0 "Normal"\n', encoding="utf-8-sig")
    replacement = folder / "replace" / "override_l_english.yml"
    replacement.parent.mkdir()
    replacement.write_text('l_english:\n KEY:0 "Override"\n', encoding="utf-8-sig")

    original_rglob = Path.rglob

    def ordered_rglob(path: Path, pattern: str):
        if path == folder and pattern == "*.yml":
            return iter([replacement, normal])
        return original_rglob(path, pattern)

    monkeypatch.setattr(Path, "rglob", ordered_rglob)
    mod = Mod(tmp_path)
    assert mod.get_loc("KEY") == "Override"
    assert mod.all_loc()["KEY"] == "Override"


def test_base_mod_replace_entry_wins_over_subfolder_file(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    (base / "descriptor.mod").write_text('name = "base"\n', encoding="utf-8")
    _write_yml(
        base,
        "localisation/english/replace/fix_l_english.yml",
        'l_english:\n KEY:0 "Replaced"\n',
    )
    _write_yml(
        base,
        "localisation/english/zz/deep_l_english.yml",
        'l_english:\n KEY:0 "Normal"\n',
    )
    top = tmp_path / "mod"
    top.mkdir()
    (top / "descriptor.mod").write_text('name = "mod"\n', encoding="utf-8")

    mod = Mod(top, base_mod_paths=[base])
    assert mod.get_loc("KEY") == "Replaced"
    assert mod.all_loc()["KEY"] == "Replaced"


# ── #177: copy_loc_to_languages keeps existing game translations ─────────────


def test_copy_loc_to_languages_keeps_game_translation_without_base_mods(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    _write_yml(
        game,
        "localisation/english/vanilla_l_english.yml",
        'l_english:\n GER_anschluss:0 "Anschluss"\n',
    )
    _write_yml(
        game,
        "localisation/german/vanilla_l_german.yml",
        'l_german:\n GER_anschluss:0 "Anschluss (de)"\n',
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.set_loc("GER_anschluss", "Anschluss (mod)")
    assert mod.get_loc("GER_anschluss", language="german") == "Anschluss (de)"

    written = mod.copy_loc_to_languages(["GER_anschluss"], ["german"])
    assert written == {"german": []}
    assert mod.get_loc("GER_anschluss", language="german") == "Anschluss (de)"
    mod.save()
    german_file = mod_root / "localisation" / "german" / "mod_l_german.yml"
    assert not german_file.exists() or parse_localization_file(german_file) == {}

    # overwrite=True explicitly overrides the game translation.
    written_overwrite = mod.copy_loc_to_languages(
        ["GER_anschluss"], ["german"], overwrite=True
    )
    assert written_overwrite == {"german": ["GER_anschluss"]}
    assert mod.get_loc("GER_anschluss", language="german") == "Anschluss (mod)"


# ── #129, #202, #331, #341: game-only / inherited keys with base_mod_paths ──


def test_delete_loc_of_game_only_key_raises_read_only_with_base_mods(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write_yml(
        game,
        "localisation/english/game_l_english.yml",
        'l_english:\n GAME_a:0 "A"\n GAME_b:0 "B"\n',
    )
    _write_yml(
        base,
        "localisation/english/base_l_english.yml",
        'l_english:\n BASE_x:0 "X"\n',
    )
    (base / "descriptor.mod").write_text('name = "Base"\n', encoding="utf-8")

    mod = Mod(mod_root, hoi4_install=game, base_mod_paths=[base])
    assert mod.get_loc("GAME_a") == "A"

    with pytest.raises(ReadOnlyError, match=r"set_loc\(\)"):
        mod.delete_loc("GAME_a")

    assert mod.preview() == ""
    assert not mod.save(require_changes=False).written_files
    assert not (mod_root / "localisation" / "english" / "game_l_english.yml").exists()


def test_copy_loc_to_languages_rejects_explicit_inherited_keys_with_base_mods(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write_yml(
        game,
        "localisation/english/game_l_english.yml",
        'l_english:\n KEY_GAME:0 "Game text"\n',
    )
    _write_yml(
        base,
        "localisation/english/base_l_english.yml",
        'l_english:\n BASE_ONLY:0 "Base only"\n',
    )

    mod = Mod(mod_root, hoi4_install=game, base_mod_paths=[base])
    with pytest.raises(NotFoundError, match="KEY_GAME"):
        mod.copy_loc_to_languages(keys=["KEY_GAME"], languages=["german"])
    with pytest.raises(NotFoundError, match="BASE_ONLY"):
        mod.copy_loc_to_languages(keys=["BASE_ONLY"], languages=["german"])
    assert mod.get_loc("BASE_ONLY", language="german", default=None) is None
    assert mod.preview() == ""


# ── #358: moving inherited key to mod file then deleting uncovers inherited ──


def test_deleting_moved_inherited_key_uncovers_inherited_text(tmp_path: Path) -> None:
    game = tmp_path / "game"
    base = tmp_path / "base"
    root = tmp_path / "mod"
    root.mkdir()
    _write_yml(
        game,
        "localisation/english/game_l_english.yml",
        'l_english:\n GAME_NAME:0 "Game Name"\n GAME_OTHER:0 "Other"\n',
    )
    (base / "descriptor.mod").parent.mkdir(parents=True, exist_ok=True)
    (base / "descriptor.mod").write_text('name = "Base"\n', encoding="utf-8")
    _write_yml(
        base,
        "localisation/english/base_l_english.yml",
        'l_english:\n BASE_OTHER:0 "Base Other"\n',
    )

    mod = Mod(root, hoi4_install=game, base_mod_paths=(base,))
    assert mod.get_loc("GAME_NAME") == "Game Name"

    mod.set_loc(
        "GAME_NAME",
        "Mod Name",
        path="localisation/english/overrides_l_english.yml",
    )
    assert mod.get_loc("GAME_NAME") == "Mod Name"
    mod.delete_loc("GAME_NAME")
    assert mod.get_loc("GAME_NAME") == "Game Name"
    assert mod.get_loc("GAME_NAME", include_vanilla=False, default=None) is None
    assert mod.preview() == ""

    mod.save(require_changes=False)
    assert not (root / "localisation" / "english" / "game_l_english.yml").exists()

    reloaded = Mod(root, hoi4_install=game, base_mod_paths=(base,))
    assert reloaded.get_loc("GAME_NAME", default=None) == "Game Name"
    assert reloaded.get_loc("GAME_OTHER", default=None) == "Other"
    assert reloaded.get_loc("BASE_OTHER", default=None) == "Base Other"


# ── #284, #357: delete_loc removes duplicate mod entries across files ────────


def test_delete_loc_removes_key_present_in_multiple_mod_files(tmp_path: Path) -> None:
    _write_yml(
        tmp_path,
        "localisation/english/aaa_l_english.yml",
        'l_english:\n MY_KEY:0 "From A"\n KEEP_A:0 "Keep A"\n',
    )
    _write_yml(
        tmp_path,
        "localisation/english/zzz_l_english.yml",
        'l_english:\n MY_KEY:0 "From B"\n KEEP_B:0 "Keep B"\n',
    )

    mod = Mod(tmp_path)
    mod.delete_loc("MY_KEY")
    with pytest.raises(NotFoundError):
        mod.get_loc("MY_KEY")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    assert "MY_KEY" not in reloaded.all_loc()
    with pytest.raises(NotFoundError):
        reloaded.get_loc("MY_KEY")
    assert reloaded.get_loc("KEEP_A") == "Keep A"
    assert reloaded.get_loc("KEEP_B") == "Keep B"
