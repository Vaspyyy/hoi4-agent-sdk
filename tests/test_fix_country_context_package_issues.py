"""Regression tests for country context and country package validation issues.

Covers issues:
- #126, #195, #345: inherited recruited characters in validate_country_package()
- #127, #213: shadowed/replaced states, ideas, and focus trees in get_country_context()
- #199, #291, #371: state owner/core spelling and pending edits in get_country_context()
- #200, #347: <TAG>_ideas.txt, redirected, and case-insensitive idea files in get_country_context()
- #342: vanilla localisation in get_country_context() without base_mod_paths
- #400: direct portrait texture paths in validate_country_package()
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hoi4 import (
    AdvisorRole,
    Character,
    CharacterPortrait,
    Focus,
    Mod,
    NotFoundError,
)


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_country_files(
    root: Path,
    tag: str,
    name: str,
    *,
    definition_name: str | None = None,
    capital: int = 1,
    history_extra: str = "",
) -> None:
    def_stem = definition_name or tag
    _write(
        root,
        f"common/country_tags/{tag.lower()}_tags.txt",
        f'{tag} = "countries/{def_stem}.txt"\n',
    )
    _write(
        root,
        f"common/countries/{def_stem}.txt",
        "graphical_culture = western_european_gfx\n"
        "graphical_culture_2d = western_european_2d\n"
        "color = { 10 20 30 }\n",
    )
    _write(
        root,
        f"history/countries/{tag} - {name}.txt",
        f"capital = {capital}\n"
        "set_politics = {\n\truling_party = democratic\n\telections_allowed = no\n}\n"
        "set_popularities = {\n\tdemocratic = 100\n}\n"
        f"{history_extra}",
    )


def _write_state(
    root: Path,
    state_id: int,
    *,
    filename: str | None = None,
    owner: str | None = None,
    cores: tuple[str, ...] = (),
    manpower: int = 1000,
    provinces: tuple[int, ...] = (1,),
    history_body: str | None = None,
) -> Path:
    if history_body is None:
        lines: list[str] = []
        if owner:
            lines.append(f"\t\towner = {owner}")
        for core in cores:
            lines.append(f"\t\tadd_core_of = {core}")
        history_body = "\n".join(lines)
    rel = filename or f"history/states/{state_id}-State.txt"
    prov_text = " ".join(str(p) for p in provinces)
    return _write(
        root,
        rel,
        "state = {\n"
        f"\tid = {state_id}\n"
        f'\tname = "STATE_{state_id}"\n'
        f"\tmanpower = {manpower}\n"
        "\tstate_category = city\n"
        f"\tprovinces = {{ {prov_text} }}\n"
        "\thistory = {\n"
        f"{history_body}\n"
        "\t}\n"
        "}\n",
    )


# ── #126, #195, #345: Inherited recruited characters ──────────────────────


def test_validate_country_package_recognizes_inherited_roster(tmp_path: Path) -> None:
    """Issue #126: inherited recruited leader, advisors, and commanders count."""
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    _write_country_files(
        game,
        "POL",
        "Poland",
        definition_name="Poland",
        capital=10,
        history_extra=(
            "recruit_character = POL_ignacy_moscicki\n"
            "recruit_character = POL_eugeniusz_kwiatkowski\n"
            "recruit_character = POL_jozef_beck\n"
            "recruit_character = POL_edward_rydz_smigly\n"
            "recruit_character = POL_wladyslaw_sikorski\n"
        ),
    )
    _write(
        game,
        "common/characters/POL.txt",
        """characters = {
    POL_ignacy_moscicki = {
        name = "Ignacy Moscicki"
        portraits = { civilian = { large = "GFX_portrait_pol_moscicki" } }
        country_leader = { ideology = liberalism }
    }
    POL_eugeniusz_kwiatkowski = {
        name = "Eugeniusz Kwiatkowski"
        portraits = { civilian = { small = "GFX_idea_pol_kwiatkowski" } }
        advisor = { slot = political_advisor idea_token = POL_eugeniusz_kwiatkowski }
    }
    POL_jozef_beck = {
        name = "Jozef Beck"
        portraits = { civilian = { small = "GFX_idea_pol_beck" } }
        advisor = { slot = political_advisor idea_token = POL_jozef_beck }
    }
    POL_edward_rydz_smigly = {
        name = "Edward Rydz-Smigly"
        portraits = { army = { large = "GFX_portrait_pol_rydz" small = "GFX_idea_pol_rydz" } }
        field_marshal = { skill = 3 }
    }
    POL_wladyslaw_sikorski = {
        name = "Wladyslaw Sikorski"
        portraits = { army = { large = "GFX_portrait_pol_sikorski" small = "GFX_idea_pol_sikorski" } }
        corps_commander = { skill = 3 }
    }
}
""",
    )
    _write_state(game, 10, owner="POL", cores=("POL",), provinces=(1, 2))

    mod = Mod(mod_root, hoi4_install=game)
    assert "POL_ignacy_moscicki" in mod.list_characters(include_vanilla=True)
    assert mod.get_character("POL_ignacy_moscicki").name == "Ignacy Moscicki"
    assert not [issue for issue in mod.validate() if issue.severity == "error"]

    report = mod.validate_country_package("POL", check_geography=False)
    codes = {finding.code for finding in report.findings}
    assert "undefined_recruited_character" not in codes
    assert "missing_country_leader" not in codes
    assert "insufficient_political_advisors" not in codes
    assert "insufficient_military_commanders" not in codes
    assert report.advisor_count == 2
    assert report.commander_count == 2
    assert report.character_count == 5


