#!/usr/bin/env python3
"""Run an isolated Hearts of Iron IV smoke test and attribute error.log to a mod."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from hoi4.config import find_config
from hoi4.runner import format_smoke_run_report, run_hoi4_smoke


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mod_root",
        nargs="?",
        type=Path,
        help="Mod directory. If omitted, discover it from .hoi4.json.",
    )
    parser.add_argument(
        "--hoi4-install",
        type=Path,
        help="HOI4 installation directory. If omitted, discover it from .hoi4.json.",
    )
    parser.add_argument(
        "--config-start",
        type=Path,
        default=Path.cwd(),
        help="Starting directory for .hoi4.json discovery.",
    )
    parser.add_argument(
        "--user-dir",
        type=Path,
        help="Isolated -userdir path (must not overlap live Paradox saves/settings).",
    )
    parser.add_argument(
        "--keep-user-dir",
        action="store_true",
        help="Retain an auto-created temporary -userdir after the run completes.",
    )
    parser.add_argument("--no-debug", action="store_true", help="Omit -debug.")
    parser.add_argument("--no-hands-off", action="store_true", help="Omit -hands_off.")
    parser.add_argument("--start-tag", help="Optional 3-letter country tag for -start_tag=TAG.")
    parser.add_argument(
        "--start-speed",
        type=int,
        choices=(1, 2, 3, 4, 5),
        help="Optional initial speed 1-5 for -start_speed=N.",
    )
    parser.add_argument(
        "--autosave",
        help="Optional autosave frequency for -autosave=VALUE (e.g. MONTHLY).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Seconds to run before graceful termination (default: 120).",
    )
    parser.add_argument(
        "--terminate-grace",
        type=float,
        default=5.0,
        help="Seconds to wait after SIGTERM before SIGKILL (default: 5).",
    )
    parser.add_argument(
        "--no-launcher-args",
        action="store_true",
        help="Do not include exeArgs from launcher-settings.json.",
    )
    parser.add_argument(
        "--disable-dlc",
        action="append",
        default=[],
        help="DLC identifier to disable in isolated dlc_load.json (repeatable).",
    )
    parser.add_argument(
        "--extra-arg",
        action="append",
        default=[],
        help="Additional CLI argument passed to HOI4 (repeatable).",
    )
    parser.add_argument(
        "--xvfb",
        action="store_true",
        help="Wrap command with 'xvfb-run -a' for headless Linux execution.",
    )
    parser.add_argument(
        "--allow-audio",
        action="store_true",
        help="Do not silence HOI4 audio (audio is muted by default for headless/smoke runs).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate isolation and print the command without launching HOI4.",
    )
    parser.add_argument("--mod-name", help="Display name override for the isolated .mod descriptor.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report.")
    return parser


def _resolve_paths(
    mod_root: Path | None,
    hoi4_install: Path | None,
    config_start: Path,
    parser: argparse.ArgumentParser,
) -> tuple[Path, Path]:
    if mod_root is None:
        config = find_config(config_start)
        if config is None or config.mod_path is None:
            parser.error("no mod_root supplied and no usable .hoi4.json was found")
        mod_root = config.mod_path
        if hoi4_install is None:
            hoi4_install = config.hoi4_install
    elif hoi4_install is None:
        config = find_config(mod_root) or find_config(config_start)
        if config is not None:
            hoi4_install = config.hoi4_install
    if hoi4_install is None:
        parser.error("no --hoi4-install supplied and none was found in .hoi4.json")
    return mod_root, hoi4_install


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    mod_root, hoi4_install = _resolve_paths(
        args.mod_root,
        args.hoi4_install,
        args.config_start,
        parser,
    )
    report = run_hoi4_smoke(
        mod_root,
        hoi4_install,
        user_dir=args.user_dir,
        debug=not args.no_debug,
        hands_off=not args.no_hands_off,
        start_tag=args.start_tag,
        start_speed=args.start_speed,
        autosave=args.autosave,
        timeout_seconds=args.timeout,
        terminate_grace_seconds=args.terminate_grace,
        include_launcher_args=not args.no_launcher_args,
        extra_args=args.extra_arg,
        disabled_dlcs=args.disable_dlc,
        xvfb=args.xvfb,
        mute_audio=not args.allow_audio,
        dry_run=args.dry_run,
        keep_user_dir=True if args.keep_user_dir else None,
        mod_name=args.mod_name,
    )
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(format_smoke_run_report(report))
    return 0 if report.success else 1


if __name__ == "__main__":
    raise SystemExit(main())
