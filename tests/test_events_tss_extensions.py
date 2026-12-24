"""Tests for Event model extensions (timeout_days, hidden, major) and event ID format validation."""

from __future__ import annotations

import typing
from pathlib import Path

import pytest

from hoi4 import (
    Event,
    EventOption,
    Mod,
    VALIDATION_CODES,
    VALIDATION_ERROR_CODES,
    VALIDATION_SEVERITIES,
)
from hoi4.events import load_events_file, serialize_event, serialize_events_file
from hoi4.fields import EnsureEventFields, EventFields
from hoi4.validation import event_is_hidden, validate_event


LOADED_EVENT_SOURCE = """add_namespace = tss_isr

# Event header comment
country_event = {
\tid = tss_isr.1
\ttitle = tss_isr.1.t # title note
\tdesc = tss_isr.1.d
\tpicture = GFX_report_event_generic
\tis_triggered_only = yes
\tfire_only_once = yes
\ttimeout_days = 7 # 7-day auto pick
\thidden = no # visible
\tmajor = no # country only
\tunknown_custom_key = { keep = me }

\timmediate = {
\t\tset_country_flag = tss_isr_seen_1
\t}

\toption = {
\t\tname = tss_isr.1.a
\t\t# keep option comment
\t\tadd_political_power = 10
\t}
}
"""


def _make_mod(tmp_path: Path, source: str, filename: str = "tss_isr_events.txt") -> tuple[Mod, Path]:
    path = tmp_path / "events" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return Mod(tmp_path), path


# ── Model, serialization, and typed fields ──────────────────────────


def test_event_fields_and_ensure_event_fields_include_new_keys() -> None:
    for typed_dict in (EventFields, EnsureEventFields):
        hints = typing.get_type_hints(typed_dict)
        assert hints["timeout_days"] == (int | None)
        assert hints["hidden"] == (bool | None)
        assert hints["major"] == (bool | None)


def test_serialize_new_event_with_timeout_days_hidden_and_major() -> None:
    focus_event = Event(
        id="tss_isr.1",
        title="tss_isr.1.t",
        description="tss_isr.1.d",
        is_triggered_only=True,
        fire_only_once=True,
        timeout_days=7,
        options=[EventOption(name="tss_isr.1.a", effect="add_political_power = 5")],
    )
    rendered = serialize_event(focus_event)
    assert "\ttimeout_days = 7\n" in rendered
    assert "hidden =" not in rendered
    assert "major =" not in rendered

    news_event = Event(
        id="tss_isr_news.1",
        event_type="news_event",
        title="tss_isr_news.1.t",
        description="tss_isr_news.1.d",
        picture="GFX_news_event_tss_s01",
        is_triggered_only=True,
        major=True,
        timeout_days=0,
        options=[EventOption(name="tss_isr_news.1.a")],
    )
    news_rendered = serialize_event(news_event)
    assert "\ttimeout_days = 0\n" in news_rendered
    assert "\tmajor = yes\n" in news_rendered
    assert "hidden =" not in news_rendered

    hidden_event = Event(
        id="tss_isr_sys.1",
        picture="",
        is_triggered_only=True,
        hidden=True,
        immediate="set_country_flag = tss_tick",
    )
    hidden_rendered = serialize_event(hidden_event)
    assert "\thidden = yes\n" in hidden_rendered
    assert "picture =" not in hidden_rendered
    assert "title =" not in hidden_rendered
    assert "option =" not in hidden_rendered


def test_serialize_event_rejects_bool_timeout_days() -> None:
    bad = Event(id="tss_isr.1", timeout_days=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="timeout_days"):
        serialize_event(bad)


