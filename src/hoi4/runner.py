"""Automated HOI4 smoke-test runner with isolated ``-userdir`` and log attribution.

Builds a clean Hearts of Iron IV launch command from ``launcher-settings.json``,
stages an isolated ``-userdir`` so live Paradox saves and settings are never
modified, manages subprocess timeouts with graceful ``SIGTERM`` -> ``SIGKILL``
shutdown, detects crashes/hangs and save artifacts, and attributes ``error.log``
entries to the target mod via :func:`hoi4.game_log.parse_hoi4_error_log`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias

from .game_log import (
    GameLogEntry,
    GameLogReport,
    format_game_log_report,
    parse_hoi4_error_log,
)
from .paths import safe_file_stem
from .script import pdx_string

_LAUNCHER_VAR_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))?")
_TAG_RE = re.compile(r"^[A-Z0-9]{3}$")
_DESCRIPTOR_STRIP_RE = re.compile(r"^\s*(?:path|archive|user_dir)\s*=", re.IGNORECASE)
_DESCRIPTOR_NAME_RE = re.compile(r"^\s*name\s*=", re.IGNORECASE)
_CRASH_STDERR_TOKENS: tuple[str, ...] = (
    "segmentation fault",
    "sigsegv",
    "sigabrt",
    "assertion failed",
    "terminate called",
    "fatal signal",
    "stack trace",
)
_CRASH_ARTIFACT_DIRS: tuple[str, ...] = ("crashes", "dumps", "exceptions")
_MUTED_AUDIO_ENV: tuple[tuple[str, str], ...] = (
    ("SDL_AUDIODRIVER", "dummy"),
    ("PULSE_SERVER", "/nonexistent"),
    ("PIPEWIRE_REMOTE", "/nonexistent"),
    ("PIPEWIRE_RUNTIME_DIR", "/nonexistent"),
)
_MUTED_AUDIO_SETTINGS: tuple[tuple[str, str], ...] = (
    ("master_volume", "0.000000"),
    ("music_volume", "0.000000"),
    ("sound_fx_volume", "0.000000"),
    ("ambient_volume", "0.000000"),
    ("voice_volume", "0.000000"),
    ("dev_master_volume", "0.000000"),
)
_MUTED_AUDIO_SETTING_KEYS: frozenset[str] = frozenset(key for key, _ in _MUTED_AUDIO_SETTINGS)
_SETTING_ASSIGN_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*=")


@dataclass(frozen=True)
class LauncherSettings:
    """Parsed HOI4 ``launcher-settings.json`` metadata and resolved executable."""

    install_dir: Path
    executable: Path
    exe_args: tuple[str, ...] = ()
    game_id: str | None = None
    display_name: str | None = None
    version: str | None = None
    raw_version: str | None = None
    game_data_path: Path | None = None
    debug_exe_args: tuple[str, ...] = ()
    settings_path: Path | None = None


@dataclass(frozen=True)
class ProcessExecutionResult:
    """Low-level outcome of one HOI4 subprocess invocation."""

    returncode: int | None
    duration_seconds: float
    timed_out: bool = False
    terminated_gracefully: bool = False
    killed: bool = False
    stdout: str = ""
    stderr: str = ""


ProcessRunner: TypeAlias = Callable[
    [Sequence[str], Path, Mapping[str, str], float, float],
    ProcessExecutionResult,
]


@dataclass(frozen=True)
class SmokeRunConfig:
    """Configuration for one isolated HOI4 smoke-test run."""

    mod_root: Path
    hoi4_install: Path
    user_dir: Path | None = None
    debug: bool = True
    hands_off: bool = True
    start_tag: str | None = None
    start_speed: int | None = None
    autosave: str | None = None
    timeout_seconds: float = 120.0
    terminate_grace_seconds: float = 5.0
    include_launcher_args: bool = True
    extra_args: tuple[str, ...] = ()
    disabled_dlcs: tuple[str, ...] = ()
    xvfb: bool = False
    mute_audio: bool = True
    dry_run: bool = False
    keep_user_dir: bool | None = None
    allow_timeout_stop: bool | None = None
    mod_name: str | None = None
    env_overrides: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class SmokeRunReport:
    """Structured result of an automated HOI4 smoke run."""

    mod_root: Path
    hoi4_install: Path
    user_dir: Path
    command: tuple[str, ...]
    status: str
    exit_code: int | None
    duration_seconds: float
    timed_out: bool
    terminated_gracefully: bool
    killed: bool
    crashed: bool
    hanged: bool
    dry_run: bool
    error_log_path: Path | None
    game_log: GameLogReport | None
    crash_artifacts: tuple[Path, ...]
    save_artifacts: tuple[Path, ...]
    stdout: str = ""
    stderr: str = ""
    user_dir_cleaned: bool = False

    @property
    def success(self) -> bool:
        """Whether the smoke run passed (or completed a clean dry run)."""

        return self.status in {"passed", "dry_run"}

    @property
    def attributed_errors(self) -> tuple[GameLogEntry, ...]:
        """Mod-owned ``error.log`` entries attributed to ``mod_root``."""

        if self.game_log is None:
            return ()
        return self.game_log.entries

    def to_dict(self) -> dict[str, object]:
        """Return the smoke-run report as plain JSON-serializable values."""

        return {
            "mod_root": str(self.mod_root),
            "hoi4_install": str(self.hoi4_install),
            "user_dir": str(self.user_dir),
            "command": list(self.command),
            "status": self.status,
            "success": self.success,
            "exit_code": self.exit_code,
            "duration_seconds": round(self.duration_seconds, 6),
            "timed_out": self.timed_out,
            "terminated_gracefully": self.terminated_gracefully,
            "killed": self.killed,
            "crashed": self.crashed,
            "hanged": self.hanged,
            "dry_run": self.dry_run,
            "error_log_path": str(self.error_log_path) if self.error_log_path is not None else None,
            "attributed_error_count": len(self.attributed_errors),
            "game_log": self.game_log.to_dict() if self.game_log is not None else None,
            "crash_artifacts": [str(path) for path in self.crash_artifacts],
            "save_artifacts": [str(path) for path in self.save_artifacts],
            "stdout": self.stdout,
            "stderr": self.stderr,
            "user_dir_cleaned": self.user_dir_cleaned,
        }


def _expand_launcher_path(
    raw: str,
    install_dir: Path,
    *,
    home: str | Path | None = None,
    xdg_data_home: str | Path | None = None,
) -> Path | None:
    home_path = Path(home).expanduser() if home is not None else Path.home()
    data_home = (
        Path(xdg_data_home).expanduser()
        if xdg_data_home is not None
        else Path(os.environ.get("XDG_DATA_HOME", home_path / ".local" / "share"))
    )
    variables = {
        "LINUX_DATA_HOME": str(data_home),
        "XDG_DATA_HOME": str(data_home),
        "HOME": str(home_path),
    }
    unresolved = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal unresolved
        name = match.group(1) or match.group(2)
        value = variables.get(name) if name is not None else None
        if value is None:
            unresolved = True
            return match.group(0)
        return value

    expanded = _LAUNCHER_VAR_RE.sub(_replace, raw)
    if unresolved or "\x00" in expanded:
        return None
    candidate = Path(expanded).expanduser()
    if not candidate.is_absolute():
        candidate = install_dir / candidate
    return candidate.resolve(strict=False)


def _default_platform_user_dirs(
    *,
    home: str | Path | None = None,
    xdg_data_home: str | Path | None = None,
) -> tuple[Path, ...]:
    home_path = Path(home).expanduser() if home is not None else Path.home()
    data_home = (
        Path(xdg_data_home).expanduser()
        if xdg_data_home is not None
        else Path(os.environ.get("XDG_DATA_HOME", home_path / ".local" / "share"))
    )
    candidates = [
        (data_home / "Paradox Interactive" / "Hearts of Iron IV").resolve(strict=False),
        (
            home_path / ".local" / "share" / "Paradox Interactive" / "Hearts of Iron IV"
        ).resolve(strict=False),
        (home_path / "Documents" / "Paradox Interactive" / "Hearts of Iron IV").resolve(
            strict=False
        ),
    ]
    return tuple(dict.fromkeys(candidates))


def detect_paradox_user_dir(
    hoi4_install: str | Path | None = None,
    *,
    home: str | Path | None = None,
    xdg_data_home: str | Path | None = None,
) -> Path | None:
    """Resolve the live Paradox user directory for Hearts of Iron IV.

    Reads ``gameDataPath`` from ``launcher-settings.json`` when ``hoi4_install``
    is provided, otherwise returns the platform default user directory.
    """

    if hoi4_install is not None:
        install = Path(hoi4_install).expanduser().resolve(strict=False)
        settings_path = install / "launcher-settings.json"
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict) and isinstance(data.get("gameDataPath"), str):
            expanded = _expand_launcher_path(
                data["gameDataPath"],
                install,
                home=home,
                xdg_data_home=xdg_data_home,
            )
            if expanded is not None:
                return expanded
    defaults = _default_platform_user_dirs(home=home, xdg_data_home=xdg_data_home)
    if sys.platform.startswith("linux"):
        return defaults[0]
    return defaults[-1]


def _resolve_install_executable(install: Path, raw_exe: str | None) -> Path:
    if raw_exe is not None:
        if "\x00" in raw_exe or not raw_exe.strip():
            raise ValueError(f"Invalid exePath in launcher-settings.json: {raw_exe!r}")
        candidate = Path(raw_exe)
        if not candidate.is_absolute():
            candidate = install / candidate
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(install):
            raise ValueError(
                f"launcher-settings.json exePath escapes install directory: {raw_exe!r}"
            )
        return resolved
    for name in ("run_hoi4", "hoi4", "hoi4.exe"):
        candidate = install / name
        if candidate.is_file():
            return candidate
    return install / ("hoi4.exe" if os.name == "nt" else "run_hoi4")


def inspect_launcher_settings(
    hoi4_install: str | Path,
    *,
    home: str | Path | None = None,
    xdg_data_home: str | Path | None = None,
) -> LauncherSettings:
    """Inspect ``launcher-settings.json`` in ``hoi4_install`` and resolve the executable.

    Falls back to ``run_hoi4`` / ``hoi4`` / ``hoi4.exe`` when
    ``launcher-settings.json`` is absent.

    Raises:
        FileNotFoundError: ``hoi4_install`` does not exist or is not a directory.
        ValueError: ``launcher-settings.json`` is malformed or declares an unsafe
            ``exePath``.
    """

    install = Path(hoi4_install).expanduser().resolve(strict=False)
    if not install.is_dir():
        raise FileNotFoundError(f"HOI4 install directory does not exist: {install}")

    settings_path = install / "launcher-settings.json"
    if not settings_path.is_file():
        return LauncherSettings(
            install_dir=install,
            executable=_resolve_install_executable(install, None),
            game_data_path=detect_paradox_user_dir(None, home=home, xdg_data_home=xdg_data_home),
            settings_path=None,
        )

    try:
        data = json.loads(settings_path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse {settings_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {settings_path}")

    raw_exe = data.get("exePath")
    if raw_exe is not None and not isinstance(raw_exe, str):
        raise ValueError(f"Expected string exePath in {settings_path}")
    executable = _resolve_install_executable(install, raw_exe)

    raw_args = data.get("exeArgs", [])
    if not isinstance(raw_args, list) or not all(isinstance(arg, str) for arg in raw_args):
        raise ValueError(f"Expected string list exeArgs in {settings_path}")
    exe_args = tuple(raw_args)

    debug_args: tuple[str, ...] = ()
    alt_exes = data.get("alternativeExecutables", [])
    if isinstance(alt_exes, list):
        for entry in alt_exes:
            if not isinstance(entry, dict):
                continue
            args = entry.get("exeArgs")
            if (
                isinstance(args, list)
                and all(isinstance(a, str) for a in args)
                and any("debug" in a.lower() for a in args)
            ):
                debug_args = tuple(args)
                break

    raw_game_data = data.get("gameDataPath")
    game_data_path = (
        _expand_launcher_path(raw_game_data, install, home=home, xdg_data_home=xdg_data_home)
        if isinstance(raw_game_data, str)
        else detect_paradox_user_dir(None, home=home, xdg_data_home=xdg_data_home)
    )

    return LauncherSettings(
        install_dir=install,
        executable=executable,
        exe_args=exe_args,
        game_id=data.get("gameId") if isinstance(data.get("gameId"), str) else None,
        display_name=data.get("displayName") if isinstance(data.get("displayName"), str) else None,
        version=data.get("version") if isinstance(data.get("version"), str) else None,
        raw_version=data.get("rawVersion") if isinstance(data.get("rawVersion"), str) else None,
        game_data_path=game_data_path,
        debug_exe_args=debug_args,
        settings_path=settings_path,
    )


def _isolation_boundaries(
    *,
    mod_root: Path,
    hoi4_install: Path | None,
    forbidden_user_dirs: Sequence[str | Path] = (),
    home: str | Path | None = None,
    xdg_data_home: str | Path | None = None,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    forbidden: list[Path] = list(
        _default_platform_user_dirs(home=home, xdg_data_home=xdg_data_home)
    )
    detected = detect_paradox_user_dir(hoi4_install, home=home, xdg_data_home=xdg_data_home)
    if detected is not None:
        forbidden.append(detected)
    for extra in forbidden_user_dirs:
        forbidden.append(Path(extra).expanduser().resolve(strict=False))

    protected = [mod_root]
    if hoi4_install is not None:
        protected.append(hoi4_install)
    return tuple(forbidden), tuple(protected)


def _assert_path_outside_boundaries(
    resolved: Path,
    *,
    forbidden: Sequence[Path],
    protected: Sequence[Path],
) -> None:
    for live in forbidden:
        if resolved == live or resolved.is_relative_to(live) or live.is_relative_to(resolved):
            raise ValueError(
                f"Refusing to use live Paradox user directory {live} for smoke run "
                f"(got {resolved}). Pass a dedicated isolated user_dir instead."
            )

    for root in protected:
        if resolved == root or resolved.is_relative_to(root) or root.is_relative_to(resolved):
            raise ValueError(
                f"Isolated user_dir {resolved} must not overlap protected directory {root}"
            )


def _assert_safe_isolated_user_dir(
    user_dir: Path,
    *,
    mod_root: Path,
    hoi4_install: Path | None,
    forbidden_user_dirs: Sequence[str | Path] = (),
    home: str | Path | None = None,
    xdg_data_home: str | Path | None = None,
) -> Path:
    resolved = user_dir.expanduser().resolve(strict=False)
    forbidden, protected = _isolation_boundaries(
        mod_root=mod_root,
        hoi4_install=hoi4_install,
        forbidden_user_dirs=forbidden_user_dirs,
        home=home,
        xdg_data_home=xdg_data_home,
    )
    _assert_path_outside_boundaries(resolved, forbidden=forbidden, protected=protected)
    return resolved


def _assert_safe_staged_path(
    resolved_user: Path,
    target: Path,
    *,
    expect_dir: bool,
    forbidden: Sequence[Path],
    protected: Sequence[Path],
) -> Path:
    try:
        rel = target.relative_to(resolved_user)
    except ValueError as exc:
        raise ValueError(
            f"Staged path {target} is not inside isolated user_dir {resolved_user}"
        ) from exc

    current = resolved_user
    for part in rel.parts:
        current = current / part
        resolved_current = current.resolve(strict=False)
        _assert_path_outside_boundaries(
            resolved_current, forbidden=forbidden, protected=protected
        )
        if not resolved_current.is_relative_to(resolved_user):
            raise ValueError(
                f"Staged path {current} resolves outside isolated user_dir {resolved_user} "
                f"(resolved to {resolved_current})"
            )
        if current.is_symlink():
            raise ValueError(
                f"Refusing to follow symlink inside isolated user_dir: {current}"
            )

    if target.exists():
        if expect_dir and not target.is_dir():
            raise ValueError(
                f"Expected directory inside isolated user_dir, found file: {target}"
            )
        if not expect_dir and target.is_dir():
            raise ValueError(
                f"Expected file inside isolated user_dir, found directory: {target}"
            )
    return target


def _render_isolated_mod_descriptor(mod_root: Path, *, mod_name: str | None) -> str:
    if mod_name is not None and (
        not mod_name.strip() or any(ch in mod_name for ch in "\r\n\x00")
    ):
        raise ValueError(f"Invalid mod_name: {mod_name!r}")
    descriptor_file = mod_root / "descriptor.mod"
    lines: list[str] = []
    if descriptor_file.is_file():
        raw_text = descriptor_file.read_text(encoding="utf-8-sig")
        for line in raw_text.splitlines():
            if _DESCRIPTOR_STRIP_RE.match(line):
                continue
            if mod_name is not None and _DESCRIPTOR_NAME_RE.match(line):
                continue
            lines.append(line)
    else:
        display_name = mod_name or mod_root.name or "smoke_mod"
        lines.append(f"name={pdx_string(display_name)}")
        lines.append('supported_version="1.*"')
    if mod_name is not None:
        if not any(_DESCRIPTOR_NAME_RE.match(line) for line in lines):
            lines.insert(0, f"name={pdx_string(mod_name)}")
    elif not any(_DESCRIPTOR_NAME_RE.match(line) for line in lines):
        display_name = mod_root.name or "smoke_mod"
        lines.insert(0, f"name={pdx_string(display_name)}")
    lines.append(f"path={pdx_string(mod_root.as_posix())}")
    return "\n".join(lines) + "\n"


def _render_muted_settings(existing_text: str | None = None) -> str:
    lines: list[str] = []
    if existing_text:
        for line in existing_text.splitlines():
            match = _SETTING_ASSIGN_RE.match(line)
            if match and match.group(1).lower() in _MUTED_AUDIO_SETTING_KEYS:
                continue
            lines.append(line)
    for key, value in _MUTED_AUDIO_SETTINGS:
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def prepare_isolated_user_dir(
    mod_root: str | Path,
    user_dir: str | Path,
    *,
    hoi4_install: str | Path | None = None,
    mod_name: str | None = None,
    disabled_dlcs: Sequence[str] = (),
    mute_audio: bool = True,
    forbidden_user_dirs: Sequence[str | Path] = (),
    home: str | Path | None = None,
    xdg_data_home: str | Path | None = None,
) -> Path:
    """Stage an isolated Paradox ``-userdir`` enabling only ``mod_root``.

    Writes ``mod/<slug>.mod``, ``dlc_load.json``, and (when ``mute_audio=True``)
    zero-volume audio entries in ``settings.txt`` inside ``user_dir`` without
    touching ``mod_root`` or the user's live Paradox saves/settings directory.

    Returns:
        Path to the staged launcher ``.mod`` descriptor inside ``user_dir/mod/``.

    Raises:
        FileNotFoundError: ``mod_root`` does not exist or is not a directory.
        ValueError: ``user_dir`` overlaps a live Paradox user directory,
            ``mod_root``, or ``hoi4_install``.
    """

    resolved_mod = Path(mod_root).expanduser().resolve(strict=False)
    if not resolved_mod.is_dir():
        raise FileNotFoundError(f"Mod root does not exist: {resolved_mod}")
    resolved_install = (
        Path(hoi4_install).expanduser().resolve(strict=False)
        if hoi4_install is not None
        else None
    )
    forbidden, protected = _isolation_boundaries(
        mod_root=resolved_mod,
        hoi4_install=resolved_install,
        forbidden_user_dirs=forbidden_user_dirs,
        home=home,
        xdg_data_home=xdg_data_home,
    )
    resolved_user = _assert_safe_isolated_user_dir(
        Path(user_dir),
        mod_root=resolved_mod,
        hoi4_install=resolved_install,
        forbidden_user_dirs=forbidden_user_dirs,
        home=home,
        xdg_data_home=xdg_data_home,
    )

    slug = safe_file_stem(mod_name or resolved_mod.name, fallback="smoke_mod")
    mod_dir = resolved_user / "mod"
    logs_dir = resolved_user / "logs"
    saves_dir = resolved_user / "save games"
    descriptor_path = mod_dir / f"{slug}.mod"
    dlc_load_path = resolved_user / "dlc_load.json"
    settings_file = resolved_user / "settings.txt"

    # Validate every resolved directory and output file before creating or
    # modifying anything on disk so symlinks inside user_dir cannot escape.
    for stage_dir in (mod_dir, logs_dir, saves_dir):
        _assert_safe_staged_path(
            resolved_user,
            stage_dir,
            expect_dir=True,
            forbidden=forbidden,
            protected=protected,
        )
    for crash_subdir in _CRASH_ARTIFACT_DIRS:
        crash_dir = resolved_user / crash_subdir
        if crash_dir.exists() or crash_dir.is_symlink():
            _assert_safe_staged_path(
                resolved_user,
                crash_dir,
                expect_dir=True,
                forbidden=forbidden,
                protected=protected,
            )
    error_log_existing = logs_dir / "error.log"
    if error_log_existing.exists() or error_log_existing.is_symlink():
        _assert_safe_staged_path(
            resolved_user,
            error_log_existing,
            expect_dir=False,
            forbidden=forbidden,
            protected=protected,
        )
    _assert_safe_staged_path(
        resolved_user,
        descriptor_path,
        expect_dir=False,
        forbidden=forbidden,
        protected=protected,
    )
    _assert_safe_staged_path(
        resolved_user,
        dlc_load_path,
        expect_dir=False,
        forbidden=forbidden,
        protected=protected,
    )
    if mute_audio or settings_file.is_symlink():
        _assert_safe_staged_path(
            resolved_user,
            settings_file,
            expect_dir=False,
            forbidden=forbidden,
            protected=protected,
        )

    descriptor_text = _render_isolated_mod_descriptor(resolved_mod, mod_name=mod_name)
    mod_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    saves_dir.mkdir(parents=True, exist_ok=True)

    descriptor_path.write_text(descriptor_text, encoding="utf-8")

    dlc_load = {
        "enabled_mods": [f"mod/{slug}.mod"],
        "disabled_dlcs": list(disabled_dlcs),
    }
    dlc_load_path.write_text(
        json.dumps(dlc_load, indent=2) + "\n",
        encoding="utf-8",
    )
    if mute_audio:
        existing = settings_file.read_text(encoding="utf-8-sig") if settings_file.is_file() else None
        settings_file.write_text(_render_muted_settings(existing), encoding="utf-8")
    return descriptor_path


def _validate_smoke_config(config: SmokeRunConfig) -> tuple[str | None, int | None, str | None]:
    if config.timeout_seconds <= 0:
        raise ValueError(f"timeout_seconds must be positive, got {config.timeout_seconds!r}")
    if config.terminate_grace_seconds < 0:
        raise ValueError(
            f"terminate_grace_seconds must be non-negative, got {config.terminate_grace_seconds!r}"
        )

    tag: str | None = None
    if config.start_tag is not None:
        normalized = config.start_tag.strip().upper()
        if not _TAG_RE.fullmatch(normalized):
            raise ValueError(
                f"Invalid start_tag {config.start_tag!r}; expected a 3-character country tag"
            )
        tag = normalized

    speed: int | None = None
    if config.start_speed is not None:
        if isinstance(config.start_speed, bool) or not 1 <= config.start_speed <= 5:
            raise ValueError(
                f"Invalid start_speed {config.start_speed!r}; expected an integer from 1 to 5"
            )
        speed = config.start_speed

    autosave: str | None = None
    if config.autosave is not None:
        cleaned = config.autosave.strip()
        if not cleaned or any(ch.isspace() or ch == "\x00" for ch in cleaned):
            raise ValueError(f"Invalid autosave setting: {config.autosave!r}")
        autosave = cleaned

    for extra in config.extra_args:
        if not isinstance(extra, str) or "\x00" in extra or "\n" in extra or "\r" in extra:
            raise ValueError(f"Invalid extra CLI argument: {extra!r}")
        lowered = extra.strip().lower()
        if lowered == "-userdir" or lowered.startswith("-userdir="):
            raise ValueError(
                "Do not pass -userdir in extra_args; use user_dir so isolation is enforced"
            )

    return tag, speed, autosave


def build_hoi4_command(
    config: SmokeRunConfig,
    *,
    user_dir: Path,
    launcher: LauncherSettings | None = None,
) -> tuple[str, ...]:
    """Construct the HOI4 argv tuple for an isolated smoke run.

    Always appends ``-userdir=<user_dir>`` so HOI4 runs against the isolated
    directory rather than the user's live Paradox profile.

    Raises:
        FileNotFoundError: ``hoi4_install`` is missing or ``xvfb=True`` without
            ``xvfb-run`` on ``PATH``.
        ValueError: Any flag value or ``launcher-settings.json`` entry is invalid.
    """

    tag, speed, autosave = _validate_smoke_config(config)
    settings = launcher or inspect_launcher_settings(config.hoi4_install)

    argv: list[str] = []
    if config.xvfb:
        xvfb_bin = shutil.which("xvfb-run")
        if xvfb_bin is None:
            raise FileNotFoundError("xvfb=True requires 'xvfb-run' to be installed on PATH")
        argv.extend([xvfb_bin, "-a"])

    argv.append(str(settings.executable))
    if config.include_launcher_args:
        argv.extend(settings.exe_args)
    if config.debug:
        argv.append("-debug")
    if config.hands_off:
        argv.append("-hands_off")
    if config.mute_audio and not any(
        arg.strip().lower() == "-nosound" for arg in config.extra_args
    ):
        argv.append("-nosound")
    if tag is not None:
        argv.append(f"-start_tag={tag}")
    if speed is not None:
        argv.append(f"-start_speed={speed}")
    if autosave is not None:
        argv.append(f"-autosave={autosave}")
    argv.append(f"-userdir={user_dir.expanduser().resolve(strict=False)}")
    argv.extend(config.extra_args)
    return tuple(argv)


def _signal_process(proc: subprocess.Popen[str], sig: int, *, use_process_group: bool) -> bool:
    try:
        if use_process_group and os.name == "posix":
            os.killpg(proc.pid, sig)
        elif sig == signal.SIGTERM:
            proc.terminate()
        else:
            proc.kill()
    except ProcessLookupError:
        return False
    return True


def _wait_for_group_exit(pgid: int, deadline: float) -> bool:
    """Wait for children that outlive the launcher and close both output pipes."""
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(remaining, 0.05))


def _default_process_runner(
    command: Sequence[str],
    cwd: Path,
    env: Mapping[str, str],
    timeout_seconds: float,
    terminate_grace_seconds: float,
) -> ProcessExecutionResult:
    use_pg = os.name == "posix"
    started = time.monotonic()
    proc = subprocess.Popen(  # noqa: S603
        list(command),
        cwd=str(cwd),
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=use_pg,
    )
    timed_out = False
    terminated_gracefully = False
    killed = False
    try:
        deadline = time.monotonic() + timeout_seconds
        try:
            output = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            output = None
        # A successful launcher may hand off the game and exit. Give the
        # group the remaining time, but clean up a failed launch immediately.
        if output is not None and proc.returncode:
            deadline = time.monotonic()
        if output is None or (use_pg and not _wait_for_group_exit(proc.pid, deadline)):
            timed_out = output is None or proc.returncode == 0
            _signal_process(proc, signal.SIGTERM, use_process_group=use_pg)
            deadline = time.monotonic() + terminate_grace_seconds
            try:
                if output is None:
                    output = proc.communicate(timeout=terminate_grace_seconds)
            except subprocess.TimeoutExpired:
                killed = True
                _signal_process(proc, getattr(signal, "SIGKILL", signal.SIGTERM), use_process_group=use_pg)
                output = proc.communicate()
            else:
                if use_pg and not _wait_for_group_exit(proc.pid, deadline):
                    killed = _signal_process(proc, signal.SIGKILL, use_process_group=True)
                terminated_gracefully = not killed
        stdout, stderr = output
    except BaseException:
        # A separate session does not get the caller's Ctrl-C. Reap it
        # before the caller removes its user directory, even during timeout.
        try:
            _signal_process(proc, signal.SIGTERM, use_process_group=use_pg)
            proc.wait(timeout=terminate_grace_seconds)
        except subprocess.TimeoutExpired:
            pass
        finally:
            # Descendants may outlive their launcher (e.g. xvfb-run).
            if use_pg or proc.poll() is None:
                _signal_process(proc, getattr(signal, "SIGKILL", signal.SIGTERM), use_process_group=use_pg)
            proc.wait()
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
        raise
    duration = time.monotonic() - started
    return ProcessExecutionResult(
        returncode=proc.returncode,
        duration_seconds=duration,
        timed_out=timed_out,
        terminated_gracefully=terminated_gracefully,
        killed=killed,
        stdout=stdout or "",
        stderr=stderr or "",
    )


_ArtifactFingerprint: TypeAlias = tuple[int, int, int, int, bytes | None]
_MAX_FINGERPRINT_HASH_BYTES = 4 * 1024 * 1024


def _collect_files(directory: Path, *, root: Path | None = None) -> tuple[Path, ...]:
    if directory.is_symlink() or not directory.is_dir():
        return ()
    resolved_root = root.resolve(strict=False) if root is not None else None
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(directory, followlinks=False):
        current_dir = Path(dirpath)
        dirnames[:] = [
            name for name in sorted(dirnames) if not (current_dir / name).is_symlink()
        ]
        for name in sorted(filenames):
            candidate = current_dir / name
            if candidate.is_symlink() or not candidate.is_file():
                continue
            if resolved_root is not None and not candidate.resolve(strict=False).is_relative_to(
                resolved_root
            ):
                continue
            found.append(candidate)
    return tuple(sorted(found))


def _file_fingerprint(
    path: Path, *, always_hash: bool = False
) -> _ArtifactFingerprint | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        stat = path.stat()
        digest: bytes | None = None
        if always_hash or stat.st_size <= _MAX_FINGERPRINT_HASH_BYTES:
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").digest()
        return (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, digest)
    except OSError:
        return None


def _snapshot_directory_artifacts(
    directory: Path, *, root: Path
) -> dict[Path, _ArtifactFingerprint]:
    snapshot: dict[Path, _ArtifactFingerprint] = {}
    for path in _collect_files(directory, root=root):
        fp = _file_fingerprint(path)
        if fp is not None:
            snapshot[path] = fp
    return snapshot


def _new_or_updated_artifacts(
    directory: Path,
    before: Mapping[Path, _ArtifactFingerprint],
    *,
    root: Path,
) -> tuple[Path, ...]:
    produced: list[Path] = []
    for path in _collect_files(directory, root=root):
        prev = before.get(path)
        if prev is None:
            produced.append(path)
            continue
        cur = _file_fingerprint(path)
        if cur is None or cur != prev:
            produced.append(path)
    return tuple(sorted(produced))


def _stderr_indicates_crash(stderr: str) -> bool:
    lowered = stderr.casefold()
    return any(token in lowered for token in _CRASH_STDERR_TOKENS)


def run_hoi4_smoke(
    mod_root: str | Path,
    hoi4_install: str | Path,
    *,
    user_dir: str | Path | None = None,
    debug: bool = True,
    hands_off: bool = True,
    start_tag: str | None = None,
    start_speed: int | None = None,
    autosave: str | None = None,
    timeout_seconds: float = 120.0,
    terminate_grace_seconds: float = 5.0,
    include_launcher_args: bool = True,
    extra_args: Sequence[str] = (),
    disabled_dlcs: Sequence[str] = (),
    xvfb: bool = False,
    mute_audio: bool = True,
    dry_run: bool = False,
    keep_user_dir: bool | None = None,
    allow_timeout_stop: bool | None = None,
    mod_name: str | None = None,
    env: Mapping[str, str] | None = None,
    process_runner: ProcessRunner | None = None,
    forbidden_user_dirs: Sequence[str | Path] = (),
) -> SmokeRunReport:
    """Run an isolated HOI4 smoke test and attribute ``error.log`` to ``mod_root``.

    Stages a dedicated ``-userdir`` (auto-created in a temporary directory when
    ``user_dir`` is omitted) so the user's real Paradox saves and settings are
    never modified. Pass ``process_runner`` in tests to exercise full command
    construction, isolation, log parsing, and artifact reporting without
    launching Steam or a GUI.

    Raises:
        FileNotFoundError: ``mod_root``, ``hoi4_install``, the game executable
            (when launching for real), or ``xvfb-run`` (when ``xvfb=True``) is
            missing.
        ValueError: Configuration flags or ``user_dir`` isolation checks fail.
    """

    resolved_mod = Path(mod_root).expanduser().resolve(strict=False)
    if not resolved_mod.is_dir():
        raise FileNotFoundError(f"Mod root does not exist: {resolved_mod}")
    resolved_install = Path(hoi4_install).expanduser().resolve(strict=False)
    launcher = inspect_launcher_settings(resolved_install)

    config = SmokeRunConfig(
        mod_root=resolved_mod,
        hoi4_install=resolved_install,
        user_dir=Path(user_dir).expanduser().resolve(strict=False) if user_dir is not None else None,
        debug=debug,
        hands_off=hands_off,
        start_tag=start_tag,
        start_speed=start_speed,
        autosave=autosave,
        timeout_seconds=timeout_seconds,
        terminate_grace_seconds=terminate_grace_seconds,
        include_launcher_args=include_launcher_args,
        extra_args=tuple(extra_args),
        disabled_dlcs=tuple(disabled_dlcs),
        xvfb=xvfb,
        mute_audio=mute_audio,
        dry_run=dry_run,
        keep_user_dir=keep_user_dir,
        allow_timeout_stop=allow_timeout_stop,
        mod_name=mod_name,
        env_overrides=tuple(sorted((env or {}).items())),
    )
    _validate_smoke_config(config)

    created_temp = config.user_dir is None
    should_cleanup = (not keep_user_dir) if created_temp else (keep_user_dir is False)

    if config.user_dir is None:
        isolated_dir = Path(tempfile.mkdtemp(prefix="hoi4-smoke-userdir-")).resolve(strict=False)
    else:
        isolated_dir = _assert_safe_isolated_user_dir(
            config.user_dir,
            mod_root=resolved_mod,
            hoi4_install=resolved_install,
            forbidden_user_dirs=forbidden_user_dirs,
        )

    cleaned = False
    try:
        command = build_hoi4_command(config, user_dir=isolated_dir, launcher=launcher)
        if dry_run:
            if created_temp and should_cleanup:
                shutil.rmtree(isolated_dir, ignore_errors=True)
                cleaned = True
            return SmokeRunReport(
                mod_root=resolved_mod,
                hoi4_install=resolved_install,
                user_dir=isolated_dir,
                command=command,
                status="dry_run",
                exit_code=None,
                duration_seconds=0.0,
                timed_out=False,
                terminated_gracefully=False,
                killed=False,
                crashed=False,
                hanged=False,
                dry_run=True,
                error_log_path=None,
                game_log=None,
                crash_artifacts=(),
                save_artifacts=(),
                user_dir_cleaned=cleaned,
            )

        prepare_isolated_user_dir(
            resolved_mod,
            isolated_dir,
            hoi4_install=resolved_install,
            mod_name=mod_name,
            disabled_dlcs=disabled_dlcs,
            mute_audio=config.mute_audio,
            forbidden_user_dirs=forbidden_user_dirs,
        )

        if process_runner is None and not launcher.executable.is_file():
            raise FileNotFoundError(f"HOI4 executable does not exist: {launcher.executable}")

        # Snapshot pre-existing artifacts so reusing an explicit user_dir
        # never attributes prior-run crash dumps, saves, or stale error.log
        # files to the current invocation.
        error_log_candidate = isolated_dir / "logs" / "error.log"
        pre_error_log_fp = (
            _file_fingerprint(error_log_candidate, always_hash=True)
            if error_log_candidate.resolve(strict=False).is_relative_to(isolated_dir)
            else None
        )
        pre_crash_snapshots = {
            subdir: _snapshot_directory_artifacts(isolated_dir / subdir, root=isolated_dir)
            for subdir in _CRASH_ARTIFACT_DIRS
        }
        pre_save_snapshot = _snapshot_directory_artifacts(
            isolated_dir / "save games", root=isolated_dir
        )

        run_env = dict(os.environ)
        if config.mute_audio:
            run_env.update(_MUTED_AUDIO_ENV)
        run_env.update(dict(config.env_overrides))
        runner = process_runner or _default_process_runner
        exec_result = runner(
            command,
            launcher.install_dir,
            run_env,
            config.timeout_seconds,
            config.terminate_grace_seconds,
        )

        post_error_log_fp = (
            _file_fingerprint(error_log_candidate, always_hash=True)
            if error_log_candidate.resolve(strict=False).is_relative_to(isolated_dir)
            else None
        )
        error_log_path: Path | None = (
            error_log_candidate
            if post_error_log_fp is not None and post_error_log_fp != pre_error_log_fp
            else None
        )
        # Reused profiles sometimes append instead of truncating the log.
        # Exclude an unchanged prefix only when it is demonstrably the old log.
        start_offset = 0
        if error_log_path and pre_error_log_fp and post_error_log_fp:
            _, old_size, _, _, old_digest = pre_error_log_fp
            if (old_size < post_error_log_fp[1] and pre_error_log_fp[0] == post_error_log_fp[0]):
                with error_log_path.open("rb") as stream:
                    if hashlib.sha256(stream.read(old_size)).digest() == old_digest:
                        start_offset = old_size
        game_log: GameLogReport | None = (
            parse_hoi4_error_log(error_log_path, resolved_mod, start_offset=start_offset)
            if error_log_path is not None
            else None
        )

        crash_files: list[Path] = []
        for subdir in _CRASH_ARTIFACT_DIRS:
            crash_files.extend(
                _new_or_updated_artifacts(
                    isolated_dir / subdir, pre_crash_snapshots[subdir], root=isolated_dir
                )
            )
        crash_artifacts = tuple(sorted(crash_files))
        save_artifacts = _new_or_updated_artifacts(
            isolated_dir / "save games", pre_save_snapshot, root=isolated_dir
        )

        allow_timeout = config.hands_off if allow_timeout_stop is None else allow_timeout_stop
        crashed = bool(crash_artifacts) or (
            not exec_result.timed_out
            and exec_result.returncode is not None
            and (
                exec_result.returncode < 0
                or exec_result.returncode >= 128
                or (
                    exec_result.returncode != 0
                    and _stderr_indicates_crash(exec_result.stderr)
                )
            )
        )
        hanged = exec_result.killed or (exec_result.timed_out and not allow_timeout)
        attributed_count = len(game_log.entries) if game_log is not None else 0

        if crashed:
            status = "crashed"
        elif hanged:
            status = "hung"
        elif attributed_count > 0:
            status = "mod_errors"
        elif game_log is not None and game_log.unattributed_failures:
            status = "engine_errors"
        elif not exec_result.timed_out and exec_result.returncode not in (0, None):
            status = "failed"
        else:
            status = "passed"

        if should_cleanup:
            shutil.rmtree(isolated_dir, ignore_errors=True)
            cleaned = True

        return SmokeRunReport(
            mod_root=resolved_mod,
            hoi4_install=resolved_install,
            user_dir=isolated_dir,
            command=command,
            status=status,
            exit_code=exec_result.returncode,
            duration_seconds=exec_result.duration_seconds,
            timed_out=exec_result.timed_out,
            terminated_gracefully=exec_result.terminated_gracefully,
            killed=exec_result.killed,
            crashed=crashed,
            hanged=hanged,
            dry_run=False,
            error_log_path=error_log_path,
            game_log=game_log,
            crash_artifacts=crash_artifacts,
            save_artifacts=save_artifacts,
            stdout=exec_result.stdout,
            stderr=exec_result.stderr,
            user_dir_cleaned=cleaned,
        )
    except BaseException:
        if created_temp and should_cleanup:
            shutil.rmtree(isolated_dir, ignore_errors=True)
        raise


def format_smoke_run_report(report: SmokeRunReport) -> str:
    """Render a concise human-readable summary of a ``SmokeRunReport``."""

    verdict = "PASS" if report.success else "FAIL"
    lines = [
        f"HOI4 smoke run: {verdict} ({report.status})",
        f"mod: {report.mod_root}",
        f"install: {report.hoi4_install}",
        f"user_dir: {report.user_dir}{' (cleaned)' if report.user_dir_cleaned else ''}",
        f"command: {' '.join(report.command)}",
        f"duration: {report.duration_seconds:.2f}s",
        f"exit_code: {report.exit_code}",
        f"timed_out: {'yes' if report.timed_out else 'no'} "
        f"(graceful={'yes' if report.terminated_gracefully else 'no'}, "
        f"killed={'yes' if report.killed else 'no'})",
        f"crashed: {'yes' if report.crashed else 'no'}, hanged: {'yes' if report.hanged else 'no'}",
        f"save artifacts: {len(report.save_artifacts)}, crash artifacts: {len(report.crash_artifacts)}",
    ]
    if report.game_log is not None:
        lines.append(format_game_log_report(report.game_log))
    elif not report.dry_run:
        lines.append("error.log: not generated")
    return "\n".join(lines)
