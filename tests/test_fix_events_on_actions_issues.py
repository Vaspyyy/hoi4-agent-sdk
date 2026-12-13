"""Regression tests for events & on_actions subsystem issues.

Covers issues:
#145, #159, #168, #179, #203, #212, #232, #242, #246, #251, #274, #289,
#290, #296, #298, #306, #336, #338, #348, #349, #373, #386.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hoi4 import AlreadyExistsError, EventOption, EventText, Hoi4Error, Mod, ReadOnlyError
from hoi4.events import load_events_file, serialize_event, serialize_events_file
from hoi4.on_actions import load_on_actions_file, serialize_on_action
from hoi4.syntax import parse


def _write(root: Path, relative: str, text: str, *, encoding: str = "utf-8") -> Path:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding=encoding)
    return target


# ── #145 & #232: ensure_on_action() path identity with sole occurrence ─────────


def test_ensure_on_action_in_another_file_adds_an_occurrence_145(tmp_path: Path) -> None:
    source = (
        "on_actions = {\n"
        "\ton_startup = {\n"
        '\t\teffect = { log = "kept" }\n'
        "\t}\n"
        "}\n"
    )
    existing = _write(tmp_path, "common/on_actions/existing.txt", source)
    mod = Mod(tmp_path)
    target = "common/on_actions/extra.txt"

    mod.ensure_on_action("on_startup", path=target, effect='log = "extra"')

    found = [
        (action.path.relative_to(tmp_path).as_posix(), action.effect)
        for action in mod.get_on_action_occurrences("on_startup")
        if action.path is not None
    ]
    assert found == [
        ("common/on_actions/existing.txt", 'log = "kept"'),
        (target, 'log = "extra"'),
    ]

    mod.save(require_changes=True)
    assert existing.read_text(encoding="utf-8") == source
    extra_text = (tmp_path / target).read_text(encoding="utf-8")
    assert 'log = "extra"' in extra_text
    assert 'log = "kept"' not in extra_text


def test_ensure_on_action_creates_occurrence_in_requested_file_232(tmp_path: Path) -> None:
    source = "on_actions = { on_startup = { events = { old.1 } } }\n"
    original = _write(tmp_path, "common/on_actions/original.txt", source)
    mod = Mod(tmp_path)

    mod.ensure_on_action("on_startup", path="common/on_actions/new.txt", events=["new.1"])
    mod.save(require_changes=True)

    assert original.read_text(encoding="utf-8") == source
    occurrences = Mod(tmp_path).get_on_action_occurrences("on_startup", include_vanilla=False)
    assert {tuple(action.events) for action in occurrences} == {("old.1",), ("new.1",)}


def test_ensure_on_action_updates_matching_path_or_sole_without_path(tmp_path: Path) -> None:
    source = "on_actions = { on_startup = { events = { old.1 } } }\n"
    original = _write(tmp_path, "common/on_actions/original.txt", source)
    mod = Mod(tmp_path)

    mod.ensure_on_action("on_startup", path="common/on_actions/original.txt", events=["same.1"])
    assert len(mod.get_on_action_occurrences("on_startup", include_vanilla=False)) == 1
    assert mod.get_on_action("on_startup").events == ["same.1"]

    mod.ensure_on_action("on_startup", events=["sole.1"])
    assert len(mod.get_on_action_occurrences("on_startup", include_vanilla=False)) == 1
    assert mod.get_on_action("on_startup").path == original


# ── #159 & #242: create_event() validates dotted event namespaces ────────────


@pytest.mark.parametrize("bad_id", ["my-mod.1", "my-ns.1", "2mod.1", "my..mod.1", ".1", "a:b.1"])
def test_create_event_rejects_undeclarable_dotted_namespaces_159_242(
    tmp_path: Path, bad_id: str
) -> None:
    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root)

    with pytest.raises(ValueError, match="Invalid event namespace"):
        mod.create_event(bad_id, title="t", description="d")

    assert mod.list_events() == []
    assert mod.preview() == ""


def test_create_event_allows_non_dotted_and_valid_dotted_ids(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_event("plain_event", title="t", description="d")
    mod.create_event("my_mod.sub.1", title="t2", description="d2")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path)
    undeclared = [
        issue
        for issue in reloaded.validate(stage="build")
        if issue.code == "undeclared_event_namespace"
    ]
    assert undeclared == []


# ── #168 & #373: staged inherited on_actions preserve untouched spans ────────


INHERITED_ON_ACTIONS_168 = """# header comment
on_actions = {
\t# startup hook comment
\ton_startup = {
\t\tevents = { ev.1 } # keep
\t\teffect = { add_political_power = 1 }
\t\tunknown_key = yes
\t}
\ton_monthly = {
\t\teffect = { add_stability = 0.01 }
\t}
}
# trailing comment
"""


def test_editing_one_hook_of_staged_inherited_file_keeps_the_rest_168(tmp_path: Path) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    game_source = _write(game, "common/on_actions/00_game.txt", INHERITED_ON_ACTIONS_168)
    target = mod_root / "common/on_actions/00_game.txt"

    mod = Mod(mod_root, hoi4_install=game)
    mod.load_inherited_content("common/on_actions/00_game.txt")
    mod.update_on_action("on_startup", effect="add_political_power = 2")
    mod.save(require_changes=True)

    assert game_source.read_text(encoding="utf-8") == INHERITED_ON_ACTIONS_168
    assert target.read_text(encoding="utf-8") == INHERITED_ON_ACTIONS_168.replace(
        "add_political_power = 1", "add_political_power = 2"
    )


def test_writing_current_value_of_staged_hook_changes_no_bytes_168(tmp_path: Path) -> None:
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write(game, "common/on_actions/00_game.txt", INHERITED_ON_ACTIONS_168)
    target = mod_root / "common/on_actions/00_game.txt"

    mod = Mod(mod_root, hoi4_install=game)
    mod.load_inherited_content("common/on_actions/00_game.txt")
    current = mod.get_on_action("on_startup")
    mod.update_on_action(
        "on_startup",
        effect=current.effect,
        events=list(current.events),
        random_events=list(current.random_events),
    )
    mod.save()

    assert target.read_text(encoding="utf-8") == INHERITED_ON_ACTIONS_168


def test_load_inherited_on_action_preserves_siblings_and_containers_373(tmp_path: Path) -> None:
    source = """# header comment