def test_created_country_recruiting_inherited_characters_passes_existence_and_roles(
    tmp_path: Path,
) -> None:
    """Issues #126 (proof 2) & #195: mod country recruiting game characters."""
    game = tmp_path / "game"
    _write_country_files(game, "OLD", "Old", definition_name="Old", capital=1)
    _write(
        game,
        "common/characters/OLD_characters.txt",
        "characters = {\n"
        '\tOLD_hero = {\n\t\tname = "Old Hero"\n\t\tcountry_leader = { ideology = despotism }\n\t}\n'
        "}\n",
    )
    _write(
        game,
        "common/characters/SOV.txt",
        "characters = {\n"
        '\tSOV_zhukov = { name = "Georgy Zhukov" field_marshal = { skill = 4 } }\n'
        "}\n",
    )
    _write_state(game, 1, owner="OLD", cores=("OLD",))

    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    mod = Mod(mod_root, hoi4_install=game)

    mod.create_country("ABC", "Abc", capital=1)
    mod.update_country("ABC", recruited_characters=["OLD_hero", "SOV_zhukov"])

    report = mod.validate_country_package("ABC", check_geography=False)
    codes = {finding.code for finding in report.findings}
    assert "undefined_recruited_character" not in codes
    assert "missing_country_leader" not in codes
    assert report.commander_count == 1
    assert "undefined_recruited_character" not in {issue.code for issue in mod.validate()}


