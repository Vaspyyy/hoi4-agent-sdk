"""Parse HOI4's error log and attribute engine failures to one mod."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .types import ValidationIssue

_RECORD_RE = re.compile(
    r"^\[(?P<time>[0-9]{2}:[0-9]{2}:[0-9]{2})\]"
    r"\[(?P<game_date>[^\]]+)\]"
    r"(?:\[(?P<source>[^\]]+)\])?:\s*(?P<message>.*)$"
)
_FILE_RE = re.compile(
    r"\b(?:in\s+)?file\s*:\s*"
    r'(?:"(?P<quoted_path>[^"\r\n]+)"|(?P<plain_path>.+?))'
    r"(?=\s+(?:near\s+)?line\s*:?\s*[0-9]+|[\r\n]|$)",
    re.IGNORECASE,
)
_LINE_RE = re.compile(r"(?:near\s+)?line\s*:?\s*([0-9]+)", re.IGNORECASE)
_PATH_SEGMENT = r"[^\s:'\"\[\]\r\n/\\](?:[^:'\"\[\]\r\n/\\]*[^\s:'\"\[\]\r\n/\\])?"
_PATH_LINE_RE = re.compile(
    rf"['\"]?(?P<path>{_PATH_SEGMENT}(?:[/\\]{_PATH_SEGMENT})+)"
    r":(?P<line>[0-9]+):",
)
_NAME_GEN_RE = re.compile(
    r"failed to generate a name for a character of origins\s+"
    r"(?P<origin>.+?)\s+and for country\s+(?P<country>[^\r\n]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GameLogEntry:
    """One parsed engine-log record."""

    timestamp: datetime | None
    source: str
    message: str
    relative_path: str | None
    line: int | None
    error_class: str
    raw: str
    game_date: str | None = None


@dataclass(frozen=True)
class GameLogReport:
    """Mod-owned records plus attribution and freshness metadata."""

    log_path: Path
    mod_root: Path
    entries: tuple[GameLogEntry, ...]
    ignored_entry_count: int
    unscoped_entry_count: int
    start_offset: int
    next_offset: int
    log_mtime: datetime
    fresh_after: datetime | None = None
    unattributed_failures: tuple[GameLogEntry, ...] = ()

    @property
    def is_fresh(self) -> bool:
        """Whether the log was written after ``fresh_after`` (always true without it)."""
        return self.fresh_after is None or self.log_mtime >= self.fresh_after

    @property
    def groups(self) -> dict[str, int]:
        """How many entries each error class has, sorted by class."""
        return dict(sorted(Counter(entry.error_class for entry in self.entries).items()))

    @property
    def validation_errors(self) -> tuple[ValidationIssue, ...]:
        """The entries as ``ValidationIssue`` errors, plus ``stale_game_log`` when the log is old."""
        issues: list[ValidationIssue] = []
        if not self.is_fresh:
            assert self.fresh_after is not None
            issues.append(
                ValidationIssue(
                    message=(
                        f"HOI4 error log predates the audited mod: {self.log_mtime.isoformat()} "
                        f"< {self.fresh_after.isoformat()}"
                    ),
                    severity="error",
                    code="stale_game_log",
                    file_path=str(self.log_path),
                )
            )
        for entry in self.entries:
            # A report built by hand may hold an entry no file was found for.
            relative_path = entry.relative_path
            issues.append(
                ValidationIssue(
                    message=f"HOI4 [{entry.error_class}] {entry.message}",
                    severity="error",
                    code="game_log_error",
                    file_path=(
                        str(self.mod_root / relative_path) if relative_path is not None else None
                    ),
                    line=entry.line,
                )
            )
        for entry in self.unattributed_failures:
            issues.append(
                ValidationIssue(
                    message=f"HOI4 [{entry.error_class}] (unattributed) {entry.message}",
                    severity="error",
                    code="game_log_error",
                    file_path=str(self.log_path),
                )
            )
        return tuple(issues)

    def to_dict(self) -> dict[str, object]:
        """Return the report as plain JSON-ready values."""
        return {
            "log_path": str(self.log_path),
            "mod_root": str(self.mod_root),
            "owned_errors": len(self.entries),
            "ignored_entries": self.ignored_entry_count,
            "unattributed_failure_count": len(self.unattributed_failures),
            "unattributed_failures": [
                {"game_date": e.game_date, "message": e.message, "error_class": e.error_class,
                 "relative_path": e.relative_path, "line": e.line}
                for e in self.unattributed_failures
            ],
            "unscoped_entries": self.unscoped_entry_count,
            "groups": self.groups,
            "start_offset": self.start_offset,
            "next_offset": self.next_offset,
            "log_mtime": self.log_mtime.isoformat(),
            "fresh_after": (
                self.fresh_after.isoformat() if self.fresh_after is not None else None
            ),
            "is_fresh": self.is_fresh,
            "entries": [
                {
                    "timestamp": (
                        entry.timestamp.isoformat()
                        if entry.timestamp is not None
                        else None
                    ),
                    "source": entry.source,
                    "game_date": entry.game_date,
                    "message": entry.message,
                    "relative_path": entry.relative_path,
                    "line": entry.line,
                    "error_class": entry.error_class,
                }
                for entry in self.entries
            ],
        }


def _classify(message: str) -> str:
    lowered = message.casefold()
    patterns = (
        ("missing_event", "tried to trigger non-existant event"),
        ("missing_event", "tried to trigger non-existent event"),
        ("missing_event", "tried to trigger nonexistent event"),
        ("invalid_idea", "is not a valid idea"),
        ("map_error", "map_error:"),
        ("map_error", "failed to load the map"),
        (
            "runtime_recruit_character",
            "recruit_character should only happen in game/history files",
        ),
        (
            "equipment_variant_unlock",
            "appears to not have been unlocked",
        ),
        ("equipment_variant_category", "equipment category differs"),
        ("equipment_variant_unbuildable", "unbuildable plane variant"),
        ("character_name_generation", "failed to generate a name for a character"),
        ("equipment_variant", "could not find proper equipment variant"),
        ("unexpected_token", "unexpected token"),
        ("unknown_trigger", "unknown trigger"),
        ("unknown_effect", "unknown effect"),
        ("unknown_category", "unknown category"),
        ("invalid_database_object", "invalid database object"),
        ("missing_localization", "no localization"),
        ("invalid_trigger", "invalid trigger"),
        ("invalid_effect", "invalid effect"),
    )
    for name, token in patterns:
        if token in lowered:
            return name
    return "engine_error"


def _entry_timestamp(clock: str, log_mtime: datetime) -> datetime:
    parsed = datetime.strptime(clock, "%H:%M:%S").time()
    candidate = datetime.combine(log_mtime.date(), parsed, tzinfo=log_mtime.tzinfo)
    if candidate - log_mtime > timedelta(hours=12):
        candidate -= timedelta(days=1)
    return candidate


def _extract_relative_path(message: str) -> str | None:
    match = _FILE_RE.search(message)
    if match is None:
        path_match = _PATH_LINE_RE.search(message)
        if path_match is None:
            return None
        value = path_match.group("path")
    else:
        value = match.group("quoted_path") or match.group("plain_path")
    value = value.replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    return value


def _normalize_country_name(name: str) -> str:
    return " ".join(name.replace("_", " ").split()).casefold()


def _infer_name_generation_path(
    message: str,
    history_by_name: dict[str, list[str]],
) -> str | None:
    match = _NAME_GEN_RE.search(message)
    if match is None:
        return None
    for raw_name in (match.group("country"), match.group("origin")):
        stripped = raw_name.strip()
        candidates = [_normalize_country_name(stripped)]
        without_period = stripped.rstrip(".")
        if without_period != stripped:
            candidates.append(_normalize_country_name(without_period))
        for key in candidates:
            paths = history_by_name.get(key)
            if not paths:
                continue
            return paths[0] if len(paths) == 1 else None
    return None


def _parse_records(text: str, log_mtime: datetime) -> list[GameLogEntry]:
    records: list[GameLogEntry] = []
    current: list[str] = []
    metadata: tuple[datetime, str, str, str] | None = None

    def flush() -> None:
        nonlocal current, metadata
        if metadata is None:
            current = []
            return
        timestamp, source, game_date, first_message = metadata
        message = "\n".join([first_message, *current]).strip()
        relative_path = _extract_relative_path(message)
        line_match = _LINE_RE.search(message)
        path_line_match = _PATH_LINE_RE.search(message)
        records.append(
            GameLogEntry(
                timestamp=timestamp,
                source=source,
                message=message,
                relative_path=relative_path,
                line=(
                    int(line_match.group(1))
                    if line_match
                    else int(path_line_match.group("line"))
                    if path_line_match
                    else None
                ),
                error_class=_classify(message),
                raw=message,
                game_date=game_date,
            )
        )
        current = []
        metadata = None

    for line in text.splitlines():
        match = _RECORD_RE.match(line)
        if match is None:
            if metadata is not None:
                current.append(line)
            continue
        flush()
        metadata = (
            _entry_timestamp(match.group("time"), log_mtime),
            match.group("source") or "",
            match.group("game_date"),
            match.group("message"),
        )
    flush()
    return records


def parse_hoi4_error_log(
    log_path: str | Path,
    mod_root: str | Path,
    *,
    since: datetime | None = None,
    start_offset: int = 0,
    fresh_after: datetime | None = None,
    incremental: bool = False,
) -> GameLogReport:
    """Report owned errors and separate map or dated runtime failures without an owner.

    With ``incremental=True``, retain the last record until another complete
    header establishes its boundary. Resume with the returned byte
    ``next_offset``; pending data is neither emitted nor counted as ignored.
    Once writing stops, use the default mode at that offset to flush the tail,
    even without a final newline. Offsets beyond EOF (e.g. after truncation)
    raise ``ValueError`` in either mode.

    Raises:
        FileNotFoundError: ``mod_root`` or ``log_path`` does not exist.
        ValueError: ``start_offset`` is outside the file.
    """

    path = Path(log_path).resolve()
    root = Path(mod_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Mod root does not exist: {root}")
    raw = path.read_bytes()
    if start_offset < 0 or start_offset > len(raw):
        raise ValueError(
            f"start_offset must be between 0 and {len(raw)}, got {start_offset}"
        )
    log_mtime = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    normalized_since = since
    if normalized_since is not None and normalized_since.tzinfo is None:
        normalized_since = normalized_since.astimezone()
    normalized_fresh_after = fresh_after
    if normalized_fresh_after is not None and normalized_fresh_after.tzinfo is None:
        normalized_fresh_after = normalized_fresh_after.astimezone()

    next_offset = len(raw)
    if incremental:
        # Surrogate escapes keep byte positions exact even for incomplete UTF-8.
        # Do not consume anything until a header is known; this also preserves
        # a split first header. A complete header needs no terminating newline.
        next_offset = start_offset
        position = start_offset
        for line in raw[start_offset:].decode("utf-8", errors="surrogateescape").splitlines(
            keepends=True
        ):
            candidate = line.removeprefix("\ufeff") if position == 0 else line
            if _RECORD_RE.match(candidate.rstrip()):
                next_offset = position
            position += len(line.encode("utf-8", errors="surrogateescape"))

    chunk = raw[start_offset:next_offset].decode("utf-8", errors="replace")
    if start_offset == 0:
        chunk = chunk.removeprefix("\ufeff")
    records = _parse_records(chunk, log_mtime)
    history_by_name: dict[str, list[str]] = {}
    history_dir = root / "history" / "countries"
    if history_dir.is_dir():
        for country_path in sorted(history_dir.glob("*.txt")):
            match = re.match(r"[A-Z0-9]{3}\s+-\s+(.+)\.txt$", country_path.name)
            if match is not None:
                history_by_name.setdefault(
                    _normalize_country_name(match.group(1)), []
                ).append(country_path.relative_to(root).as_posix())
    entries: list[GameLogEntry] = []
    failures: list[GameLogEntry] = []
    ignored = 0
    unscoped = 0

    def record_unowned(entry: GameLogEntry) -> None:
        nonlocal ignored
        if entry.error_class == "map_error" or (
            entry.error_class in {"missing_event", "invalid_idea"}
            and re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", entry.game_date or "")
        ):
            failures.append(entry)
        else:
            ignored += 1

    for entry in records:
        if (
            normalized_since is not None
            and entry.timestamp is not None
            and entry.timestamp < normalized_since
        ):
            ignored += 1
            continue
        if entry.relative_path is None:
            inferred = (
                _infer_name_generation_path(entry.message, history_by_name)
                if entry.error_class == "character_name_generation"
                else None
            )
            if inferred is None:
                record_unowned(entry)
                unscoped += 1
                continue
            entry = GameLogEntry(
                timestamp=entry.timestamp,
                source=entry.source,
                message=entry.message,
                relative_path=inferred,
                line=entry.line,
                error_class=entry.error_class,
                raw=entry.raw,
                game_date=entry.game_date,
            )
        relative_path = entry.relative_path
        assert relative_path is not None
        target = (root / relative_path).resolve(strict=False)
        try:
            target.relative_to(root)
        except ValueError:
            ignored += 1
            continue
        if not target.is_file():
            record_unowned(entry)
            continue
        entries.append(entry)

    return GameLogReport(
        log_path=path,
        mod_root=root,
        entries=tuple(entries),
        unattributed_failures=tuple(failures),
        ignored_entry_count=ignored,
        unscoped_entry_count=unscoped,
        start_offset=start_offset,
        next_offset=next_offset,
        log_mtime=log_mtime,
        fresh_after=normalized_fresh_after,
    )


def format_game_log_report(report: GameLogReport) -> str:
    """Render a concise, grouped report for agents and build logs."""

    lines = [
        f"HOI4 mod log: {'FAIL' if not report.is_fresh or report.entries or report.unattributed_failures else 'PASS'}",
        f"log: {report.log_path}",
        f"mod: {report.mod_root}",
        f"fresh: {'yes' if report.is_fresh else 'no'}",
        f"mod-owned errors: {len(report.entries)}",
        f"unattributed failures: {len(report.unattributed_failures)}",
        f"ignored other/unscoped entries: {report.ignored_entry_count}",
    ]
    lines.extend(f"  {name}: {count}" for name, count in report.groups.items())
    for entry in (*report.entries, *report.unattributed_failures):
        location = entry.relative_path or "<unscoped>"
        if entry.line is not None:
            location += f":{entry.line}"
        first_line = entry.message.splitlines()[0]
        lines.append(f"  {location}: {first_line}")
    return "\n".join(lines)