on_actions = {
\t# startup hooks
\ton_startup = {
\t\tunknown_flag = yes
\t\teffect = {
\t\t\tlog = "startup"
\t\t}
\t}
\ton_daily = {
\t\trandom_events = {
\t\t\t10 = daily.1 # weighted
\t\t\t90 = 0
\t\t}
\t}
}
on_actions = {
\ton_weekly = { events = { weekly.1 } }
}
"""
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    rel = Path("common/on_actions/hooks.txt")
    _write(game, str(rel), source)

    mod = Mod(mod_root, hoi4_install=game)
    mod.load_inherited_content(rel)
    mod.update_on_action("on_daily", effect="add_political_power = 1")
    mod.save(require_changes=True)

    expected = source.replace(
        "\t\t\t90 = 0\n\t\t}\n",
        "\t\t\t90 = 0\n\t\t}\n\t\teffect = {\n\t\t\tadd_political_power = 1\n\t\t}\n",
    )
    assert (mod_root / rel).read_text(encoding="utf-8") == expected


def test_moving_loaded_on_action_preserves_relative_indent_and_leaves_target_spans(
    tmp_path: Path,
) -> None:
    src = (
        "on_actions = {\n"
        "\ton_startup = {\n"
        "\t\teffect = {\n"
        "\t\t\tif = {\n"
        "\t\t\t\tlimit = { tag = GER }\n"
        "\t\t\t\tadd_political_power = 1\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )
    dst = "on_actions = {\n\ton_startup = {\n\t\teffect = { log = \"dst\" }\n\t}\n}\n"
    _write(tmp_path, "common/on_actions/a.txt", src)
    _write(tmp_path, "common/on_actions/b.txt", dst)

    mod = Mod(tmp_path)
    mod.update_on_action(
        "on_startup",
        source_path="common/on_actions/a.txt",
        path="common/on_actions/b.txt",
    )
    mod.save(require_changes=True)

    reloaded = load_on_actions_file(tmp_path / "common/on_actions/b.txt")
    assert len(reloaded) == 2
    assert reloaded[0].effect == 'log = "dst"'
    assert "add_political_power = 1" in reloaded[1].effect


# ── #179 & #246: moving an event into another namespace's file ───────────────


def test_moving_event_to_another_namespace_file_is_refused_cleanly_179(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_event("alpha.1")
    mod.create_event("beta.1")
    mod.save()

    mod = Mod(tmp_path)
    with pytest.raises((Hoi4Error, ValueError), match="namespace"):
        mod.update_event("beta.1", path="events/alpha_events.txt")
    assert mod.preview() == ""

    alpha_text = (tmp_path / "events/alpha_events.txt").read_text(encoding="utf-8")
    assert "add_namespace = alpha" in alpha_text


def test_moving_event_into_earlier_loaded_file_preserves_target_namespace_246(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "descriptor.mod", 'name = "test"\n')
    _write(
        tmp_path,
        "events/abc_events.txt",
        "add_namespace = abc\n"
        "country_event = {\n"
        "\tid = abc.1\n"
        "\ttitle = abc.1.t\n"
        "\tdesc = abc.1.d\n"
        "\toption = { name = ok }\n"
        "}\n",
    )
    _write(
        tmp_path,
        "events/aaa_events.txt",
        "# target header\n"
        "add_namespace = other\n"
        "country_event = {\n"
        "\tid = other.1\n"
        "\ttitle = other.1.t\n"
        "\tdesc = other.1.d\n"
        "\toption = { name = ok }\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    assert not [i for i in mod.validate() if i.code == "undeclared_event_namespace"]

    with pytest.raises(ValueError, match="namespace"):
        mod.update_event("abc.1", path="events/aaa_events.txt")
    assert mod.preview() == ""

    reloaded = Mod(tmp_path)
    assert "other.1" in reloaded.list_events()
    assert reloaded.get_event("other.1").title == "other.1.t"
    assert not [i for i in reloaded.validate() if i.code == "undeclared_event_namespace"]


def test_moving_event_within_same_namespace_still_succeeds(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_event("alpha.1")
    mod.create_event("alpha.2")
    mod.update_event("alpha.2", path="events/alpha_extra.txt")
    mod.save(require_changes=True)

    mod = Mod(tmp_path)
    mod.update_event("alpha.2", path="events/alpha_events.txt")
    mod.save(require_changes=True)
    reloaded = Mod(tmp_path)
    assert sorted(reloaded.list_events()) == ["alpha.1", "alpha.2"]
    assert not [i for i in reloaded.validate() if i.code == "undeclared_event_namespace"]


# ── #203: add_event_option() must not alias mutable EventOption across events


def test_editing_appended_option_does_not_change_source_event_203(tmp_path: Path) -> None:
    events_source = """add_namespace = ABC