def test_package_validation_resolves_base_mod_characters_and_respects_hiding(
    tmp_path: Path,
) -> None:
    """Issues #126/#345: base mod characters resolve unless hidden by replace_path or override."""
    game = tmp_path / "game"
    base = tmp_path / "base"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    _write_country_files(
        game,
        "GER",
        "Germany",
        definition_name="Germany",
        capital=1,
        history_extra="recruit_character = GER_leader\n",
    )
    _write(
        game,
        "common/characters/GER.txt",
        "characters = {\n"
        '\tGER_leader = { name = "Old Leader" country_leader = { ideology = fascism } }\n'
        "}\n",
    )
    _write_state(game, 1, owner="GER", cores=("GER",))
    for size in ("", "medium/", "small/"):
        _write(game, f"gfx/flags/{size}GER.tga", "x")

    _write(base, "descriptor.mod", 'name = "Base"\n')
    _write(
        base,
        "common/characters/BAS.txt",
        "characters = {\n"
        '\tBAS_leader = { name = "Base Leader" country_leader = { ideology = liberalism } }\n'
        "}\n",
    )

    mod = Mod(mod_root, hoi4_install=game, base_mod_paths=[base])
    ger_codes = {
        f.code for f in mod.validate_country_package("GER", check_geography=False).findings
    }
    assert "undefined_recruited_character" not in ger_codes
    assert "missing_country_leader" not in ger_codes

    mod.create_country("TST", "Testland", capital=1)
    mod.update_country("TST", recruited_characters=["BAS_leader"])
    tst_codes = {
        f.code for f in mod.validate_country_package("TST", check_geography=False).findings
    }
    assert "undefined_recruited_character" not in tst_codes
    assert "missing_country_leader" not in tst_codes

    # Replacing common/characters hides inherited characters so recruitment fails again.
    _write(mod_root, "descriptor.mod", 'name = "Mod"\nreplace_path = "common/characters"\n')
    reloaded = Mod(mod_root, hoi4_install=game, base_mod_paths=[base])
    hidden_codes = {
        f.code for f in reloaded.validate_country_package("GER", check_geography=False).findings
    }
    assert "undefined_recruited_character" in hidden_codes
    assert "missing_country_leader" in hidden_codes


# ── #400: Direct portrait texture paths ───────────────────────────────────


def _make_portrait_mod(tmp_path: Path) -> Mod:
    game = tmp_path / "game"
    _write_country_files(game, "ZAA", "Zland", definition_name="Zland", capital=1)
    _write_state(game, 1, owner="ZAA", cores=("ZAA",))
    _write(game, "gfx/leaders/ZAA/face.dds", "DDS ")
    _write(game, "gfx/interface/ideas/zaa_small.dds", "DDS ")
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    return Mod(mod_root, hoi4_install=game)


def test_texture_path_portraits_need_no_sprite_declaration(tmp_path: Path) -> None:
    """Issue #400: direct texture paths validate via texture existence, not interface/*.gfx."""
    mod = _make_portrait_mod(tmp_path)
    _write(mod.mod_root, "gfx/leaders/ZAA/mod_face.tga", "TGA ")

    mod.create_character(
        "ZAA",
        Character(
            id="ZAA_person",
            country_tag="ZAA",
            name="Person",
            portraits=[
                CharacterPortrait(
                    channel="civilian",
                    large="gfx/leaders/ZAA/face.dds",
                    small="gfx/interface/ideas/zaa_small.dds",
                )
            ],
            roles=[AdvisorRole(slot="political_advisor", idea_token="ZAA_person")],
        ),
    )
    mod.create_character(
        "ZAA",
        Character(
            id="ZAA_backslash",
            country_tag="ZAA",
            name="Backslash",
            portraits=[
                CharacterPortrait(
                    channel="civilian",
                    large=r"gfx\leaders\ZAA\mod_face.tga",
                    small=r"gfx\interface\ideas\zaa_small.dds",
                )
            ],
            roles=[AdvisorRole(slot="political_advisor", idea_token="ZAA_backslash")],
        ),
    )

    report = mod.validate_country_package("ZAA", check_geography=False)
    assert not [f for f in report.findings if f.code == "missing_character_portrait_gfx"]
    assert not [f for f in report.findings if f.code == "missing_character_portrait_texture"]