def test_create_update_ensure_event_round_trip(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    created = mod.create_event(
        "tss_isr.1",
        is_triggered_only=True,
        fire_only_once=True,
        timeout_days=7,
        hidden=False,
        major=False,
        options=[EventOption(name="tss_isr.1.a", effect="add_stability = 0.02")],
    )
    assert created.timeout_days == 7
    assert created.hidden is False
    assert created.major is False

    news = mod.ensure_event(
        "tss_isr_news.1",
        event_type="news_event",
        is_triggered_only=True,
        major=True,
        timeout_days=14,
        options=[EventOption(name="tss_isr_news.1.a", effect="add_political_power = 1")],
    )
    assert news.major is True
    assert news.timeout_days == 14

    # ensure_event on an existing event patches fields in place.
    updated_news = mod.ensure_event("tss_isr_news.1", timeout_days=21, major=False)
    assert updated_news.timeout_days == 21
    assert updated_news.major is False

    mod.update_event("tss_isr.1", timeout_days=10, hidden=True)
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    ev1 = reloaded.get_event("tss_isr.1")
    assert ev1.timeout_days == 10
    assert ev1.hidden is True
    assert ev1.major is False

    ev_news = reloaded.get_event("tss_isr_news.1")
    assert ev_news.event_type == "news_event"
    assert ev_news.timeout_days == 21
    assert ev_news.major is False
    assert ev_news.hidden is None


# ── Lossless span-patching ──────────────────────────────────────────


def test_loaded_event_no_op_edits_are_byte_identical(tmp_path: Path) -> None:
    mod, path = _make_mod(tmp_path, LOADED_EVENT_SOURCE)
    event = mod.get_event("tss_isr.1")
    assert event.timeout_days == 7
    assert event.hidden is False
    assert event.major is False

    mod.update_event("tss_isr.1", timeout_days=7, hidden=False, major=False)
    mod.save()
    assert path.read_text(encoding="utf-8") == LOADED_EVENT_SOURCE


def test_patching_timeout_days_hidden_major_preserves_comments_and_unknown_keys(
    tmp_path: Path,
) -> None:
    mod, path = _make_mod(tmp_path, LOADED_EVENT_SOURCE)
    mod.update_event("tss_isr.1", timeout_days=14, hidden=True, major=True)
    mod.save(require_changes=True)

    expected = (
        LOADED_EVENT_SOURCE.replace("timeout_days = 7 # 7-day auto pick", "timeout_days = 14 # 7-day auto pick")
        .replace("hidden = no # visible", "hidden = yes # visible")
        .replace("major = no # country only", "major = yes # country only")
    )
    assert path.read_text(encoding="utf-8") == expected

    # Clearing all three removes only those statements.
    mod.discard()
    mod.update_event("tss_isr.1", timeout_days=None, hidden=None, major=None)
    mod.save(require_changes=True)
    cleared = path.read_text(encoding="utf-8")
    assert "timeout_days" not in cleared
    assert "hidden =" not in cleared
    assert "major =" not in cleared
    assert "# Event header comment" in cleared
    assert "unknown_custom_key = { keep = me }" in cleared
    assert "# keep option comment" in cleared


def test_adding_timeout_days_hidden_major_to_existing_event_preserves_rest(
    tmp_path: Path,
) -> None:
    base = (
        "add_namespace = tss_isr\n\n"
        "country_event = {\n"
        "\tid = tss_isr.2\n"
        "\ttitle = tss_isr.2.t # keep\n"
        "\tdesc = tss_isr.2.d\n"
        "\tpicture = GFX_report_event_generic\n"
        "\tis_triggered_only = yes\n"
        "\tcustom_flag = 1 # untouched\n"
        "\toption = {\n"
        "\t\tname = tss_isr.2.a\n"
        "\t\tadd_political_power = 5\n"
        "\t}\n"
        "}\n"
    )
    mod, path = _make_mod(tmp_path, base)
    mod.update_event("tss_isr.2", timeout_days=7, hidden=False, major=True)
    mod.save(require_changes=True)

    written = path.read_text(encoding="utf-8")
    assert written == base.replace(
        "\tis_triggered_only = yes\n",
        "\tis_triggered_only = yes\n\ttimeout_days = 7\n\thidden = no\n\tmajor = yes\n",
    )
    _, events = load_events_file(path)
    assert events[0].timeout_days == 7
    assert events[0].hidden is False
    assert events[0].major is True
    assert serialize_events_file("tss_isr", events, original=written) == written


def test_case_folded_hidden_and_unmodeled_timeout_days_patch_losslessly(tmp_path: Path) -> None:
    source = (
        "add_namespace = tss_isr\n"
        "country_event = {\n"
        "\tid = tss_isr.3\n"
        "\tHidden = yes # uppercase key\n"
        "\ttimeout_days = @tss_default_timeout # constant\n"
        "\timmediate = { set_country_flag = ok }\n"
        "}\n"
    )
    mod, path = _make_mod(tmp_path, source)
    ev = mod.get_event("tss_isr.3")
    assert ev.hidden is True
    assert ev.timeout_days is None

    # Unrelated edit leaves both Hidden = yes and timeout_days = @tss_default_timeout intact.
    mod.update_event("tss_isr.3", major=True)
    mod.save(require_changes=True)
    text = path.read_text(encoding="utf-8")
    assert "\tHidden = yes # uppercase key\n" in text
    assert "\ttimeout_days = @tss_default_timeout # constant\n" in text
    assert "\tmajor = yes\n" in text

    # Flipping hidden updates Hidden = yes in place rather than duplicating hidden.
    mod.discard()
    mod.update_event("tss_isr.3", hidden=False, timeout_days=7)
    mod.save(require_changes=True)
    flipped = path.read_text(encoding="utf-8")
    assert flipped.lower().count("hidden") == 1
    assert "\tHidden = no # uppercase key\n" in flipped
    assert "\ttimeout_days = 7 # constant\n" in flipped

    # Clearing hidden removes the case-folded assignment completely.
    mod.discard()
    mod.update_event("tss_isr.3", hidden=None)
    mod.save(require_changes=True)
    assert "hidden" not in path.read_text(encoding="utf-8").lower()


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"timeout_days": True}, "timeout_days"),
        ({"timeout_days": "7"}, "timeout_days"),
        ({"hidden": "yes"}, "hidden"),
        ({"major": 1}, "major"),
    ],
)
def test_invalid_scalar_types_rejected_without_mutating_mod(
    tmp_path: Path, kwargs: dict[str, object], field: str
) -> None:
    mod = Mod(tmp_path)
    mod.create_event("tss_isr.1", options=[EventOption(name="tss_isr.1.a")])
    before = mod.preview()

    with pytest.raises(TypeError, match=field):
        mod.create_event("tss_isr.2", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match=field):
        mod.update_event("tss_isr.1", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match=field):
        mod.ensure_event("tss_isr.3", **kwargs)  # type: ignore[arg-type]

    assert mod.preview() == before
    assert mod.list_events() == ["tss_isr.1"]