country_event = {
    id = ABC.1
    option = {
        name = ABC.1.a
        add_stability = 0.05
    }
}

country_event = {
    id = ABC.2
    option = {
        name = ABC.2.a
        add_stability = 0.05
    }
}
"""
    path = _write(tmp_path, "events/ABC_events.txt", events_source)
    mod = Mod(tmp_path)

    source_option = mod.get_event("ABC.1").options[0]
    added = mod.add_event_option("ABC.2", source_option)
    assert added is not mod.get_event("ABC.1").options[0]

    mod.update_event_option("ABC.2", 1, name="ABC.2.b", effect="add_stability = 0.2")
    mod.save(require_changes=True)

    events = {event.id: event for event in load_events_file(path)[1]}
    assert [option.name for option in events["ABC.2"].options] == ["ABC.2.a", "ABC.2.b"]
    assert events["ABC.2"].options[1].effect == "add_stability = 0.2"
    assert [option.name for option in events["ABC.1"].options] == ["ABC.1.a"]
    assert events["ABC.1"].options[0].effect == "add_stability = 0.05"


# ── #212: event localization keys compared as text, not Decimal ──────────────


def test_event_text_key_change_between_decimal_equal_keys_212(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "events/test.txt",
        "add_namespace = test\n"
        "country_event = {\n"
        "\tid = test.1\n"
        "\ttitle = inf\n"
        "\tdesc = { text = 001 }\n"
        "\tdesc = { text = inf trigger = { tag = GER } }\n"
        "\tpicture = inf\n"
        "\toption = { name = inf }\n"
        "}\n",
    )
    mod = Mod(tmp_path)
    mod.update_event(
        "test.1",
        title="Infinity",
        description="1",
        conditional_descriptions=[EventText("Infinity", "tag = GER")],
        picture="Infinity",
    )
    mod.update_event_option("test.1", 0, name="Infinity")
    mod.save(require_changes=True)

    reloaded = Mod(tmp_path).get_event("test.1")
    assert reloaded.title == "Infinity"
    assert reloaded.description == "1"
    assert reloaded.conditional_descriptions == [EventText("Infinity", "tag = GER")]
    assert reloaded.picture == "Infinity"
    assert reloaded.options[0].name == "Infinity"


# ── #251: on-action list edits preserve separate comment-only list blocks ────


@pytest.mark.parametrize(
    ("field", "existing", "updated"),
    [
        ("events", "a.1", ["a.1", "b.1"]),
        ("random_events", "10 = a.1", ["10", "a.1", "20", "b.1"]),
    ],
)
def test_adding_event_preserves_other_comment_only_list_block_251(
    tmp_path: Path, field: str, existing: str, updated: list[str]
) -> None:
    source = (
        "on_actions = {\n"
        "\ton_startup = {\n"
        f"\t\t{field} = {{ {existing} }}\n"
        f"\t\t{field} = {{\n"
        "\t\t\t# Reserved for future events.\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )
    path = _write(tmp_path, "common/on_actions/hooks.txt", source)
    mod = Mod(tmp_path)
    mod.update_on_action("on_startup", **{field: updated})
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert f"{field} = {{\n\t\t\t# Reserved for future events.\n\t\t}}" in saved
    assert getattr(Mod(tmp_path).get_on_action("on_startup"), field) == updated


def test_replacing_all_entries_preserves_leading_comment_only_list_block_251(
    tmp_path: Path,
) -> None:
    source = (
        "on_actions = {\n"
        "\ton_startup = {\n"
        "\t\tevents = {\n"
        "\t\t\t# Reserved leading slot.\n"
        "\t\t}\n"
        "\t\tevents = { a.1 }\n"
        "\t}\n"
        "}\n"
    )
    path = _write(tmp_path, "common/on_actions/hooks.txt", source)
    mod = Mod(tmp_path)
    mod.update_on_action("on_startup", events=["z.9"])
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert "events = {\n\t\t\t# Reserved leading slot.\n\t\t}" in saved
    assert Mod(tmp_path).get_on_action("on_startup").events == ["z.9"]


# ── #274: case-insensitive event namespace lookup & collision checks ─────────


def test_get_event_matches_namespace_without_case_274(tmp_path: Path) -> None:
    game = tmp_path / "game"
    _write(
        game,
        "events/ssb.txt",
        "add_namespace = PER_ssb_events\n"
        "country_event = {\n"
        "\tid = PER_SSB_events.8\n"
        "\ttitle = PER_SSB_events.8.t\n"
        "\tdesc = PER_SSB_events.8.d\n"
        "}\n",
    )
    mod_folder = tmp_path / "mod"
    mod_folder.mkdir()
    mod = Mod(mod_folder, hoi4_install=game)

    event = mod.get_event("PER_ssb_events.8")
    assert event.id == "PER_SSB_events.8"

    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.update_event("PER_ssb_events.8", title="edited")
    with pytest.raises(ReadOnlyError, match="load_inherited_content"):
        mod.ensure_event("PER_ssb_events.8", title="edited")


def test_mod_event_lookup_create_and_edit_match_namespace_case_insensitively_274(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "events/one.txt",
        "add_namespace = Mine\n"
        "country_event = {\n"
        "\tid = Mine.7\n"
        "\ttitle = t\n"
        "\tdesc = d\n"
        "\toption = { name = a }\n"
        "}\n",
    )
    mod = Mod(tmp_path)

    assert mod.get_event("mine.7", include_vanilla=False).id == "Mine.7"
    with pytest.raises(AlreadyExistsError):
        mod.create_event("mine.7", title="t", description="d")
    assert mod.list_events() == ["Mine.7"]

    updated = mod.ensure_event("mine.7", title="updated.t")
    assert updated.id == "Mine.7"
    assert updated.title == "updated.t"

    mod.update_event_option("mine.7", 0, effect="add_political_power = 5")
    mod.save(require_changes=True)
    reloaded = Mod(tmp_path)
    assert reloaded.get_event("mine.7").title == "updated.t"
    assert reloaded.get_event("mine.7").options[0].effect == "add_political_power = 5"


# ── #289: event type changes and moves preserve nested indentation ───────────


EVENT_INDENT_SOURCE = """add_namespace = tst