def test_legacy_leader_picture_path_survives_conversion_without_gfx_error(
    tmp_path: Path,
) -> None:
    """Issue #400: converting a legacy leader with a texture path keeps package valid."""
    mod = _make_portrait_mod(tmp_path)
    assert mod.hoi4_install is not None
    _write(
        mod.hoi4_install,
        "history/countries/ZAA - Zland.txt",
        "capital = 1\n"
        "create_country_leader = {\n"
        '\tname = "Old Leader"\n'
        '\tpicture = "gfx/leaders/ZAA/face.dds"\n'
        "\tideology = nazism\n"
        "}\n",
    )
    fresh = Mod(mod.mod_root, hoi4_install=mod.hoi4_install)
    fresh.set_state_owner(1, "ZAA")
    fresh.update_country("ZAA", leader_name="New Name")
    fresh.save()

    leader = fresh.get_character("ZAA_leader_1")
    assert leader.portraits and leader.portraits[0].large == "gfx/leaders/ZAA/face.dds"

    report = fresh.validate_country_package("ZAA", check_geography=False)
    assert not [f for f in report.findings if f.code == "missing_character_portrait_gfx"]
    assert not [f for f in report.findings if f.code == "missing_character_portrait_texture"]


def test_missing_texture_path_vs_missing_sprite_name(tmp_path: Path) -> None:
    """Issue #400: missing texture path reports missing texture; missing sprite reports missing gfx."""
    mod = _make_portrait_mod(tmp_path)
    mod.create_character(
        "ZAA",
        Character(
            id="ZAA_missing_tex",
            country_tag="ZAA",
            name="Missing Tex",
            portraits=[
                CharacterPortrait(
                    channel="civilian",
                    large="gfx/leaders/ZAA/absent.dds",
                    small="Absent_Bare.dds",
                )
            ],
            roles=[AdvisorRole(slot="political_advisor", idea_token="ZAA_missing_tex")],
        ),
    )
    mod.create_character(
        "ZAA",
        Character(
            id="ZAA_missing_sprite",
            country_tag="ZAA",
            name="Missing Sprite",
            portraits=[
                CharacterPortrait(
                    channel="civilian",
                    large="GFX_portrait_ZAA_missing",
                    small="gfx/interface/ideas/zaa_small.dds",
                )
            ],
            roles=[AdvisorRole(slot="political_advisor", idea_token="ZAA_missing_sprite")],
        ),
    )

    report = mod.validate_country_package("ZAA", check_geography=False)
    gfx_msgs = [f.message for f in report.findings if f.code == "missing_character_portrait_gfx"]
    tex_msgs = [
        f.message for f in report.findings if f.code == "missing_character_portrait_texture"
    ]
    assert len(gfx_msgs) == 1
    assert "GFX_portrait_ZAA_missing" in gfx_msgs[0]
    assert any("gfx/leaders/ZAA/absent.dds" in msg for msg in tex_msgs)
    assert any("Absent_Bare.dds" in msg for msg in tex_msgs)


# ── #127, #213, #291: Country context overrides, replace_path, pending edits ─


