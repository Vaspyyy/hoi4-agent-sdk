"""Tests for Lua defines authoring, bookmark tension dates, and HOI4 smoke runner."""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from hoi4 import (
    ExternalModificationError,
    Mod,
    NotFoundError,
    ProcessExecutionResult,
    ReadOnlyError,
    SmokeRunConfig,
    build_hoi4_command,
    detect_paradox_user_dir,
    format_lua_literal,
    format_smoke_run_report,
    inspect_launcher_settings,
    load_defines_file,
    parse_defines_text,
    patch_defines_text,
    prepare_isolated_user_dir,
    run_hoi4_smoke,
)
from hoi4.bookmarks import patch_bookmark_dates_defines


# ── Helpers ──────────────────────────────────────────────────────


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_fake_install(
    root: Path,
    *,
    exe_script: str | None = None,
    game_data_path: str = "$LINUX_DATA_HOME/Paradox Interactive/Hearts of Iron IV",
    exe_args: list[str] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    settings = {
        "gameId": "hoi4",
        "displayName": "Hearts of Iron IV",
        "version": "Operation Postern v1.20.2.1.0f3f (cd8b)",
        "rawVersion": "1.20.2.1",
        "gameDataPath": game_data_path,
        "exePath": "./run_hoi4",
        "exeArgs": ["-gdpr-compliant"] if exe_args is None else exe_args,
        "alternativeExecutables": [
            {
                "label": {"en": "Open game in Debug Mode"},
                "exePath": "./run_hoi4",
                "exeArgs": ["-gdpr-compliant", "-debug_mode"],
            }
        ],
    }
    (root / "launcher-settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    exe = root / "run_hoi4"
    if exe_script is not None:
        exe.write_text(exe_script, encoding="utf-8")
    else:
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return root


# ── Lua defines parser & patcher ─────────────────────────────────


def test_parse_and_format_all_supported_lua_literal_types() -> None:
    source = """-- header comment
NDefines.NGame.START_DATE = "2020.1.1.12" -- trailing comment
NDefines.NGame.SINGLE_QUOTED = 'hello\\nworld'
NDefines.NGame.LAG_DAYS_FOR_PAUSE = 25
NDefines.NDiplomacy.MIN_OPINION_VALUE = -100
NDefines.NDiplomacy.TENSION_TIME_SCALE_MONTHLY_FACTOR = -0.005
NDefines.NGame.ENABLE_SOMETHING = true
NDefines.NGame.DISABLE_SOMETHING = false
NDefines.NGame.GAME_SPEED_SECONDS = { 2.0, 0.5, 0.2, 0.1, 0.0 }
NDefines.NGeography.MEDITERRANEAN_SEA_REGIONS = { 29, 68, 69, }
NDefines.NGame.TAGS = { "ISR", "EGY", "JOR" }
NDefines.NGame.EMPTY_LIST = { }
NDefines_Graphics.NGraphics.CAMERA_ZOOM_SPEED = 50
"""
    entries = parse_defines_text(source)
    by_pair = {(item.namespace, item.key): item for item in entries}

    assert by_pair[("NGame", "START_DATE")].value == "2020.1.1.12"
    assert by_pair[("NGame", "SINGLE_QUOTED")].value == "hello\nworld"
    assert by_pair[("NGame", "LAG_DAYS_FOR_PAUSE")].value == 25
    assert type(by_pair[("NGame", "LAG_DAYS_FOR_PAUSE")].value) is int
    assert by_pair[("NDiplomacy", "MIN_OPINION_VALUE")].value == -100
    assert by_pair[("NDiplomacy", "TENSION_TIME_SCALE_MONTHLY_FACTOR")].value == -0.005
    assert by_pair[("NGame", "ENABLE_SOMETHING")].value is True
    assert by_pair[("NGame", "DISABLE_SOMETHING")].value is False
    assert by_pair[("NGame", "GAME_SPEED_SECONDS")].value == [2.0, 0.5, 0.2, 0.1, 0.0]
    assert by_pair[("NGeography", "MEDITERRANEAN_SEA_REGIONS")].value == [29, 68, 69]
    assert by_pair[("NGame", "TAGS")].value == ["ISR", "EGY", "JOR"]
    assert by_pair[("NGame", "EMPTY_LIST")].value == []
    assert by_pair[("NGraphics", "CAMERA_ZOOM_SPEED")].root == "NDefines_Graphics"

    assert format_lua_literal("2020.1.1.12") == '"2020.1.1.12"'
    assert format_lua_literal(42) == "42"
    assert format_lua_literal(-0.005) == "-0.005"
    assert format_lua_literal(True) == "true"
    assert format_lua_literal(False) == "false"
    assert format_lua_literal([1, 2, 3]) == "{ 1, 2, 3 }"
    assert format_lua_literal(["a", "b"]) == '{ "a", "b" }'
    assert format_lua_literal([]) == "{ }"


def test_parse_nested_vanilla_tables_and_skip_complex_expressions() -> None:
    vanilla = """NDefines = {
    NGame = {
        START_DATE = "1936.1.1.12",
        GAME_SPEED_SECONDS = { 2.0, 0.5, 0.2, 0.1, 0.0 },
        COMPUTED_COLOR = { 120.0/360.0, 0.95, 0.86 },
        NESTED_PRESETS = { { 1, 2 }, { 3, 4 } },
        MAX_EFFECT_ITERATION = 1000,
    },
    NDiplomacy = {
        TENSION_TIME_SCALE_START_DATE = "1936.1.1.12",
    },
}
NDefines_Graphics = {
    NGraphics = {
        CAMERA_ZOOM_SPEED = 50,
    },
}
"""
    entries = parse_defines_text(vanilla)
    values = {(e.root, e.namespace, e.key): e.value for e in entries}

    assert values[("NDefines", "NGame", "START_DATE")] == "1936.1.1.12"
    assert values[("NDefines", "NGame", "GAME_SPEED_SECONDS")] == [2.0, 0.5, 0.2, 0.1, 0.0]
    assert values[("NDefines", "NGame", "MAX_EFFECT_ITERATION")] == 1000
    assert values[("NDefines", "NDiplomacy", "TENSION_TIME_SCALE_START_DATE")] == "1936.1.1.12"
    assert values[("NDefines_Graphics", "NGraphics", "CAMERA_ZOOM_SPEED")] == 50
    assert ("NDefines", "NGame", "COMPUTED_COLOR") not in values
    assert ("NDefines", "NGame", "NESTED_PRESETS") not in values


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_patch_defines_preserves_comments_untouched_lua_and_line_endings(newline: str) -> None:
    lines = [
        "-- NDefines.NGame.START_DATE = \"1936.1.1.12\"",
        '--[=[ NDefines.NGame.END_DATE = "1949.1.1.1" ]=]',
        'local helper = "NDefines.NGame.START_DATE = \\"1936.1.1.12\\""',
        "local scale = 2",
        "NDefines.NGame.COMPUTED = scale * 10 -- untouched computed Lua",
        'NDefines.NGame.START_DATE = "1936.1.1.12" -- start comment',
        "NDefines.NGame.LAG_DAYS_FOR_PAUSE = 25 -- pause comment",
        "NDefines.NGame.GAME_SPEED_SECONDS = { 2.0, 0.5, 0.2, 0.1, 0.0 }",
        "NDefines.NGame.USE_FEATURE = false",
    ]
    original = newline.join(lines) + newline

    patched = patch_defines_text(
        original,
        {
            ("NGame", "START_DATE"): "2020.1.1.12",
            ("NGame", "LAG_DAYS_FOR_PAUSE"): 60,
            ("NGame", "GAME_SPEED_SECONDS"): [1.5, 0.4, 0.2, 0.1, 0.0],
            ("NGame", "USE_FEATURE"): True,
            ("NDiplomacy", "TENSION_TIME_SCALE_START_DATE"): "2020.1.1.12",
        },
    )

    assert patched.startswith(newline.join(lines[:5]) + newline)
    assert f'NDefines.NGame.START_DATE = "2020.1.1.12" -- start comment{newline}' in patched
    assert f"NDefines.NGame.LAG_DAYS_FOR_PAUSE = 60 -- pause comment{newline}" in patched
    assert (
        f"NDefines.NGame.GAME_SPEED_SECONDS = {{ 1.5, 0.4, 0.2, 0.1, 0.0 }}{newline}" in patched
    )
    assert f"NDefines.NGame.USE_FEATURE = true{newline}" in patched
    assert (
        f'NDefines.NDiplomacy.TENSION_TIME_SCALE_START_DATE = "2020.1.1.12"{newline}' in patched
    )
    # Noop re-patch produces byte-identical output.
    assert (
        patch_defines_text(
            patched,
            {
                ("NGame", "START_DATE"): "2020.1.1.12",
                ("NGame", "LAG_DAYS_FOR_PAUSE"): 60,
                ("NGame", "GAME_SPEED_SECONDS"): [1.5, 0.4, 0.2, 0.1, 0.0],
                ("NGame", "USE_FEATURE"): True,
                ("NDiplomacy", "TENSION_TIME_SCALE_START_DATE"): "2020.1.1.12",
            },
        )
        == patched
    )


def test_patch_defines_in_nested_table_and_deletions() -> None:
    nested = (
        "-- file header\n"
        "NDefines = {\n"
        "\tNGame = {\n"
        '\t\tSTART_DATE = "1936.1.1.12", -- keep comment\n'
        "\t\tREMOVE_ME = 99,\n"
        "\t\tKEEP_ME = true,\n"
        "\t},\n"
        "}\n"
    )
    patched = patch_defines_text(
        nested,
        {("NGame", "START_DATE"): "2020.1.1.12"},
        deletions=[("NGame", "REMOVE_ME")],
    )
    assert '-- file header\n' in patched
    assert '\t\tSTART_DATE = "2020.1.1.12", -- keep comment\n' in patched
    assert "REMOVE_ME" not in patched
    assert "\t\tKEEP_ME = true,\n" in patched

    inline_semicolon = "NDefines.NGame.A = 1; NDefines.NGame.B = 2\n"
    after_inline_del = patch_defines_text(inline_semicolon, deletions=[("NGame", "A")])
    assert after_inline_del == "NDefines.NGame.B = 2\n"


def test_patch_defines_rejects_computed_rhs_and_bad_types() -> None:
    with pytest.raises(ValueError, match=r"Unsupported Lua expression for NDefines\.NGame\.FOO"):
        patch_defines_text("NDefines.NGame.FOO = 1 + 2\n", {("NGame", "FOO"): 5})

    with pytest.raises(ValueError, match=r"Unsupported Lua expression for NDefines\.NGame\.FOO"):
        patch_defines_text("NDefines.NGame.FOO = compute()\n", deletions=[("NGame", "FOO")])

    with pytest.raises(ValueError, match="Invalid define namespace"):
        patch_defines_text("", {("end", "FOO"): 1})

    with pytest.raises(ValueError, match="finite float"):
        format_lua_literal(float("nan"))

    with pytest.raises(TypeError, match="Unsupported define"):
        format_lua_literal({"a": 1})  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="Unsupported define array element"):
        format_lua_literal([[1, 2]])  # type: ignore[list-item]


def test_bool_vs_int_distinction_when_patching() -> None:
    original = "NDefines.NGame.FLAG = 1\n"
    patched = patch_defines_text(original, {("NGame", "FLAG"): True})
    assert patched == "NDefines.NGame.FLAG = true\n"


def test_real_hoi4_install_defines_parse_if_present() -> None:
    install = Path(
        os.environ.get(
            "HOI4_INSTALL_DIR",
            str(Path.home() / ".local" / "share" / "Steam" / "steamapps" / "common" / "Hearts of Iron IV"),
        )
    )
    vanilla_defines = install / "common" / "defines" / "00_defines.lua"
    if not vanilla_defines.is_file():
        pytest.skip("Installed HOI4 00_defines.lua not present")
    entries = load_defines_file(vanilla_defines)
    by_key = {(e.namespace, e.key): e.value for e in entries}
    assert len(by_key) > 2000
    assert by_key[("NGame", "START_DATE")] == "1936.1.1.12"
    assert by_key[("NDiplomacy", "TENSION_TIME_SCALE_START_DATE")] == "1936.1.1.12"
    assert isinstance(by_key[("NGame", "GAME_SPEED_SECONDS")], list)


# ── Mod Defines API & Bookmark Date Range ────────────────────────


def test_mod_defines_crud_vanilla_inheritance_transactions_and_reload(tmp_path: Path) -> None:
    game_root = tmp_path / "game"
    _write_text(
        game_root / "common/defines/00_defines.lua",
        'NDefines = {\n'
        '\tNGame = {\n'
        '\t\tSTART_DATE = "1936.1.1.12",\n'
        '\t\tEND_DATE = "1949.1.1.1",\n'
        '\t\tGAME_SPEED_SECONDS = { 2.0, 0.5, 0.2, 0.1, 0.0 },\n'
        '\t},\n'
        '\tNDiplomacy = {\n'
        '\t\tTENSION_TIME_SCALE_START_DATE = "1936.1.1.12",\n'
        '\t},\n'
        '}\n',
    )
    _write_text(
        game_root / "common/defines/00_graphics.lua",
        "NDefines_Graphics = {\n\tNGraphics = {\n\t\tCAMERA_ZOOM_SPEED = 50,\n\t},\n}\n",
    )

    mod_root = tmp_path / "mod"
    _write_text(mod_root / "descriptor.mod", 'name = "Defines Test"\n')
    custom_file = _write_text(
        mod_root / "common/defines/01_custom.lua",
        "-- keep my header\n"
        "local untouched = 7\n"
        "NDefines.NGame.LAG_DAYS_FOR_PAUSE = 30 -- keep inline\n",
    )

    mod = Mod(mod_root, hoi4_install=game_root)

    # Lazy loading: defines not loaded until accessed.
    assert "defines" not in mod._section_loaded
    assert mod.list_defines() == [("NGame", "LAG_DAYS_FOR_PAUSE")]
    assert "defines" in mod._section_loaded

    # Vanilla inheritance + namespace filter.
    all_defs = mod.list_defines(include_vanilla=True)
    assert ("NGame", "START_DATE") in all_defs
    assert ("NDiplomacy", "TENSION_TIME_SCALE_START_DATE") in all_defs
    assert ("NGraphics", "CAMERA_ZOOM_SPEED") in all_defs
    assert mod.list_defines(include_vanilla=True, namespace="NDiplomacy") == [
        ("NDiplomacy", "TENSION_TIME_SCALE_START_DATE")
    ]

    # Lookups with default / include_vanilla / copy safety / NotFoundError.
    assert mod.get_define("NGame", "LAG_DAYS_FOR_PAUSE") == 30
    assert mod.get_define("NGame", "START_DATE") == "1936.1.1.12"
    assert mod.get_define("NGame", "START_DATE", default="missing", include_vanilla=False) == "missing"
    assert mod.get_define("NGame", "NO_SUCH_KEY", "fallback") == "fallback"
    speeds = mod.get_define("NGame", "GAME_SPEED_SECONDS")
    assert speeds == [2.0, 0.5, 0.2, 0.1, 0.0]
    assert isinstance(speeds, list)
    speeds.append(99.0)
    assert mod.get_define("NGame", "GAME_SPEED_SECONDS") == [2.0, 0.5, 0.2, 0.1, 0.0]
    with pytest.raises(NotFoundError, match="START_DATE"):
        mod.get_define("NGame", "START_DAT")

    # Deleting a vanilla-only define raises ReadOnlyError.
    with pytest.raises(ReadOnlyError, match="set_define"):
        mod.delete_define("NGame", "START_DATE")

    # Transaction dry run rolls back cleanly.
    with mod.transaction():
        mod.set_define("NGame", "LAG_DAYS_FOR_PAUSE", 45)
        mod.set_define("NGraphics", "CAMERA_ZOOM_SPEED", 80)
        assert mod.get_define("NGame", "LAG_DAYS_FOR_PAUSE") == 45
        assert mod.get_define("NGraphics", "CAMERA_ZOOM_SPEED") == 80
        assert "NDefines_Graphics.NGraphics.CAMERA_ZOOM_SPEED = 80" in mod.preview()
        assert "define NGame.LAG_DAYS_FOR_PAUSE: set" in mod.preview_summary()
    assert mod.get_define("NGame", "LAG_DAYS_FOR_PAUSE") == 30
    assert mod.get_define("NGraphics", "CAMERA_ZOOM_SPEED") == 50

    # Real edits + save (exercises HOI4_VERIFY_RELOAD=1).
    mod.set_define("NGame", "LAG_DAYS_FOR_PAUSE", 45)
    mod.set_define("NGame", "GAME_SPEED_SECONDS", [1.0, 0.5, 0.2, 0.1, 0.0])
    mod.set_define("NGraphics", "CAMERA_ZOOM_SPEED", 75)
    result = mod.save(require_changes=True)
    assert custom_file in result.written_files
    assert (mod_root / "common/defines/zz_mod_defines.lua") in result.written_files

    custom_text = custom_file.read_text(encoding="utf-8")
    assert "-- keep my header\n" in custom_text
    assert "local untouched = 7\n" in custom_text
    assert "NDefines.NGame.LAG_DAYS_FOR_PAUSE = 45 -- keep inline\n" in custom_text

    default_text = (mod_root / "common/defines/zz_mod_defines.lua").read_text(encoding="utf-8")
    assert "NDefines.NGame.GAME_SPEED_SECONDS = { 1.0, 0.5, 0.2, 0.1, 0.0 }\n" in default_text
    assert "NDefines_Graphics.NGraphics.CAMERA_ZOOM_SPEED = 75\n" in default_text

    # Delete custom define: keeps comments/untouched Lua in custom_file.
    mod.delete_define("NGame", "LAG_DAYS_FOR_PAUSE")
    assert mod.get_define("NGame", "LAG_DAYS_FOR_PAUSE", default=None) is None
    mod.save(require_changes=True)
    after_del = custom_file.read_text(encoding="utf-8")
    assert "-- keep my header\n" in after_del
    assert "local untouched = 7\n" in after_del
    assert "LAG_DAYS_FOR_PAUSE" not in after_del

    # Delete all defines in zz_mod_defines.lua: removes the now-empty file.
    mod.delete_define("NGame", "GAME_SPEED_SECONDS")
    mod.delete_define("NGraphics", "CAMERA_ZOOM_SPEED")
    mod.save(require_changes=True)
    assert not (mod_root / "common/defines/zz_mod_defines.lua").exists()


def test_mod_set_define_validates_target_path_and_detects_external_edits(tmp_path: Path) -> None:
    mod_root = tmp_path / "mod"
    target = _write_text(
        mod_root / "common/defines/01_test.lua",
        "NDefines.NGame.LAG_DAYS_FOR_PAUSE = 25\n",
    )
    old = time.time_ns() - 3_600_000_000_000
    os.utime(target, ns=(old, old))

    mod = Mod(mod_root)
    with pytest.raises(ValueError, match=r"common/defines"):
        mod.set_define("NGame", "FOO", 1, path="events/bad.lua")
    with pytest.raises(ValueError, match=r"common/defines"):
        mod.set_define("NGame", "FOO", 1, path="common/defines/bad.txt")
    with pytest.raises(ValueError, match=r"common/defines"):
        mod.set_define("NGame", "FOO", 1, path="common/defines/bad.LUA")

    mod.set_define("NGame", "LAG_DAYS_FOR_PAUSE", 40)
    target.write_text("NDefines.NGame.LAG_DAYS_FOR_PAUSE = 99\n", encoding="utf-8")
    with pytest.raises(ExternalModificationError, match=r"common/defines/01_test\.lua"):
        mod.save()


def test_computed_override_blocks_unsafe_edits_across_files(tmp_path: Path) -> None:
    root = tmp_path / "mod"
    first = _write_text(root / "common/defines/a.lua", "NDefines.NGame.SPEED = 1\n")
    expression = "NDefines.NGame.SPEED = 1 + 1\nNDefines.NGame.END_DATE = end_date()\n"
    last = _write_text(root / "common/defines/z.lua", expression)
    game = tmp_path / "game"
    _write_text(game / "common/defines/00.lua", "NDefines.NGame.SPEED = 0\n")
    mod = Mod(root, hoi4_install=game)
    with pytest.raises(ValueError, match=r"NGame\.SPEED.*z\.lua"):
        mod.set_define("NGame", "SPEED", 3)
    with pytest.raises(ValueError, match=r"NGame\.SPEED.*z\.lua"):
        mod.delete_define("NGame", "SPEED")
    assert mod.get_define("NGame", "SPEED", None) is None
    assert ("NGame", "SPEED") not in mod.list_defines(include_vanilla=True)
    with pytest.raises(ValueError, match=r"NGame\.END_DATE.*z\.lua"):
        mod.set_bookmark_date_range("2020.1.1", "2030.12.31")
    assert mod.get_define("NGame", "START_DATE", None) is None
    mod.set_define("NGame", "OTHER", 42, path="common/defines/a.lua")
    mod.save(require_changes=True)
    assert "NDefines.NGame.SPEED = 1" in first.read_text(encoding="utf-8")
    assert last.read_text(encoding="utf-8") == expression
    assert Mod(root).get_define("NGame", "OTHER") == 42


def test_mod_set_define_moving_three_file_override_cleans_all_shadowing_copies(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    file_a = _write_text(
        mod_root / "common/defines/01_a.lua",
        "-- keep a\nNDefines.NGame.LAG_DAYS_FOR_PAUSE = 10\n",
    )
    file_b = _write_text(
        mod_root / "common/defines/02_b.lua",
        "-- keep b\nNDefines.NGame.LAG_DAYS_FOR_PAUSE = 20\n",
    )
    file_c = _write_text(
        mod_root / "common/defines/03_c.lua",
        "-- keep c\nNDefines.NGame.LAG_DAYS_FOR_PAUSE = 30\n",
    )

    mod = Mod(mod_root)
    assert mod.get_define("NGame", "LAG_DAYS_FOR_PAUSE") == 30

    mod.set_define("NGame", "LAG_DAYS_FOR_PAUSE", 99, path="common/defines/01_a.lua")
    assert mod.get_define("NGame", "LAG_DAYS_FOR_PAUSE") == 99
    mod.save(require_changes=True)

    assert "NDefines.NGame.LAG_DAYS_FOR_PAUSE = 99" in file_a.read_text(encoding="utf-8")
    assert "LAG_DAYS_FOR_PAUSE" not in file_b.read_text(encoding="utf-8")
    assert "-- keep b\n" in file_b.read_text(encoding="utf-8")
    assert "LAG_DAYS_FOR_PAUSE" not in file_c.read_text(encoding="utf-8")
    assert "-- keep c\n" in file_c.read_text(encoding="utf-8")

    reloaded = Mod(mod_root)
    assert reloaded.get_define("NGame", "LAG_DAYS_FOR_PAUSE") == 99


def test_bookmark_date_range_tension_start_date_and_composition(tmp_path: Path) -> None:
    mod_root = tmp_path / "mod"
    dates_file = mod_root / "common/defines/zz_bookmark_dates.lua"

    # Unit test on patch_bookmark_dates_defines directly.
    patched = patch_bookmark_dates_defines(
        '-- scenario dates\nNDefines.NGame.START_DATE = "1936.1.1.12" -- old\n',
        start_date="2020.1.1.12",
        end_date="2030.12.31.1",
        tension_start_date="2020.1.1.12",
    )
    assert "-- scenario dates\n" in patched
    assert 'NDefines.NGame.START_DATE = "2020.1.1.12" -- old\n' in patched
    assert 'NDefines.NGame.END_DATE = "2030.12.31.1"\n' in patched
    assert 'NDefines.NDiplomacy.TENSION_TIME_SCALE_START_DATE = "2020.1.1.12"\n' in patched

    # Default call without tension date remains backward-compatible.
    mod = Mod(mod_root)
    mod.set_bookmark_date_range("2020.1.1.12", "2030.12.31.1")
    assert mod.get_define("NGame", "START_DATE") == "2020.1.1.12"
    assert mod.get_define("NGame", "END_DATE") == "2030.12.31.1"
    assert mod.get_define("NDiplomacy", "TENSION_TIME_SCALE_START_DATE", default=None) is None
    mod.discard()

    # Conflicting arguments rejected.
    with pytest.raises(ValueError, match="not both"):
        mod.set_bookmark_date_range(
            "2020.1.1.12",
            "2030.12.31.1",
            tension_start_date="2020.6.1.12",
            sync_tension_start_date=True,
        )

    # sync_tension_start_date=True composes cleanly with set_define on the same file.
    mod.set_bookmark_date_range(
        "2020.1.1.12",
        "2030.12.31.1",
        sync_tension_start_date=True,
    )
    mod.set_define(
        "NGame",
        "LAG_DAYS_FOR_PAUSE",
        60,
        path="common/defines/zz_bookmark_dates.lua",
    )
    assert mod.get_define("NDiplomacy", "TENSION_TIME_SCALE_START_DATE") == "2020.1.1.12"
    assert "tension start 2020.1.1.12" in mod.preview_summary()
    mod.save(require_changes=True)

    saved = dates_file.read_text(encoding="utf-8")
    assert 'NDefines.NGame.START_DATE = "2020.1.1.12"' in saved
    assert 'NDefines.NGame.END_DATE = "2030.12.31.1"' in saved
    assert 'NDefines.NDiplomacy.TENSION_TIME_SCALE_START_DATE = "2020.1.1.12"' in saved
    assert "NDefines.NGame.LAG_DAYS_FOR_PAUSE = 60" in saved

    # Explicit custom tension_start_date updates existing entry in place.
    reloaded = Mod(mod_root)
    reloaded.set_bookmark_date_range(
        "2020.1.1.12",
        "2030.12.31.1",
        tension_start_date="2021.3.15.12",
    )
    reloaded.save(require_changes=True)
    updated = dates_file.read_text(encoding="utf-8")
    assert 'NDefines.NDiplomacy.TENSION_TIME_SCALE_START_DATE = "2021.3.15.12"' in updated
    assert "NDefines.NGame.LAG_DAYS_FOR_PAUSE = 60" in updated
    assert updated.count("TENSION_TIME_SCALE_START_DATE") == 1


# ── HOI4 Smoke Runner ────────────────────────────────────────────


def test_launcher_settings_inspection_and_command_building(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = _make_fake_install(tmp_path / "hoi4")
    fake_home = tmp_path / "home"
    fake_xdg = fake_home / ".local" / "share"

    launcher = inspect_launcher_settings(install, home=fake_home, xdg_data_home=fake_xdg)
    assert launcher.executable == (install / "run_hoi4").resolve()
    assert launcher.exe_args == ("-gdpr-compliant",)
    assert launcher.raw_version == "1.20.2.1"
    assert launcher.game_data_path == (
        fake_xdg / "Paradox Interactive" / "Hearts of Iron IV"
    ).resolve()
    assert detect_paradox_user_dir(install, home=fake_home, xdg_data_home=fake_xdg) == (
        launcher.game_data_path
    )

    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    isolated = tmp_path / "isolated_userdir"
    config = SmokeRunConfig(
        mod_root=mod_root,
        hoi4_install=install,
        debug=True,
        hands_off=True,
        start_tag="isr",
        start_speed=5,
        autosave="MONTHLY",
        extra_args=("-no_sound",),
    )
    command = build_hoi4_command(config, user_dir=isolated, launcher=launcher)
    assert command == (
        str(launcher.executable),
        "-gdpr-compliant",
        "-debug",
        "-hands_off",
        "-nosound",
        "-start_tag=ISR",
        "-start_speed=5",
        "-autosave=MONTHLY",
        f"-userdir={isolated.resolve()}",
        "-no_sound",
    )
    unmuted_cmd = build_hoi4_command(
        SmokeRunConfig(mod_root=mod_root, hoi4_install=install, mute_audio=False),
        user_dir=isolated,
        launcher=launcher,
    )
    assert "-nosound" not in unmuted_cmd

    # Xvfb wrapping when xvfb-run exists vs missing.
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/xvfb-run" if name == "xvfb-run" else None)
    xvfb_cmd = build_hoi4_command(
        SmokeRunConfig(mod_root=mod_root, hoi4_install=install, xvfb=True),
        user_dir=isolated,
        launcher=launcher,
    )
    assert xvfb_cmd[:2] == ("/usr/bin/xvfb-run", "-a")

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(FileNotFoundError, match="xvfb-run"):
        build_hoi4_command(
            SmokeRunConfig(mod_root=mod_root, hoi4_install=install, xvfb=True),
            user_dir=isolated,
            launcher=launcher,
        )

    # Validation guards on bad flags and -userdir smuggling.
    with pytest.raises(ValueError, match="start_tag"):
        build_hoi4_command(
            SmokeRunConfig(mod_root=mod_root, hoi4_install=install, start_tag="TOO_LONG"),
            user_dir=isolated,
            launcher=launcher,
        )
    with pytest.raises(ValueError, match="start_speed"):
        build_hoi4_command(
            SmokeRunConfig(mod_root=mod_root, hoi4_install=install, start_speed=9),
            user_dir=isolated,
            launcher=launcher,
        )
    with pytest.raises(ValueError, match="-userdir"):
        build_hoi4_command(
            SmokeRunConfig(
                mod_root=mod_root,
                hoi4_install=install,
                extra_args=("-userdir=/tmp/sneaky",),
            ),
            user_dir=isolated,
            launcher=launcher,
        )


def test_prepare_isolated_user_dir_stages_mod_and_refuses_live_paradox_dir(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    live_dir = fake_home / ".local" / "share" / "Paradox Interactive" / "Hearts of Iron IV"
    live_save = _write_text(live_dir / "save games" / "precious.hoi4", "DO NOT TOUCH")
    install = _make_fake_install(tmp_path / "hoi4")
    mod_root = tmp_path / "my_mod"
    descriptor_src = (
        'name="Seventh Seal"\n'
        'version="1.0"\n'
        'replace_path="common/bookmarks"\n'
        'user_dir="should_be_stripped"\n'
        'path="/some/old/path"\n'
        'supported_version="1.20.*"\n'
    )
    _write_text(mod_root / "descriptor.mod", descriptor_src)

    # Must refuse live Paradox directory, any child of it, any ancestor of it, and mod/install dirs.
    for bad_target in (live_dir, live_dir / "sub", fake_home, mod_root, install):
        with pytest.raises(ValueError, match=r"Refusing|must not overlap"):
            prepare_isolated_user_dir(
                mod_root,
                bad_target,
                hoi4_install=install,
                home=fake_home,
                xdg_data_home=fake_home / ".local" / "share",
            )

    # Staging into an isolated directory succeeds without modifying mod_root or live saves.
    isolated = tmp_path / "isolated_run"
    staged_mod = prepare_isolated_user_dir(
        mod_root,
        isolated,
        hoi4_install=install,
        disabled_dlcs=["dlc/dlc001_german_historical_portraits/dlc001.dlc"],
        home=fake_home,
        xdg_data_home=fake_home / ".local" / "share",
    )
    assert staged_mod.is_file()
    staged_text = staged_mod.read_text(encoding="utf-8")
    assert 'name="Seventh Seal"' in staged_text
    assert 'replace_path="common/bookmarks"' in staged_text
    assert f'path="{mod_root.resolve().as_posix()}"' in staged_text
    assert "user_dir=" not in staged_text
    assert "/some/old/path" not in staged_text

    dlc_load = json.loads((isolated / "dlc_load.json").read_text(encoding="utf-8"))
    assert dlc_load == {
        "enabled_mods": [f"mod/{staged_mod.name}"],
        "disabled_dlcs": ["dlc/dlc001_german_historical_portraits/dlc001.dlc"],
    }
    assert (mod_root / "descriptor.mod").read_text(encoding="utf-8") == descriptor_src
    assert live_save.read_text(encoding="utf-8") == "DO NOT TOUCH"


def test_prepare_isolated_user_dir_handles_spaced_name_and_mod_name_override(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    install = _make_fake_install(tmp_path / "hoi4")
    mod_root = tmp_path / "spaced_mod"
    _write_text(
        mod_root / "descriptor.mod",
        'name = "Spaced Name"\nsupported_version = "1.20.*"\n',
    )

    # Spaced `name = "..."` must not produce a duplicate `name=` line.
    iso_default = tmp_path / "iso_default"
    staged_default = prepare_isolated_user_dir(
        mod_root,
        iso_default,
        hoi4_install=install,
        home=fake_home,
        xdg_data_home=fake_home / ".local" / "share",
    )
    default_lines = staged_default.read_text(encoding="utf-8").splitlines()
    name_lines = [line for line in default_lines if line.strip().lower().startswith("name")]
    assert name_lines == ['name = "Spaced Name"']

    # Explicit `mod_name` replaces the existing descriptor `name` cleanly.
    iso_override = tmp_path / "iso_override"
    staged_override = prepare_isolated_user_dir(
        mod_root,
        iso_override,
        hoi4_install=install,
        mod_name="Override Name",
        home=fake_home,
        xdg_data_home=fake_home / ".local" / "share",
    )
    override_lines = staged_override.read_text(encoding="utf-8").splitlines()
    override_names = [line for line in override_lines if line.strip().lower().startswith("name")]
    assert override_names == ['name="Override Name"']


def test_run_hoi4_smoke_with_mock_runner_covers_pass_errors_crash_and_hang(
    tmp_path: Path,
) -> None:
    install = _make_fake_install(tmp_path / "hoi4")
    mod_root = tmp_path / "mod"
    _write_text(mod_root / "descriptor.mod", 'name="Smoke Mod"\n')
    _write_text(mod_root / "common/ideas/smoke_ideas.txt", "ideas = { country = { } }\n")

    # 1. Dry run never launches any process and cleans up auto temp userdir.
    launched = False

    def fail_if_called(
        _cmd: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        nonlocal launched
        launched = True
        return ProcessExecutionResult(returncode=0, duration_seconds=0.0)

    dry = run_hoi4_smoke(
        mod_root,
        install,
        start_tag="ISR",
        start_speed=5,
        autosave="MONTHLY",
        dry_run=True,
        process_runner=fail_if_called,
    )
    assert not launched
    assert dry.dry_run is True
    assert dry.status == "dry_run"
    assert dry.success is True
    assert dry.user_dir_cleaned is True
    assert not dry.user_dir.exists()
    assert "-start_tag=ISR" in dry.command
    assert f"-userdir={dry.user_dir}" in dry.command

    # 2. Clean hands-off timeout stop with save artifact and unrelated vanilla error -> PASS.
    def clean_hands_off(
        command: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        udir = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("-userdir=")))
        _write_text(
            udir / "logs" / "error.log",
            '[12:00:00][1936.01.01.12][trigger.cpp:1]: Error in file: "common/ideas/VANILLA_only.txt" near line: 3\n',
        )
        _write_text(udir / "save games" / "autosave.hoi4", "HOI4txt")
        return ProcessExecutionResult(
            returncode=-15,
            duration_seconds=4.5,
            timed_out=True,
            terminated_gracefully=True,
            killed=False,
        )

    keep_dir = tmp_path / "run_pass"
    passed = run_hoi4_smoke(
        mod_root,
        install,
        user_dir=keep_dir,
        hands_off=True,
        process_runner=clean_hands_off,
    )
    assert passed.status == "passed"
    assert passed.success is True
    assert passed.timed_out is True
    assert passed.terminated_gracefully is True
    assert passed.hanged is False
    assert passed.crashed is False
    assert passed.attributed_errors == ()
    assert len(passed.save_artifacts) == 1
    assert passed.save_artifacts[0].name == "autosave.hoi4"
    payload = passed.to_dict()
    assert payload["status"] == "passed"
    assert payload["success"] is True
    assert payload["attributed_error_count"] == 0
    assert json.loads(json.dumps(payload))["status"] == "passed"
    assert "HOI4 smoke run: PASS (passed)" in format_smoke_run_report(passed)

    # 3. Mod-owned error.log entry -> mod_errors.
    def mod_error_runner(
        command: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        udir = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("-userdir=")))
        _write_text(
            udir / "logs" / "error.log",
            '[12:00:00][no_game_date][persistent.cpp:67]: Error: "Unexpected token: desc, '
            'near line: 5" in file: "common/ideas/smoke_ideas.txt" near line: 5\n',
        )
        return ProcessExecutionResult(returncode=0, duration_seconds=2.0)

    errored = run_hoi4_smoke(mod_root, install, process_runner=mod_error_runner)
    assert errored.status == "mod_errors"
    assert errored.success is False
    assert len(errored.attributed_errors) == 1
    assert errored.attributed_errors[0].relative_path == "common/ideas/smoke_ideas.txt"
    assert errored.user_dir_cleaned is True

    # 4. Crash artifact detection + fatal signal exit.
    def crash_runner(
        command: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        udir = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("-userdir=")))
        _write_text(udir / "crashes" / "hoi4_2026" / "minidump.dmp", "crash")
        return ProcessExecutionResult(returncode=-11, duration_seconds=1.1, stderr="Segmentation fault")

    crashed = run_hoi4_smoke(mod_root, install, process_runner=crash_runner)
    assert crashed.status == "crashed"
    assert crashed.crashed is True
    assert crashed.success is False
    assert len(crashed.crash_artifacts) == 1

    # 5. Hang detection when process ignores SIGTERM and gets SIGKILLed.
    def hung_runner(
        _command: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        return ProcessExecutionResult(
            returncode=-9,
            duration_seconds=10.0,
            timed_out=True,
            terminated_gracefully=False,
            killed=True,
        )

    hung = run_hoi4_smoke(mod_root, install, process_runner=hung_runner)
    assert hung.status == "hung"
    assert hung.hanged is True
    assert hung.killed is True
    assert hung.success is False

    # 6. Timeout when hands_off=False is treated as a hang even if SIGTERM succeeded.
    hung_non_handsoff = run_hoi4_smoke(
        mod_root,
        install,
        hands_off=False,
        process_runner=clean_hands_off,
    )
    assert hung_non_handsoff.status == "hung"
    assert hung_non_handsoff.hanged is True
    assert hung_non_handsoff.success is False


def test_smoke_detects_unowned_engine_failures_and_excludes_previous_log(tmp_path: Path) -> None:
    install = _make_fake_install(tmp_path / "hoi4")
    game_map = _write_text(install / "map/definition.csv", "")
    mod = tmp_path / "mod"
    _write_text(mod / "descriptor.mod", 'name="test"\n')
    profile = tmp_path / "profile"
    log = _write_text(
        profile / "logs/error.log",
        "[11:59:59][2022.1.1.1]: Tried to trigger nonexistent event: old.1\n",
    )

    def append(*args: object) -> ProcessExecutionResult:
        with log.open("a", encoding="utf-8") as out:
            out.write(
                f'[12:00:00][no_game_date]: unrelated startup entry in file: "{game_map}"\n'
                "[12:00:01][2020.02.12.19]: common/unit_leader/traits.txt:87: has_idea: X is not A valid Idea\n"
                "[12:00:02][2021.05.30.01]: *Tried to trigger non-existant event: occupied_countries.1\n"
                f'[12:00:03][no_game_date][map.cpp:7]: MAP_ERROR: bad adjacency in file: "{game_map}"\n'
            )
        return ProcessExecutionResult(returncode=0, duration_seconds=2.0)

    report = run_hoi4_smoke(mod, install, user_dir=profile, process_runner=append)
    assert report.status == "engine_errors"
    assert not report.success and not report.attributed_errors
    assert report.game_log is not None
    assert [e.error_class for e in report.game_log.unattributed_failures] == [
        "invalid_idea", "missing_event", "map_error"
    ]
    assert report.game_log.ignored_entry_count == 1
    assert report.game_log.to_dict()["unattributed_failure_count"] == 3
    assert report.game_log.unattributed_failures[-1].relative_path == game_map.as_posix()
    assert "occupied_countries.1" in format_smoke_run_report(report)


@pytest.mark.skipif(os.name != "posix", reason="process group cleanup")
@pytest.mark.parametrize("during_grace", [False, True])
def test_interrupt_reaps_game_before_profile_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during_grace: bool,
) -> None:
    install = _make_fake_install(
        tmp_path / "hoi4", exe_script=f"#!{sys.executable}\nimport time\ntime.sleep(30)\n"
    )
    mod = tmp_path / "mod"
    _write_text(mod / "descriptor.mod", 'name="test"\n')
    processes = []

    def interrupt(proc, *args, **kwargs):
        processes.append(proc)
        if during_grace and len(processes) == 1:
            raise subprocess.TimeoutExpired(proc.args, 0)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run_hoi4_smoke(mod, install, terminate_grace_seconds=0.25)
    child = processes[-1]
    assert child.returncode is not None
    with pytest.raises(ProcessLookupError):
        os.killpg(child.pid, 0)
    assert not Path(next(a.split("=", 1)[1] for a in child.args if a.startswith("-userdir="))).exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups and FIFOs")
@pytest.mark.parametrize("exit_early", [False, True], ids=["on-sigterm", "before-timeout"])
def test_timeout_kills_child_after_launcher_exits_and_pipes_close(
    tmp_path: Path, exit_early: bool,
) -> None:
    mod = tmp_path / "mod"
    _write_text(mod / "descriptor.mod", 'name="Wrapper test"\n')
    install = _make_fake_install(tmp_path / "hoi4", exe_script=f"""#!{sys.executable}
import os, signal, time
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open("child.fifo", "w") as stream:
        print(os.getpid(), file=stream, flush=True)
        os.close(1)
        os.close(2)
        time.sleep(20)
    os._exit(0)
if not {exit_early}:
    time.sleep(20)
""")
    # EOF on a separate pipe proves the child exited even if its new parent
    # hasn't reaped it yet. The runner only sees the launcher's stdout/stderr.
    pipe = install / "child.fifo"
    os.mkfifo(pipe)
    with os.fdopen(os.open(pipe, os.O_RDONLY | os.O_NONBLOCK), "rb", buffering=0) as reader:
        report = run_hoi4_smoke(mod, install, timeout_seconds=1, terminate_grace_seconds=0.25)
        pid = int(reader.readline())
        if not select.select([reader], [], [], 1)[0]:
            os.kill(pid, signal.SIGKILL)
            pytest.fail("The child survived the smoke runner timeout")
        assert reader.read(1) == b""
    assert report.timed_out and report.killed and not report.terminated_gracefully
    assert report.status == "hung" and not report.success


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_collect_saves_after_redirected_child_exits(tmp_path: Path) -> None:
    mod = tmp_path / "mod"
    _write_text(mod / "descriptor.mod", 'name="Wrapper test"\n')
    install = _make_fake_install(tmp_path / "hoi4", exe_script=f"""#!{sys.executable}
import os, pathlib, sys, time
if os.fork() == 0:
    profile = pathlib.Path(next(a.split("=", 1)[1] for a in sys.argv if a.startswith("-userdir=")))
    saves = profile / "save games"
    saves.mkdir(exist_ok=True)
    os.close(1)
    os.close(2)
    time.sleep(0.15)
    (saves / "late.hoi4").write_bytes(b"saved")
    os._exit(0)
""")
    report = run_hoi4_smoke(mod, install, timeout_seconds=2)
    assert report.success and not report.timed_out
    assert len(report.save_artifacts) == 1


def test_real_subprocess_timeout_graceful_sigterm_and_sigkill(tmp_path: Path) -> None:
    mod_root = tmp_path / "mod"
    _write_text(mod_root / "descriptor.mod", 'name="Subproc Mod"\n')
    _write_text(mod_root / "events/test.txt", "country_event = { }\n")

    # Fake HOI4 script that writes error.log + autosave and handles SIGTERM cleanly.
    graceful_script = (
        f"#!{sys.executable}\n"
        "import pathlib, signal, sys, time\n"
        "udir = pathlib.Path(next(a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('-userdir=')))\n"
        "(udir / 'logs').mkdir(parents=True, exist_ok=True)\n"
        "(udir / 'logs' / 'error.log').write_text('', encoding='utf-8')\n"
        "(udir / 'save games').mkdir(parents=True, exist_ok=True)\n"
        "(udir / 'save games' / 'autosave.hoi4').write_text('save', encoding='utf-8')\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
        "time.sleep(30)\n"
    )
    install_graceful = _make_fake_install(tmp_path / "install_graceful", exe_script=graceful_script)
    report = run_hoi4_smoke(
        mod_root,
        install_graceful,
        timeout_seconds=0.4,
        terminate_grace_seconds=3.0,
        hands_off=True,
    )
    assert report.status == "passed"
    assert report.timed_out is True
    assert report.terminated_gracefully is True
    assert report.killed is False
    assert report.hanged is False
    assert len(report.save_artifacts) == 1

    # Fake HOI4 script that ignores SIGTERM and must be SIGKILLed.
    stubborn_script = (
        f"#!{sys.executable}\n"
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "time.sleep(30)\n"
    )
    install_stubborn = _make_fake_install(tmp_path / "install_stubborn", exe_script=stubborn_script)
    killed_report = run_hoi4_smoke(
        mod_root,
        install_stubborn,
        timeout_seconds=0.3,
        terminate_grace_seconds=0.3,
        hands_off=True,
    )
    assert killed_report.status == "hung"
    assert killed_report.timed_out is True
    assert killed_report.killed is True
    assert killed_report.hanged is True
    assert killed_report.success is False


def test_run_hoi4_smoke_cli_dry_run_and_error_attribution(tmp_path: Path) -> None:
    mod_root = tmp_path / "mod"
    _write_text(mod_root / "descriptor.mod", 'name="CLI Smoke Mod"\n')
    _write_text(mod_root / "events/broken.txt", "country_event = { }\n")

    fake_script = (
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "udir = pathlib.Path(next(a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('-userdir=')))\n"
        "(udir / 'logs').mkdir(parents=True, exist_ok=True)\n"
        "(udir / 'logs' / 'error.log').write_text(\n"
        "    '[12:00:00][no_game_date][effect.cpp:1]: Error in file: \"events/broken.txt\" near line: 1\\n',\n"
        "    encoding='utf-8',\n"
        ")\n"
    )
    install = _make_fake_install(tmp_path / "hoi4", exe_script=fake_script)
    cli = Path(__file__).parents[1] / "scripts" / "run_hoi4_smoke.py"
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}

    dry_proc = subprocess.run(
        [
            sys.executable,
            str(cli),
            str(mod_root),
            "--hoi4-install",
            str(install),
            "--start-tag",
            "ISR",
            "--start-speed",
            "5",
            "--autosave",
            "MONTHLY",
            "--dry-run",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert dry_proc.returncode == 0, dry_proc.stderr
    dry_data = json.loads(dry_proc.stdout)
    assert dry_data["status"] == "dry_run"
    assert dry_data["success"] is True
    assert "-start_tag=ISR" in dry_data["command"]
    assert "-start_speed=5" in dry_data["command"]
    assert "-autosave=MONTHLY" in dry_data["command"]

    err_proc = subprocess.run(
        [
            sys.executable,
            str(cli),
            str(mod_root),
            "--hoi4-install",
            str(install),
            "--timeout",
            "5",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert err_proc.returncode == 1, err_proc.stderr
    err_data = json.loads(err_proc.stdout)
    assert err_data["status"] == "mod_errors"
    assert err_data["attributed_error_count"] == 1
    assert err_data["game_log"]["entries"][0]["relative_path"] == "events/broken.txt"


def test_smoke_runner_mutes_audio_by_default_and_supports_unmute(tmp_path: Path) -> None:
    install = _make_fake_install(tmp_path / "hoi4")
    mod_root = tmp_path / "mod"
    _write_text(mod_root / "descriptor.mod", 'name="Silent Mod"\n')

    captured_envs: list[dict[str, str]] = []
    captured_settings: list[str | None] = []

    def inspect_runner(
        command: Sequence[str],
        _cwd: Path,
        env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        captured_envs.append(dict(env))
        udir = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("-userdir=")))
        settings_path = udir / "settings.txt"
        captured_settings.append(
            settings_path.read_text(encoding="utf-8") if settings_path.is_file() else None
        )
        return ProcessExecutionResult(returncode=0, duration_seconds=0.1)

    muted = run_hoi4_smoke(mod_root, install, process_runner=inspect_runner)
    assert "-nosound" in muted.command
    assert captured_envs[0]["SDL_AUDIODRIVER"] == "dummy"
    assert captured_envs[0]["PULSE_SERVER"] == "/nonexistent"
    assert captured_envs[0]["PIPEWIRE_REMOTE"] == "/nonexistent"
    assert captured_envs[0]["PIPEWIRE_RUNTIME_DIR"] == "/nonexistent"
    assert captured_settings[0] is not None
    assert "master_volume=0.000000" in captured_settings[0]
    assert "music_volume=0.000000" in captured_settings[0]
    assert "sound_fx_volume=0.000000" in captured_settings[0]

    unmuted = run_hoi4_smoke(
        mod_root, install, mute_audio=False, process_runner=inspect_runner
    )
    assert "-nosound" not in unmuted.command
    assert captured_settings[1] is None


def test_set_define_explicit_root_change_updates_existing_dotted_and_table_defines(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    defines_path = mod_root / "common" / "defines" / "01_custom.lua"
    _write_text(
        defines_path,
        "-- header comment\n"
        "NDefines.NInterface.TEST = 1 -- inline note\n"
        "NDefines.NGame.KEEP = 42\n",
    )

    # Changing value AND root updates the root token in place, preserving comments.
    mod = Mod(mod_root)
    with pytest.raises(ValueError, match="CustomRoot"):
        mod.set_define("NInterface", "TEST", 2, root="CustomRoot")
    with pytest.raises(ValueError, match="CustomRoot"):
        key = ("NInterface", "TEST")
        patch_defines_text("", {key: 2}, roots={key: "CustomRoot"})
    assert mod.get_define("NInterface", "TEST") == 1
    mod.set_define("NInterface", "TEST", 2, root="NDefines_Graphics")
    mod.save(require_changes=True)

    text = defines_path.read_text(encoding="utf-8")
    assert text == (
        "-- header comment\n"
        "NDefines_Graphics.NInterface.TEST = 2 -- inline note\n"
        "NDefines.NGame.KEEP = 42\n"
    )
    reloaded = Mod(mod_root)
    assert reloaded.get_define("NInterface", "TEST") == 2
    assert reloaded._defines[("NInterface", "TEST")].root == "NDefines_Graphics"

    # Changing ONLY root with the same value still rewrites the file on disk.
    reloaded.set_define("NInterface", "TEST", 2, root="NDefines")
    reloaded.save(require_changes=True)
    assert "NDefines.NInterface.TEST = 2 -- inline note\n" in defines_path.read_text(
        encoding="utf-8"
    )
    assert Mod(mod_root)._defines[("NInterface", "TEST")].root == "NDefines"

    # Changing root for an entry inside a nested table removes it from the old
    # table (preserving siblings) and appends a dotted override under the new root.
    table_source = (
        "NDefines = {\n"
        "\tNInterface = {\n"
        "\t\tTEST = 1,\n"
        "\t\tSIBLING = 9,\n"
        "\t},\n"
        "}\n"
    )
    patched = patch_defines_text(
        table_source,
        {("NInterface", "TEST"): 2},
        roots={("NInterface", "TEST"): "NDefines_Graphics"},
    )
    parsed = {(d.root, d.namespace, d.key): d.value for d in parse_defines_text(patched)}
    assert parsed == {
        ("NDefines", "NInterface", "SIBLING"): 9,
        ("NDefines_Graphics", "NInterface", "TEST"): 2,
    }


def test_reused_user_dir_excludes_previous_run_artifacts_and_reports_new_ones(
    tmp_path: Path,
) -> None:
    install = _make_fake_install(tmp_path / "hoi4")
    mod_root = tmp_path / "mod"
    _write_text(mod_root / "descriptor.mod", 'name="Reuse Mod"\n')
    _write_text(mod_root / "events/broken.txt", "country_event = { }\n")
    shared_user_dir = tmp_path / "shared_userdir"

    # Run 1 crashes and leaves crash dumps, a save, and a mod-attributed error.log.
    def crash_run(
        command: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        udir = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("-userdir=")))
        _write_text(udir / "crashes" / "old_crash" / "meta.yml", "crash: 1\n")
        _write_text(udir / "dumps" / "old.dmp", "dump")
        _write_text(udir / "save games" / "old.hoi4", "OLD")
        _write_text(
            udir / "logs" / "error.log",
            '[12:00:00][no_game_date]: Error in file: "events/broken.txt" near line: 1\n',
        )
        return ProcessExecutionResult(returncode=-11, duration_seconds=0.5)

    first = run_hoi4_smoke(
        mod_root,
        install,
        user_dir=shared_user_dir,
        process_runner=crash_run,
    )
    assert first.status == "crashed"
    assert first.crashed is True
    assert len(first.crash_artifacts) == 2
    assert len(first.save_artifacts) == 1
    assert first.error_log_path == shared_user_dir / "logs" / "error.log"
    assert len(first.attributed_errors) == 1

    # Run 2 reuses the exact same user_dir cleanly without touching old files ->
    # none of Run 1's crash dumps, saves, or error.log may leak into Run 2!
    def clean_noop_run(
        _command: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        return ProcessExecutionResult(returncode=0, duration_seconds=0.2)

    second = run_hoi4_smoke(
        mod_root,
        install,
        user_dir=shared_user_dir,
        process_runner=clean_noop_run,
    )
    assert second.status == "passed"
    assert second.crashed is False
    assert second.crash_artifacts == ()
    assert second.save_artifacts == ()
    assert second.error_log_path is None
    assert second.game_log is None
    assert second.attributed_errors == ()
    # Retained prior artifacts on disk are not deleted.
    assert (shared_user_dir / "crashes" / "old_crash" / "meta.yml").is_file()
    assert (shared_user_dir / "save games" / "old.hoi4").is_file()

    # Run 3 writes a fresh save and an updated clean error.log -> ONLY Run 3's
    # artifacts are reported (Run 1's crash dumps and old save stay excluded).
    def fresh_artifacts_run(
        command: Sequence[str],
        _cwd: Path,
        _env: Mapping[str, str],
        _timeout: float,
        _grace: float,
    ) -> ProcessExecutionResult:
        udir = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("-userdir=")))
        _write_text(udir / "save games" / "fresh.hoi4", "NEW")
        _write_text(udir / "logs" / "error.log", "")
        return ProcessExecutionResult(returncode=0, duration_seconds=0.3)

    third = run_hoi4_smoke(
        mod_root,
        install,
        user_dir=shared_user_dir,
        process_runner=fresh_artifacts_run,
    )
    assert third.status == "passed"
    assert third.crashed is False
    assert third.crash_artifacts == ()
    assert [p.name for p in third.save_artifacts] == ["fresh.hoi4"]
    assert third.error_log_path == shared_user_dir / "logs" / "error.log"
    assert third.attributed_errors == ()


def test_prepare_isolated_user_dir_rejects_escaping_symlinks_before_writing(
    tmp_path: Path,
) -> None:
    mod_root = tmp_path / "mod"
    _write_text(mod_root / "descriptor.mod", 'name="Symlink Test"\n')
    live_profile = tmp_path / "live_paradox"
    live_profile.mkdir()
    live_settings = live_profile / "settings.txt"
    live_settings.write_text("master_volume=1.000000\n", encoding="utf-8")
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    # 1. Symlinked settings.txt pointing into live_profile must fail BEFORE any writes.
    u1 = tmp_path / "u1"
    u1.mkdir()
    try:
        (u1 / "settings.txt").symlink_to(live_settings)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    with pytest.raises(ValueError, match=r"live Paradox|symlink|outside"):
        prepare_isolated_user_dir(
            mod_root,
            u1,
            forbidden_user_dirs=[live_profile],
        )
    assert live_settings.read_text(encoding="utf-8") == "master_volume=1.000000\n"
    assert not (u1 / "dlc_load.json").exists()
    assert not (u1 / "mod").exists()

    # 2. Symlinked dlc_load.json pointing outside user_dir.
    u2 = tmp_path / "u2"
    u2.mkdir()
    (u2 / "dlc_load.json").symlink_to(outside_dir / "dlc_load.json")
    with pytest.raises(ValueError, match=r"outside|symlink"):
        prepare_isolated_user_dir(mod_root, u2, forbidden_user_dirs=[live_profile])
    assert not (outside_dir / "dlc_load.json").exists()
    assert not (u2 / "mod").exists()

    # 3. Symlinked mod/ subdirectory pointing into mod_root.
    u3 = tmp_path / "u3"
    u3.mkdir()
    (u3 / "mod").symlink_to(mod_root)
    with pytest.raises(ValueError, match=r"protected|outside|symlink"):
        prepare_isolated_user_dir(mod_root, u3, forbidden_user_dirs=[live_profile])
    assert not (mod_root / "Symlink_Test.mod").exists()
    assert not (u3 / "dlc_load.json").exists()

    # 4. Symlinked mod/<slug>.mod file pointing into live_profile.
    u4 = tmp_path / "u4"
    (u4 / "mod").mkdir(parents=True)
    (u4 / "mod" / "mod.mod").symlink_to(live_profile / "hijack.mod")
    with pytest.raises(ValueError, match=r"live Paradox|outside|symlink"):
        prepare_isolated_user_dir(mod_root, u4, forbidden_user_dirs=[live_profile])
    assert not (live_profile / "hijack.mod").exists()
    assert not (u4 / "dlc_load.json").exists()

    # 4b. Same check with an explicit mod_name slug.
    u4b = tmp_path / "u4b"
    (u4b / "mod").mkdir(parents=True)
    (u4b / "mod" / "Symlink_Test.mod").symlink_to(live_profile / "hijack2.mod")
    with pytest.raises(ValueError, match=r"live Paradox|outside|symlink"):
        prepare_isolated_user_dir(
            mod_root, u4b, mod_name="Symlink Test", forbidden_user_dirs=[live_profile]
        )
    assert not (live_profile / "hijack2.mod").exists()
    assert not (u4b / "dlc_load.json").exists()

    # 5. Symlinked logs/ subdirectory pointing outside user_dir.
    u5 = tmp_path / "u5"
    u5.mkdir()
    (u5 / "logs").symlink_to(outside_dir)
    with pytest.raises(ValueError, match=r"outside|symlink"):
        prepare_isolated_user_dir(mod_root, u5, forbidden_user_dirs=[live_profile])
    assert not (u5 / "dlc_load.json").exists()