country_event = {
\tid = tst.1
\ttitle = tst.1.t
\tdesc = tst.1.d
\tis_triggered_only = yes

\toption = {
\t\tname = tst.1.a
\t\tif = {
\t\t\tlimit = { tag = GER }
\t\t\tadd_political_power = 10
\t\t}
\t}
}
"""


def _assert_nested_indentation_preserved(text: str) -> None:
    lines = text.splitlines()
    assert "\toption = {" in lines
    assert "\t\tname = tst.1.a" in lines
    assert "\t\tif = {" in lines
    assert "\t\t\tlimit = { tag = GER }" in lines
    assert "\t\t\tadd_political_power = 10" in lines
    assert "\t\t}" in lines
    assert "\t}" in lines


def test_serialize_event_preserves_nested_indentation_289(tmp_path: Path) -> None:
    path = _write(tmp_path, "events/a.txt", EVENT_INDENT_SOURCE)
    _, events = load_events_file(path)

    _assert_nested_indentation_preserved(serialize_event(events[0]))


def test_update_event_type_preserves_nested_indentation_289(tmp_path: Path) -> None:
    _write(tmp_path, "descriptor.mod", 'name = "test"\n')
    path = _write(tmp_path, "events/a.txt", EVENT_INDENT_SOURCE)

    mod = Mod(tmp_path)
    mod.update_event("tst.1", event_type="news_event")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert saved.startswith("add_namespace = tst\n\nnews_event = {\n")
    _assert_nested_indentation_preserved(saved)


def test_moving_event_path_preserves_nested_indentation_289(tmp_path: Path) -> None:
    _write(tmp_path, "descriptor.mod", 'name = "test"\n')
    _write(tmp_path, "events/a.txt", EVENT_INDENT_SOURCE)

    mod = Mod(tmp_path)
    mod.update_event("tst.1", path="events/b.txt")
    mod.save(require_changes=True)

    saved = (tmp_path / "events/b.txt").read_text(encoding="utf-8")
    _assert_nested_indentation_preserved(saved)


# ── #296: create_event() avoids shadowing inherited event namespace file ─────


def test_new_event_namespace_file_keeps_inherited_events_296(tmp_path: Path) -> None:
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "events/stability_events.txt",
        "add_namespace = stability\n"
        "country_event = {\n"
        "\tid = stability.1\n"
        "\ttitle = stability.1.t\n"
        "\tdesc = stability.1.d\n"
        "\toption = { name = stability.1.a }\n"
        "}\n"
        "country_event = {\n"
        "\tid = stability.2\n"
        "\ttitle = stability.2.t\n"
        "\tdesc = stability.2.d\n"
        "\toption = { name = stability.2.a }\n"
        "}\n",
        encoding="utf-8-sig",
    )
    mod = Mod(root, hoi4_install=game)
    assert mod.get_event("stability.1").title == "stability.1.t"

    mod.create_event("stability.999", title="mine.t", description="mine.d")

    assert mod.get_event("stability.1", default=None) is not None
    assert mod.get_event("stability.2", default=None) is not None
    assert mod.get_event("stability.999", default=None) is not None

    mod.save(require_changes=True)
    assert not (root / "events/stability_events.txt").exists()
    reloaded = Mod(root, hoi4_install=game)
    assert reloaded.get_event("stability.1", default=None) is not None
    assert reloaded.get_event("stability.2", default=None) is not None
    assert reloaded.get_event("stability.999", default=None) is not None


# ── #298: set_event_namespace() declares the event ID's namespace ────────────


def test_moved_event_file_declares_namespace_of_its_id_298(tmp_path: Path) -> None:
    mod = Mod(tmp_path)
    mod.create_event("my_mod.2", title="Title", description="Desc")

    mod.set_event_namespace("my_mod.2", "other.topic")
    mod.save(require_changes=True)

    target = tmp_path / "events" / "other.topic_events.txt"
    assert target.is_file()
    text = target.read_text(encoding="utf-8")
    assert "add_namespace = my_mod\n" in text

    reloaded = Mod(tmp_path)
    errors = [
        issue
        for issue in reloaded.validate(stage="build")
        if issue.code == "undeclared_event_namespace" and "my_mod.2" in issue.message
    ]
    assert errors == []


# ── #306: invalid/case-variant event block types are loaded and validated ────


def test_unknown_event_type_block_is_reported_and_repairable_306(tmp_path: Path) -> None:
    source = """add_namespace = probe