def test_get_country_context_respects_mod_overrides_and_in_memory_edits(
    tmp_path: Path,
) -> None:
    """Issue #127: overridden states/focus trees and pending edits appear cleanly."""
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"

    _write(
        game,
        "common/country_tags/00_countries.txt",
        'GER = "countries/Germany.txt"\nFRA = "countries/France.txt"\n',
    )
    _write(game, "common/countries/Germany.txt", "color = { 90 90 90 }\n")
    _write(game, "common/countries/France.txt", "color = { 40 80 180 }\n")
    _write(
        game,
        "history/countries/GER - Germany.txt",
        "capital = 1\nset_politics = { ruling_party = fascism }\n",
    )
    _write_state(
        game, 1, filename="history/states/1-Berlin.txt", owner="GER", cores=("GER",), manpower=1000
    )
    _write_state(
        game,
        2,
        filename="history/states/2-Rhineland.txt",
        owner="GER",
        cores=("GER",),
        manpower=2000,
    )
    _write_state(
        game, 3, filename="history/states/3-Alsace.txt", owner="FRA", cores=("FRA",), manpower=3000
    )
    _write(
        game,
        "common/national_focus/germany.txt",
        """focus_tree = {
    id = german_focus
    country = {
        factor = 0
        modifier = {
            add = 10
            tag = GER
        }
    }
    focus = {
        id = GER_vanilla_focus
        x = 0
        y = 0
        cost = 10
    }
}
""",
    )

    # Mod overrides state 2 to transfer ownership to FRA without a GER core,
    # and overrides common/national_focus/germany.txt.
    _write_state(
        mod_root,
        2,
        filename="history/states/2-Rhineland.txt",
        owner="FRA",
        cores=(),
        manpower=2000,
    )
    _write(
        mod_root,
        "common/national_focus/germany.txt",
        """focus_tree = {
    id = german_focus
    country = {
        factor = 0
        modifier = {
            add = 10
            tag = GER
        }
    }
    focus = {
        id = GER_mod_focus
        x = 0
        y = 0
        cost = 5
    }
}
""",
    )

    mod = Mod(mod_root, hoi4_install=game)
    assert mod.get_state(2).owner == "FRA"
    assert "GER" not in mod.get_state(2).cores

    mod.update_state(1, manpower="777777")
    mod.set_state_owner(3, "GER")

    ctx = mod.get_country_context("GER")
    states_by_id = {state["id"]: state for state in ctx["states"]}
    assert 2 not in states_by_id
    assert states_by_id[1]["manpower"] == "777777"
    assert 3 in states_by_id
    assert [tree["id"] for tree in ctx["focus_trees"]] == ["german_focus"]
    assert ctx["focus_trees"][0]["focus_ids"] == ["GER_mod_focus"]


def test_get_country_context_excludes_reassigned_state_and_respects_replace_path(
    tmp_path: Path,
) -> None:
    """Issue #213: standalone replace_path and state overrides agree with get_state()."""
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    _write_country_files(game, "GER", "Germany", definition_name="Germany", capital=1)
    _write_country_files(game, "FRA", "France", definition_name="France", capital=2)
    _write_state(
        game, 1, filename="history/states/1 - Brandenburg.txt", owner="GER", cores=("GER",)
    )
    _write_state(
        game, 2, filename="history/states/2 - Ile de France.txt", owner="FRA", cores=("FRA",)
    )
    _write(
        game,
        "common/ideas/germany.txt",
        "ideas = { country = { GER_old_idea = { modifier = { stability_factor = 0.05 } } } }\n",
    )
    _write(
        game,
        "common/national_focus/germany.txt",
        "focus_tree = { id = german_focus country = { modifier = { tag = GER } } "
        "focus = { id = GER_old x = 0 y = 0 cost = 5 } }\n",
    )

    # Case 1: Mod overrides state 1 to transfer it to FRA without GER core.
    _write_state(
        mod_root, 1, filename="history/states/1 - Brandenburg.txt", owner="FRA", cores=("FRA",)
    )
    mod = Mod(mod_root, hoi4_install=game)
    assert [state["id"] for state in mod.get_country_context("GER")["states"]] == []
    assert sorted(state["id"] for state in mod.get_country_context("FRA")["states"]) == [1, 2]

    # Case 2: Standalone replace_path hides vanilla states, ideas, and focus trees.
    replaced_root = tmp_path / "replaced_mod"
    _write(
        replaced_root,
        "descriptor.mod",
        'name = "TotalConv"\n'
        'replace_path = "history/states"\n'
        'replace_path = "common/ideas"\n'
        'replace_path = "common/national_focus"\n',
    )
    replaced = Mod(replaced_root, hoi4_install=game)
    with pytest.raises(NotFoundError):
        replaced.get_state(1)

    ger_ctx = replaced.get_country_context("GER")
    assert ger_ctx["states"] == []
    assert ger_ctx["ideas"] == []
    assert ger_ctx["focus_trees"] == []
    assert replaced.copy_country_states_to_mod("GER") == []