# ── Hidden event validation ─────────────────────────────────────────


def test_hidden_event_without_raw_block_or_options_validates_cleanly(tmp_path: Path) -> None:
    # Direct model without raw_block.
    direct = Event(
        id="tss_isr_sys.1",
        is_triggered_only=True,
        hidden=True,
        immediate="set_country_flag = tss_init",
    )
    assert event_is_hidden(direct) is True
    assert validate_event(direct, namespaces=["tss_isr_sys"]) == []

    # Created via Mod.create_event() without title, description, or options.
    mod = Mod(tmp_path)
    created = mod.create_event(
        "tss_isr_sys.2",
        is_triggered_only=True,
        hidden=True,
        immediate="set_country_flag = tss_tick",
    )
    assert created.title == ""
    assert created.description == ""
    assert created.options == []
    assert event_is_hidden(created) is True
    assert mod.validate(stage="build", strict_localization=True, advice=True) == []

    mod.save(require_changes=True)
    reloaded = Mod(tmp_path)
    loaded = reloaded.get_event("tss_isr_sys.2")
    assert loaded.hidden is True
    assert loaded.options == []
    assert event_is_hidden(loaded) is True
    assert reloaded.validate(stage="build", strict_localization=True, advice=True) == []


def test_unhiding_loaded_event_takes_effect_before_save(tmp_path: Path) -> None:
    source = (
        "add_namespace = tss_isr_sys\n"
        "country_event = {\n"
        "\tid = tss_isr_sys.1\n"
        "\thidden = yes\n"
        "\timmediate = { set_country_flag = ok }\n"
        "}\n"
    )
    mod, _ = _make_mod(tmp_path, source)
    assert mod.validate(stage="build") == []

    # Setting hidden=False before save must immediately stop treating the event as hidden.
    mod.update_event("tss_isr_sys.1", hidden=False)
    assert event_is_hidden(mod.get_event("tss_isr_sys.1")) is False
    codes_false = {f.code for f in mod.validate(stage="build")}
    assert {"missing_event_title", "missing_event_description", "missing_event_options"} <= codes_false

    # Clearing hidden=None before save must also stop treating it as hidden.
    mod.discard()
    mod.update_event("tss_isr_sys.1", hidden=None)
    assert event_is_hidden(mod.get_event("tss_isr_sys.1")) is False
    codes_none = {f.code for f in mod.validate(stage="build")}
    assert {"missing_event_title", "missing_event_description", "missing_event_options"} <= codes_none