character_event = {
\tid = probe.1
\ttitle = probe.1.t
\tdesc = probe.1.d
\toption = {
\t\tname = probe.1.a
\t}
}
"""
    path = _write(tmp_path, "events/probe.txt", source)
    mod = Mod(tmp_path)

    assert mod.list_events() == ["probe.1"]
    issues = [issue for issue in mod.validate() if issue.code == "invalid_event_type"]
    assert [(issue.severity, issue.event_id) for issue in issues] == [("error", "probe.1")]

    # Repairing the type replaces the original block instead of appending a duplicate.
    mod.update_event("probe.1", event_type="country_event")
    mod.save(require_changes=True)
    reloaded = Mod(tmp_path)
    assert reloaded.get_event("probe.1").event_type == "country_event"
    assert "character_event" not in path.read_text(encoding="utf-8")


def test_event_block_with_another_keyword_case_is_not_silently_ignored_306(
    tmp_path: Path,
) -> None:
    source = """add_namespace = probe

Country_Event = {
\tid = probe.1
\ttitle = probe.1.t
\tdesc = probe.1.d
\toption = {
\t\tname = probe.1.a
\t}
}
"""
    path = _write(tmp_path, "events/probe.txt", source)
    mod = Mod(tmp_path)

    event = mod.get_event("probe.1", default=None)
    reported = any(
        issue.code in {"invalid_event_type", "unknown_event_type"}
        for issue in mod.validate()
    )
    assert event is not None and reported

    # Unchanged input serializes byte-for-byte identically.
    ns, events = load_events_file(path)
    assert serialize_events_file(ns, events, source) == source


# ── #336: Unicode line separators stay inside comments ───────────────────────


@pytest.mark.parametrize("sep", ["\u2028", "\u2029"])
def test_created_on_action_keeps_unicode_separator_inside_comment_336(
    tmp_path: Path, sep: str
) -> None:
    effect = f"log = yes # note{sep}add_political_power = 100"
    mod = Mod(tmp_path)
    mod.create_on_action("on_startup", effect=effect)
    mod.save(require_changes=True)

    saved = (tmp_path / "common/on_actions/mod_on_actions.txt").read_text(encoding="utf-8")
    root = parse(saved).root
    on_actions_block = root.block("on_actions")
    assert on_actions_block is not None
    hook = on_actions_block.block("on_startup")
    assert hook is not None
    effect_block = hook.block("effect")
    assert effect_block is not None
    assert effect_block.scalar("add_political_power") is None
    assert effect in saved


def test_created_event_keeps_unicode_separator_inside_comment_336(tmp_path: Path) -> None:
    effect = "log = yes # note\u2028add_political_power = 100"
    mod = Mod(tmp_path)
    mod.create_event(
        "uni.1",
        immediate=effect,
        options=[EventOption(name="uni.1.a", effect=effect)],
    )
    mod.save(require_changes=True)

    saved = (tmp_path / "events/uni_events.txt").read_text(encoding="utf-8")
    event_block = parse(saved).root.block("country_event")
    assert event_block is not None
    immediate_block = event_block.block("immediate")
    assert immediate_block is not None
    assert immediate_block.scalar("add_political_power") is None
    option_block = event_block.block("option")
    assert option_block is not None
    assert option_block.scalar("add_political_power") is None


# ── #348: event option original_recipient_only argument survives edits ───────


def test_option_original_recipient_only_argument_survives_effect_edit_348(
    tmp_path: Path,
) -> None:
    source = """add_namespace = source