def test_country_context_sees_pending_state_idea_and_focus_tree_edits(
    tmp_path: Path,
) -> None:
    """Issue #291 (pending edits): unsaved changes are reflected immediately."""
    _write_state(tmp_path, 1, owner="GER", cores=(), provinces=(1,))
    _write_state(tmp_path, 2, owner="GER", cores=("GER",), provinces=(2,))
    mod = Mod(tmp_path)
    mod.create_country("GER", "Germany", capital=1)
    mod.create_country("FRA", "France", capital=2)
    mod.save()

    # Fresh Mod with clean cache populated before pending edits.
    mod = Mod(tmp_path)
    assert sorted(s["id"] for s in mod.get_country_context("GER")["states"]) == [1, 2]

    # Transfer state 1 (no GER core) to FRA; transfer state 2 (with GER core) to FRA.
    mod.set_state_owner(1, "FRA")
    mod.set_state_owner(2, "FRA")
    mod.create_idea("GER_new_spirit", modifier={"stability_factor": 0.05})
    mod.create_focus_tree("GER_extra_focus", "GER")
    mod.add_focus("GER_extra_focus", Focus(id="GER_extra", x=0, y=0))

    france = mod.get_country_context("FRA")
    germany = mod.get_country_context("GER")

    assert sorted(state["id"] for state in france["states"]) == [1, 2]
    # State 1 has no GER core so GER lost it completely; state 2 still has GER core.
    assert [(state["id"], state["owner"]) for state in germany["states"]] == [(2, "FRA")]
    assert [idea["id"] for idea in germany["ideas"]] == ["GER_new_spirit"]
    assert [tree["id"] for tree in germany["focus_trees"]] == ["GER_extra_focus"]
    assert germany["focus_trees"][0]["focus_ids"] == ["GER_extra"]

    # Removing GER's remaining core removes state 2 from GER's context too.
    mod.remove_state_core(2, "GER")
    assert mod.get_country_context("GER")["states"] == []

    # Deleting the pending idea and focus tree removes them from context.
    mod.delete_idea("GER_new_spirit")
    mod.delete_focus_tree("GER_extra_focus")
    after_delete = mod.get_country_context("GER")
    assert after_delete["ideas"] == []
    assert after_delete["focus_trees"] == []