def test_event_is_hidden_keeps_raw_block_fallback_for_manual_models() -> None:
    manual = Event(id="t.1", raw_block="id = t.1\nHidden = yes")
    assert event_is_hidden(manual) is True
    explicit_false = Event(id="t.1", hidden=False, raw_block="id = t.1\nHidden = yes")
    assert event_is_hidden(explicit_false) is False


# ── Event ID format validation ──────────────────────────────────────


def test_invalid_event_id_format_code_is_registered_error() -> None:
    assert "invalid_event_id_format" in VALIDATION_CODES
    assert "invalid_event_id_format" in VALIDATION_ERROR_CODES
    assert VALIDATION_SEVERITIES["invalid_event_id_format"] == "error"


@pytest.mark.parametrize(
    "bad_id",
    [
        "TSS_ISR_EVT_TERMS",
        "plain_event",
        "12345",
        "tss_isr.terms",
        "tss_isr.1a",
        "BBA_italy_missiolinis.02_north",
        "tss_isr.",
        ".1",
        "tss_isr..1",
        "my-ns.1",
        "2mod.1",
        "tss_isr.\u00b2",
    ],
)
def test_validate_event_flags_dotless_and_non_numeric_event_ids(bad_id: str) -> None:
    event = Event(
        id=bad_id,
        title="t",
        description="d",
        options=[EventOption(name="a", effect="add_political_power = 1")],
    )
    findings = validate_event(event, namespaces=["tss_isr", "BBA_italy_missiolinis"])
    format_issues = [f for f in findings if f.code == "invalid_event_id_format"]
    assert len(format_issues) == 1, findings
    assert format_issues[0].severity == "error"
    assert format_issues[0].event_id == bad_id


def test_dotless_event_id_in_mod_fails_validation_and_cannot_be_suppressed(tmp_path: Path) -> None:
    source = (
        "country_event = {\n"
        "\tid = TSS_ISR_EVT_TERMS\n"
        "\ttitle = TSS_ISR_EVT_TERMS.t\n"
        "\tdesc = TSS_ISR_EVT_TERMS.d\n"
        "\toption = {\n"
        "\t\tname = TSS_ISR_EVT_TERMS.a\n"
        "\t\tadd_political_power = 5\n"
        "\t}\n"
        "}\n"
    )
    mod, _ = _make_mod(tmp_path, source, filename="bad_events.txt")
    findings = mod.validate(stage="build")
    assert [(f.code, f.severity, f.event_id) for f in findings] == [
        ("invalid_event_id_format", "error", "TSS_ISR_EVT_TERMS")
    ]
    with pytest.raises(ValueError, match="error code"):
        mod.validate(stage="build", suppress=["invalid_event_id_format"])


@pytest.mark.parametrize(
    ("event_id", "namespace"),
    [
        ("tss_isr.1", "tss_isr"),
        ("tss_isr.167", "tss_isr"),
        ("tss_isr_news.24", "tss_isr_news"),
        ("tss_isr.sub.00", "tss_isr.sub"),
    ],
)
def test_valid_namespaced_numeric_event_ids_pass_validation(
    event_id: str, namespace: str
) -> None:
    event = Event(
        id=event_id,
        title=f"{event_id}.t",
        description=f"{event_id}.d",
        options=[EventOption(name=f"{event_id}.a", effect="add_political_power = 1")],
    )
    assert validate_event(event, namespaces=[namespace]) == []


def test_on_action_effect_validation_does_not_trigger_invalid_event_id_format(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    mod.create_on_action("on_startup", effect="set_global_flag = tss_started")
    findings = mod.validate(stage="build")
    assert not [f for f in findings if f.code == "invalid_event_id_format"]