country_event = {
    id = source.1
    option = {
        name = source.a
        original_recipient_only = yes
        add_political_power = 1
    }
}
"""
    path = _write(tmp_path, "events/source.txt", source)

    loaded_option = load_events_file(path)[1][0].options[0]
    assert loaded_option.effect == "add_political_power = 1"

    mod = Mod(tmp_path)
    mod.update_event_option("source.1", 0, effect="add_political_power = 2")
    mod.save(require_changes=True)

    saved = path.read_text(encoding="utf-8")
    assert saved == source.replace("add_political_power = 1", "add_political_power = 2")

    reloaded_option = load_events_file(path)[1][0].options[0]
    assert reloaded_option.effect == "add_political_power = 2"
    assert "original_recipient_only" not in reloaded_option.effect


# ── #349: empty conditional event text triggers keep conditional identity ────


@pytest.mark.parametrize("mode", ["create", "update"])
def test_empty_conditional_trigger_does_not_replace_plain_fallback_349(
    tmp_path: Path, mode: str
) -> None:
    mod = Mod(tmp_path)
    if mode == "create":
        mod.create_event(
            "example.1",
            title="example.fallback",
            description="example.desc_fallback",
            conditional_titles=[EventText("example.alternative")],
            conditional_descriptions=[EventText("example.desc_alt")],
            options=[
                EventOption(
                    name="example.opt_fallback",
                    conditional_names=[EventText("example.opt_alt")],
                )
            ],
        )
    else:
        mod.create_event(
            "example.1",
            title="example.fallback",
            description="example.desc_fallback",
            conditional_titles=[EventText("example.alternative", "tag = GER")],
            conditional_descriptions=[EventText("example.desc_alt", "tag = GER")],
            options=[
                EventOption(
                    name="example.opt_fallback",
                    conditional_names=[EventText("example.opt_alt", "tag = GER")],
                )
            ],
        )
        mod.save(require_changes=True)
        mod.update_event(
            "example.1",
            conditional_titles=[EventText("example.alternative", "")],
            conditional_descriptions=[EventText("example.desc_alt", "")],
        )
        mod.update_event_option(
            "example.1",
            0,
            conditional_names=[EventText("example.opt_alt", "")],
        )

    mod.save(require_changes=True)
    event = Mod(tmp_path).get_event("example.1")
    assert event.title == "example.fallback"
    assert event.conditional_titles == [EventText("example.alternative", "")]
    assert event.description == "example.desc_fallback"
    assert event.conditional_descriptions == [EventText("example.desc_alt", "")]
    assert event.options[0].name == "example.opt_fallback"
    assert event.options[0].conditional_names == [EventText("example.opt_alt", "")]


# ── #386: removing a conditional event text deletes that entry's block ───────


CONDITIONAL_REMOVAL_SOURCE = """add_namespace = probe