def test_country_context_deduplicates_loaded_inherited_focus_and_idea_edits(
    tmp_path: Path,
) -> None:
    """load_inherited_content() + pending edits do not duplicate vanilla entries."""
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()
    _write_country_files(game, "GER", "Germany", definition_name="Germany", capital=1)
    _write(
        game,
        "common/ideas/germany.txt",
        "ideas = { country = { sour_loser = { modifier = { stability_factor = -0.1 } } } }\n",
    )
    _write(
        game,
        "common/national_focus/germany.txt",
        "focus_tree = { id = german_focus country = { modifier = { tag = GER } } "
        "focus = { id = GER_a x = 0 y = 0 cost = 5 } }\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    mod.load_inherited_content("common/national_focus/germany.txt")
    mod.add_focus("german_focus", Focus(id="GER_b", x=0, y=1))
    mod.load_inherited_content("common/ideas/germany.txt")
    mod.update_idea("sour_loser", modifier={"stability_factor": 0.2})

    ctx = mod.get_country_context("GER")
    assert [tree["id"] for tree in ctx["focus_trees"]] == ["german_focus"]
    assert ctx["focus_trees"][0]["focus_ids"] == ["GER_a", "GER_b"]
    assert [idea["id"] for idea in ctx["ideas"]] == ["sour_loser"]
    assert ctx["ideas"][0]["modifier"] == {"stability_factor": 0.2}


# ── #127 (proof 2), #199, #291, #371: State owner/core spelling ──────────


@pytest.mark.parametrize(
    "owner_core",
    [
        "owner=TST\n\t\tadd_core_of=TST",
        'owner = "TST"\n\t\tadd_core_of = "TST"',
        "owner\t=\tTST\n\t\tadd_core_of\t=\tTST",
    ],
)
def test_country_context_finds_states_regardless_of_spacing_or_quotes(
    tmp_path: Path, owner_core: str
) -> None:
    """Issues #199, #291, #371: any valid Paradox owner/add_core_of spelling matches."""
    root = tmp_path / "mod"
    _write_country_files(root, "TST", "Testland", capital=1)
    _write_state(root, 1, history_body=f"\t\t{owner_core}")
    # A state mentioning TST only in a comment or dated block must NOT match.
    _write_state(
        root,
        9,
        history_body="\t\t# owner = TST\n\t\towner = OTH\n\t\t1939.1.1 = { owner = TST }",
    )

    mod = Mod(root)
    assert mod.get_state(1).owner == "TST"
    assert "TST" in mod.get_state(1).cores

    context = mod.get_country_context("TST")
    assert [entry["id"] for entry in context["states"]] == [1]
    assert [state.id for state in mod.copy_country_states_to_mod("TST")] == [1]


def test_quoted_owner_and_tabbed_core_added_after_mod_init_and_vanilla_copy(
    tmp_path: Path,
) -> None:
    """Issues #127 (proof 2) & #291 (proof 1b): live-added states and vanilla quoted copy."""
    mod_root = tmp_path / "mod"
    game = tmp_path / "game"
    _write_country_files(mod_root, "TST", "Testland", capital=1)
    _write_state(
        game,
        3,
        filename="history/states/3-Vanilla.txt",
        history_body='\t\towner = "TST"',
    )

    mod = Mod(mod_root, hoi4_install=game)
    # States written after Mod construction, matching #127's live-discovery scenario.
    _write_state(
        mod_root,
        1,
        filename="history/states/1-Quoted.txt",
        history_body='\t\towner = "TST"',
    )
    _write_state(
        mod_root,
        2,
        filename="history/states/2-Tabbed.txt",
        history_body="\t\tadd_core_of\t=\tTST",
    )

    assert mod.get_state(1).owner == "TST"
    assert "TST" in mod.get_state(2).cores

    reported = {state["id"] for state in mod.get_country_context("TST")["states"]}
    assert reported == {1, 2, 3}

    copied = {state.id for state in mod.copy_country_states_to_mod("TST")}
    assert copied == {1, 2, 3}
    assert "history/states/3-Vanilla.txt" in mod.preview()


# ── #200, #347: Ideas discovery (<TAG>_ideas.txt, case-insensitive, default) ─


def test_country_context_lists_idea_created_at_default_tag_ideas_path(
    tmp_path: Path,
) -> None:
    """Issues #200 & #347: create_idea('<TAG>_...') at common/ideas/<TAG>_ideas.txt."""
    root = tmp_path / "mod"
    root.mkdir()
    mod = Mod(root)
    mod.create_country("TST", "Testland", capital=1)
    idea = mod.create_idea("TST_test_spirit", modifier={"stability_factor": 0.1})
    assert idea.path == root / "common" / "ideas" / "TST_ideas.txt"

    # Visible while pending...
    assert [entry["id"] for entry in mod.get_country_context("TST")["ideas"]] == [
        "TST_test_spirit"
    ]
    mod.save(require_changes=True)
    # ...and after save / fresh load.
    assert [entry["id"] for entry in mod.get_country_context("TST")["ideas"]] == [
        "TST_test_spirit"
    ]
    reloaded = Mod(root)
    assert [entry["id"] for entry in reloaded.get_country_context("TST")["ideas"]] == [
        "TST_test_spirit"
    ]


def test_country_context_finds_case_insensitive_inherited_and_redirected_ideas(
    tmp_path: Path,
) -> None:
    """Issues #200 & #347: Capitalised inherited files, tag-prefixed shared files, and set_default_idea_file."""
    game = tmp_path / "game"
    mod_root = tmp_path / "mod"
    mod_root.mkdir()

    _write_country_files(game, "GER", "German Reich", definition_name="Germany", capital=1)
    _write(
        game,
        "localisation/english/countries_l_english.yml",
        '\ufeffl_english:\n GER:0 "German Reich"\n',
    )
    # Capitalised file matching country definition stem (Germany.txt), even though
    # country.name is "German Reich".
    _write(
        game,
        "common/ideas/Germany.txt",
        "ideas = { country = { sour_loser = { modifier = { stability_factor = -0.05 } } } }\n",
    )
    # Shared file with tag-prefixed ideas for multiple tags.
    _write(
        game,
        "common/ideas/shared_spirits.txt",
        "ideas = {\n"
        "\tcountry = {\n"
        "\t\tGER_shared_spirit = { modifier = { war_support_factor = 0.05 } }\n"
        "\t\tFRA_other_spirit = { modifier = { war_support_factor = 0.05 } }\n"
        "\t}\n"
        "}\n",
    )
    # Inherited <TAG>_ideas.txt with a non-prefixed idea.
    _write_country_files(game, "TST", "Testland", capital=2)
    _write(
        game,
        "common/ideas/TST_ideas.txt",
        "ideas = { country = { legacy_spirit = { modifier = { stability_factor = 0.02 } } } }\n",
    )

    mod = Mod(mod_root, hoi4_install=game)
    ger_ideas = {entry["id"] for entry in mod.get_country_context("GER")["ideas"]}
    assert ger_ideas == {"sour_loser", "GER_shared_spirit"}

    tst_ideas = {entry["id"] for entry in mod.get_country_context("TST")["ideas"]}
    assert tst_ideas == {"legacy_spirit"}

    # Redirected default idea file via set_default_idea_file() is included too.
    mod.set_default_idea_file("TST", "common/ideas/custom_tst.txt")
    mod.create_idea("custom_non_prefixed", path="common/ideas/custom_tst.txt")
    mod.create_idea("TST_prefixed_custom")
    tst_after = {entry["id"] for entry in mod.get_country_context("TST")["ideas"]}
    assert tst_after == {"legacy_spirit", "custom_non_prefixed", "TST_prefixed_custom"}


# ── #342: Vanilla localisation without base_mod_paths ─────────────────────


def test_country_context_lists_vanilla_localization_without_base_mods(
    tmp_path: Path,
) -> None:
    """Issue #342: standalone hoi4_install populates context['localization']."""
    game = tmp_path / "game"
    root = tmp_path / "mod"
    root.mkdir()
    _write(
        game,
        "localisation/english/GER_l_english.yml",
        '\ufeffl_english:\n'
        ' GER:0 "Germany"\n'
        ' GER_DEF:0 "Germany"\n'
        ' GER_ADJ:0 "German"\n'
        ' FRA:0 "France"\n',
    )
    _write_country_files(game, "GER", "Germany", definition_name="Germany", capital=64)

    mod = Mod(root, hoi4_install=game)
    assert mod.get_loc("GER") == "Germany"
    assert {"GER", "GER_DEF", "GER_ADJ"} <= set(mod.all_loc())

    loc = mod.get_country_context("GER")["localization"]
    assert loc.get("GER") == "Germany"
    assert loc.get("GER_DEF") == "Germany"
    assert loc.get("GER_ADJ") == "German"
    assert "FRA" not in loc

    # Pending mod override overlays vanilla localisation without dropping other vanilla keys.
    mod.set_loc("GER", "New Germany")
    updated_loc = mod.get_country_context("GER")["localization"]
    assert updated_loc["GER"] == "New Germany"
    assert updated_loc["GER_DEF"] == "Germany"
    assert updated_loc["GER_ADJ"] == "German"

    # replace_path = "localisation" hides vanilla localisation keys.
    replaced_root = tmp_path / "replaced_loc_mod"
    _write(replaced_root, "descriptor.mod", 'name = "NoLoc"\nreplace_path = "localisation"\n')
    replaced_mod = Mod(replaced_root, hoi4_install=game)
    assert replaced_mod.get_country_context("GER")["localization"] == {}