country_event = {
\tid = probe.1
\ttitle = probe.1.t
\ttitle = {
\t\t# when GER
\t\ttext = probe.1.t.ger
\t\ttrigger = { tag = GER }
\t}
\ttitle = {
\t\t# when SOV
\t\ttext = probe.1.t.sov
\t\ttrigger = { tag = SOV }
\t\tfuture_key = keep_me
\t}
\ttitle = {
\t\t# when USA
\t\ttext = probe.1.t.usa
\t\ttrigger = { tag = USA }
\t\tother_future_key = keep_me_too
\t}
}
"""


def test_removing_middle_conditional_title_deletes_that_entries_block_386(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, "events/probe_events.txt", CONDITIONAL_REMOVAL_SOURCE)
    mod = Mod(tmp_path)

    entries = list(mod.get_event("probe.1").conditional_titles)
    mod.update_event("probe.1", conditional_titles=[entries[0], entries[2]])
    mod.save(require_changes=True)

    text = path.read_text(encoding="utf-8")
    assert [entry.text for entry in mod.get_event("probe.1").conditional_titles] == [
        "probe.1.t.ger",
        "probe.1.t.usa",
    ]
    assert "probe.1.t.sov" not in text
    assert "# when SOV" not in text
    assert "\t\tfuture_key = keep_me\n" not in text
    assert "# when USA" in text
    assert "other_future_key = keep_me_too" in text
    expected = CONDITIONAL_REMOVAL_SOURCE.replace(
        "\ttitle = {\n"
        "\t\t# when SOV\n"
        "\t\ttext = probe.1.t.sov\n"
        "\t\ttrigger = { tag = SOV }\n"
        "\t\tfuture_key = keep_me\n"
        "\t}\n",
        "",
    )
    assert text == expected
    usa_index = text.index("probe.1.t.usa")
    assert text.rindex("# when USA", 0, usa_index) > text.rindex("# when GER", 0, usa_index)


def test_reordering_and_inserting_conditional_titles_keeps_entry_metadata_386(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, "events/probe_events.txt", CONDITIONAL_REMOVAL_SOURCE)
    mod = Mod(tmp_path)

    entries = list(mod.get_event("probe.1").conditional_titles)
    # Remove SOV, reorder USA before GER, and insert a new FRA alternative in between.
    mod.update_event(
        "probe.1",
        conditional_titles=[entries[2], EventText("probe.1.t.fra", "tag = FRA"), entries[0]],
    )
    mod.save(require_changes=True)

    text = path.read_text(encoding="utf-8")
    reloaded = Mod(tmp_path).get_event("probe.1")
    assert [entry.text for entry in reloaded.conditional_titles] == [
        "probe.1.t.usa",
        "probe.1.t.fra",
        "probe.1.t.ger",
    ]
    assert "# when SOV" not in text
    assert "\t\tfuture_key = keep_me\n" not in text
    assert "# when USA" in text
    assert "other_future_key = keep_me_too" in text
    assert "# when GER" in text
    assert text.index("# when USA") < text.index("probe.1.t.fra") < text.index("# when GER")


# ── #290: on_action serialization and file moves keep single-level indent ────


def test_moving_and_serializing_on_action_preserves_single_level_indentation_290(
    tmp_path: Path,
) -> None:
    src = (
        "on_actions = {\n"
        "\ton_startup = {\n"
        "\t\teffect = {\n"
        "\t\t\tGER = {\n"
        "\t\t\t\tadd_political_power = 10\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "}\n"
    )
    a_path = _write(tmp_path, "common/on_actions/a.txt", src)

    direct_lines = serialize_on_action(load_on_actions_file(a_path)[0]).splitlines()
    assert direct_lines == [
        "\ton_startup = {",
        "\t\teffect = {",
        "\t\t\tGER = {",
        "\t\t\t\tadd_political_power = 10",
        "\t\t\t}",
        "\t\t}",
        "\t}",
    ]

    # Moving to a new file.
    mod = Mod(tmp_path)
    mod.update_on_action("on_startup", path="common/on_actions/b.txt")
    mod.save(require_changes=True)
    moved_lines = (tmp_path / "common/on_actions/b.txt").read_text(encoding="utf-8").splitlines()
    assert "\t\teffect = {" in moved_lines
    assert "\t\t\tGER = {" in moved_lines
    assert "\t\t\t\tadd_political_power = 10" in moved_lines
    assert all(line == line.rstrip(" \t") for line in moved_lines)

    # Moving + adding events into an existing file must not double-indent.
    _write(
        tmp_path,
        "common/on_actions/c.txt",
        'on_actions = {\n\ton_daily = {\n\t\teffect = { log = "dst" }\n\t}\n}\n',
    )
    mod2 = Mod(tmp_path)
    mod2.update_on_action("on_startup", events=["my.1"], path="common/on_actions/c.txt")
    mod2.save(require_changes=True)
    appended_lines = (tmp_path / "common/on_actions/c.txt").read_text(encoding="utf-8").splitlines()
    assert "\ton_startup = {" in appended_lines
    assert "\t\teffect = {" in appended_lines
    assert "\t\t\tGER = {" in appended_lines
    assert "\t\t\t\tadd_political_power = 10" in appended_lines
    assert "\t\tevents = {" in appended_lines
    assert "\t\t\tmy.1" in appended_lines
    assert all(line == line.rstrip(" \t") for line in appended_lines)


# ── #338: event and on_action creators/ensure_* reject None on non-nullable fields ──


@pytest.mark.parametrize(
    ("method", "field", "call"),
    [
        (
            "create_event",
            "picture",
            lambda mod: mod.create_event("zz.10", picture=None),  # type: ignore[arg-type]
        ),
        (
            "create_event",
            "event_type",
            lambda mod: mod.create_event("zz.11", event_type=None),  # type: ignore[arg-type]
        ),
        (
            "create_event",
            "title",
            lambda mod: mod.create_event("zz.12", title=None),  # type: ignore[arg-type]
        ),
        (
            "create_event",
            "trigger",
            lambda mod: mod.create_event("zz.13", trigger=None),  # type: ignore[arg-type]
        ),
        (
            "create_event",
            "is_triggered_only",
            lambda mod: mod.create_event("zz.14", is_triggered_only=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_event",
            "picture",
            lambda mod: mod.ensure_event("zz.15", picture=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_event",
            "event_type",
            lambda mod: mod.ensure_event("zz.16", event_type=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_event",
            "description",
            lambda mod: mod.ensure_event("zz.17", description=None),  # type: ignore[arg-type]
        ),
        (
            "create_on_action",
            "effect",
            lambda mod: mod.create_on_action("on_zz_10", effect=None),  # type: ignore[arg-type]
        ),
        (
            "ensure_on_action",
            "effect",
            lambda mod: mod.ensure_on_action("on_zz_11", effect=None),  # type: ignore[arg-type]
        ),
    ],
)
def test_event_and_on_action_creators_reject_none_before_mutation_338(
    tmp_path: Path, method: str, field: str, call
) -> None:
    mod = Mod(tmp_path)
    with pytest.raises(TypeError, match=rf"{method}\(\): {field} cannot be None"):
        call(mod)
    assert mod.preview() == ""
    assert mod.list_events() == []
    assert mod.list_on_actions() == []


def test_event_and_on_action_creators_allow_nullable_and_unset_defaults_338(
    tmp_path: Path,
) -> None:
    mod = Mod(tmp_path)
    ev = mod.ensure_event(
        "zz.20",
        fire_only_once=None,
        options=None,  # type: ignore[arg-type]
        conditional_titles=None,  # type: ignore[arg-type]
        conditional_descriptions=None,  # type: ignore[arg-type]
    )
    assert ev.fire_only_once is None
    assert len(ev.options) == 1
    oa = mod.ensure_on_action(
        "on_zz_ok",
        events=None,  # type: ignore[arg-type]
        random_events=None,  # type: ignore[arg-type]
        path=None,  # type: ignore[arg-type]
    )
    assert oa.events == []
    assert oa.random_events == []
    mod.save(require_changes=True)
