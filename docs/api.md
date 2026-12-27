# HOI4 Agent SDK API Reference

Complete public API reference for agents and developers. For mandatory agent workflow rules, read `../AGENTS.md` first.

## Configuration

The SDK uses `.hoi4.json` config files to store paths. Create one in your project root:

```json
{
  "mod_path": "/path/to/my_mod",
  "hoi4_install": "/path/to/Hearts of Iron IV",
  "base_mod_paths": ["/path/to/optional/base/mod"]
}
```

`base_mod_paths` is optional and ordered from lower to higher priority. Omit it
for a standalone mod. See [dependent mods](#dependent-directory-backed-mods)
for replacement rules, source provenance, and descriptor dependencies.

Then use `Mod.from_config()`. It searches from the current directory upward,
or from the folder you pass:

```python
from hoi4 import Config, Mod

mod = Mod.from_config()                         # searches from the current directory
mod = Mod.from_config("/path/to/project", strict_loading=True)
```

You can also create a config programmatically:

```python
cfg = Config(mod_path="/path/to/my_mod", hoi4_install="/path/to/Hearts of Iron IV")
cfg.save(".hoi4.json")
```

If no config file exists, use `Mod()` directly with explicit paths:

```python
mod = Mod("/path/to/my_mod", hoi4_install="/path/to/Hearts of Iron IV")
```

The examples on this page use that `mod`, and `from hoi4 import effects` for
the script builders.

### Loading, saving and transactions

| Method | Description |
|--------|-------------|
| `from_config(start=None, *, strict_loading=False) -> Self` | Build a `Mod` from the first `.hoi4.json` found from `start` (default: the current directory) upward. Raises `FileNotFoundError` when there is none or it has no `mod_path`. |
| `save(*, require_changes=False) -> SaveResult` | Write every queued edit atomically and return what was written. With nothing to write it warns and returns `no_changes=True`, or raises `SaveRefusedError` with `require_changes=True`. Raises `ExternalModificationError` when a target file changed on disk since it was read, `ParseError` when a change would give a script file a new syntax problem, and `SaveRefusedError` when it would rewrite a mod file that failed to load (or create a game-file override next to one). Nothing is written when it raises. |
| `discard() -> None` | Drop every unsaved edit and pick up files changed on disk. Only content that had edits or whose files changed loads again; everything else stays in memory. When a base mod's file changed, everything loads again. |
| `reload() -> None` | Drop every unsaved edit and read the whole mod again, not only what changed. Use it when a file changed on disk that `discard()` does not notice (one the SDK is not writing). |
| `transaction(*, save=False) -> Iterator[Self]` | Context manager. On a normal exit the edits made inside are thrown away (a dry run) unless `save=True`, which saves them. On an exception the edits are thrown away and the exception goes on. |
| `load_inherited_content(relative_path) -> None` | Load one focus, event, idea, on-action, decision, decision category, bookmark or dynamic modifier file of the game or a base mod so the usual methods can edit it. Loading writes nothing; the first edit queues a complete copy in the mod. Loading the same file again does nothing. Raises `FileNotFoundError` when no layer has the file and `ValueError` when an id in it is one the mod already has. |
| `resolve_content_path(relative_path) -> Path \| None` | The winning file (mod, then base mods, then game) for a relative path, or `None` when no layer has it. A path resolver, not a lookup: it does not raise. |
| `content_files(directory) -> dict[str, Path]` | Every effective file of a directory, as relative name to winning source path. |

Building a `Mod` reads no content yet. Each kind of content (countries,
characters, OOBs, states, focus trees, events, on-actions, decisions, ideas,
ideologies, dynamic modifiers, bookmarks, localisation) loads the first time
something uses it, so a script that edits one event reads only the event
files.

Loader failures are available through `mod.load_diagnostics`; reading it loads
every kind of content that is not loaded yet. Pass `strict_loading=True` to
`Mod(...)` when malformed discovered files should abort construction instead of
being skipped with a diagnostic: it loads everything at construction and raises
`LoadError` for the first file that fails.

After `save()`, only the content whose files were written (and what is built
from it) loads again on next use. `discard()` drops every unsaved edit and
picks up files changed on disk the same way: what had no edits and whose files
did not change stays in memory. When a base mod's file changed, `discard()`
reloads everything.

A script file in the mod's own folder with unbalanced braces (or another
syntax problem) is a load failure. Files from the game or a base mod are read
the way the game reads them: a block still open at the end of the file ends
there, and a stray closing brace is skipped. When such an inherited file is
copied into the mod as an override, the copy is written with balanced braces.
`save()` refuses to rewrite any mod file that failed to load, and to create a
new override of a game file in the same folder as one; fix the file and call
`discard()`.

`preview()` and `save()` also refuse to write a script file that would get a
syntax problem it does not have now, for example an unclosed brace in script
text passed to an update. Nothing is written in that case.

Saving keeps each file's encoding, byte-order mark and line endings, and an
edit replaces only the text of the statements that changed. See
[the parser internals](internals/parser.md) for how this works.

## Errors

Every error class of the SDK derives from `hoi4.Hoi4Error`, so
`except Hoi4Error` catches them all. The common cases have their own
classes, all importable from `hoi4`:

| Class | Also a | Raised when |
|---|---|---|
| `NotFoundError` | `KeyError` | An id, tag, state, file entry or occurrence does not exist |
| `AlreadyExistsError` | `ValueError` | `create_x` or `add_x` meets an id that already exists |
| `ReadOnlyError` | `ValueError` | The target is game content the call cannot change or delete |
| `SaveRefusedError` | `RuntimeError` | `save()` or `preview()` refuses to write: nothing would change with `require_changes=True`, or writing would lose or break content (a file that failed to load, definitions skipped while loading, a new syntax problem, a partial `colors.txt`). Nothing is written |
| `LoadError` | `RuntimeError` | With `strict_loading=True`, a mod file failed to load |

`NotFoundError` carries `kind`, `id` and `suggestions` (up to five close
matches). Its message names those matches and how many ids of that kind are
known, never the whole list:

```python
from hoi4 import NotFoundError

mod.create_event("demo.1")
try:
    mod.get_event("demo.12")
except NotFoundError as error:
    print(error)              # Event 'demo.12' not found. Did you mean: demo.1? (1 event known)
    print(error.suggestions)  # ('demo.1',)
```

The other error classes (`ParseError`, `ExternalModificationError`, the image,
Commons and Gemini errors, `OperationCancelled`, `MapRenderCancelled`,
`GenerationCancelled`) derive from `Hoi4Error` too. `TypeError` (an unknown
field name) and `ValueError` (a value the call cannot use, such as an invalid
tag) are raised as Python's own classes. So is `RuntimeError` when an
optional extra is not installed (the map renderer needs the `map` extra).

Lookups read the mod first, then base mods and the game. Pass
`include_vanilla=False` to restrict a lookup to the mod. Lists normally show
the mod's content; pass `include_vanilla=True` to include inherited content.
Map lists describe the effective map. Inherited objects are read-only copies.
To edit a focus, event, idea, decision, bookmark or dynamic modifier defined
only in inherited content, stage its file with `load_inherited_content()`.
On-actions compose across files; add a hook with `create_on_action()`.

### Return values and field checks

Every `ensure_x(id, ...)` creates the object when it is missing and patches
it otherwise, returns it on both paths, checks every field name before
anything changes (the `TypeError` names the `ensure_x` method), and raises
`ValueError` when the existing object has a different parent (another
country's focus tree, another category's decision).

Every `create_x(id, ...)` returns the new object and raises
`AlreadyExistsError` for an id that exists, unless `overwrite=True`.

Every `list_x()` returns the sorted ids. Every `get_x(id)` returns the object
or raises `NotFoundError`. Pass
`default=` (keyword only) to get that value instead, as with `dict.get`:
`mod.get_focus("TAG_focus", "TAG_x", default=None)`. A lookup never creates
anything: `get_country("ZZX")` for a tag no one defines raises instead of
inventing an empty country.

Every `update_x(id, **fields)` returns the object it changed and raises
`NotFoundError` when the target, or a child it names (a focus in a tree, an
option of an event, an entry of a bookmark, a role or instance of a
character), does not exist. An unknown field name raises `TypeError` that
names the method and lists the valid fields, before anything changes.
Bookkeeping fields (`touched`, `touched_fields`, `source_index`, `paths`,
`is_vanilla`, `raw_text` and names starting with `_`) are not accepted. Every
`delete_x(id)` and `remove_x(...)` returns `None`, raises `NotFoundError` for
a missing target and `ReadOnlyError` for game content that has to be
overridden instead. `add_x(...)` returns what it added (`add_state_core()`
returns the state) and raises `AlreadyExistsError` for a duplicate (for
`add_state_core()`, a core the state already has). `set_x(...)` returns
`None`. A setter that would set a value to what it already is
(`set_state_owner()` with the current owner, `update_state()` with the
current values) stages nothing. The creators that make several things at
once (`create_country()`, `create_industrial_branch()`, `insert_branch()`,
`create_decision_chain()`, `create_recovery_decision()`) check everything
first, so a call that raises stages nothing.

What a call checks, and what it leaves to `save()`: every call checks the
names of its fields, that a list of models holds models of the right class
(at every depth: the options of an event, the conditional names of each
option), and that `None` is only given for a field that can be empty. A
`TypeError` for any of these comes before anything changes. A call does not
check the content of a value: a cost that is not a number, a date that is not
a date, an event type the game does not know, script text with an unclosed
brace. Those are written as given, or `preview()` / `save()` refuse them
(with `SaveRefusedError` or `ParseError`, or with the plain `ValueError`,
`TypeError` or `AttributeError` of the writer), and `validate()` reports
what the game would not accept. After such a refusal, `discard()` drops the edit.

The tables below give each method's signature (generated from the code by
`scripts/api_signatures.py` and checked by `tests/test_doc_blocks.py`), what it
returns and what it raises beyond these rules. `help(Mod.<name>)` shows the
parameter types.

## Countries

Country data spans tag registration, definition and `colors.txt` files,
history, characters, and localization.

### Methods

| Method | Description |
|--------|-------------|
| `list_countries(*, include_vanilla=False) -> list[str]` | All loaded country tags |
| `is_country_tag_available(tag) -> bool` | False if the tag exists in the mod or vanilla install |
| `country_tag_conflicts(tag) -> list[str]` | Returns conflict details such as `"mod: TAG (Name)"` or `"vanilla: TAG (Name)"` |
| `suggest_tags(name, *, count=5) -> list[str]` | Return available tag candidates |
| `get_country(tag, *, include_vanilla=True, default=...) -> Country` | Cached or reads from disk. Tries mod then vanilla install. A tag no one defines raises `NotFoundError` (or returns `default`); it is never invented. |
| `create_country(tag, name, *, adjective="", color=None, capital=1, research_slots=None, ruling_party="democratic", elections_allowed=True, popularities=None, leader_name="Leader", leader_ideology=None, ideas=None, stability=None, war_support=None, technologies=None, oob="", overwrite=False, overwrite_vanilla=False) -> Country` | Creates country with leader and history setup. `research_slots`, stability, war support, technologies, and OOB write their corresponding history entries. If omitted, `leader_ideology` is picked from `ruling_party`. A tag the mod has, or a character `<TAG>_leader_1` the mod has, raises `AlreadyExistsError` unless `overwrite=True` (nothing is staged then); a tag the game uses raises `ValueError` unless `overwrite_vanilla=True`; an invalid tag raises `ValueError`. |
| `update_country(tag, **fields) -> Country` | Update modeled country fields, including `color`. `color_ui` can be set for a country in the colour table `colors.txt` (a game country); for a country the mod adds it raises `ValueError`, because its own file has no UI colour. Use `leader_name`, `leader_ideology`, and `leader_portrait_slug` for the selected leader; character IDs are immutable. |
| `delete_country(tag) -> None` | Stage deletion of a mod-owned country and its generated localization. Raises `NotFoundError` for an unknown tag and `ReadOnlyError` for a game or base-mod country (that needs an explicit total-conversion strategy). |
| `get_country_context(tag, *, copy_states=False, default=...) -> dict[str, Any]` | What the mod and the game hold for one country: basics, owned and core states, matching ideas, advisors, designers, localisation and focus trees. `copy_states=True` also queues overrides of its states. A tag no one defines raises `NotFoundError` (or returns `default`). |
| `available_ruling_parties(*, include_vanilla=True) -> tuple[str, ...]` | The ideology groups of the mod and the game, custom groups included. |
| `available_leader_ideologies(ruling_party, *, include_vanilla=True) -> tuple[str, ...]` | The sub-ideologies of one group, read from the mod and the game; empty for an unknown group. |
| `rebuild_country_color_table() -> Path` | Queue a complete `common/countries/colors.txt` built from every effective country, for a total conversion that replaces `common/country_tags`. Returns the file. Raises `ValueError` when the mod's descriptor does not replace `common/country_tags`, or the registry is empty. |

### Example

```python
from hoi4 import effects

mod.create_country("WST", "Westralia", adjective="Westralian",
                   color=(59, 130, 246), capital=345, research_slots=3,
                   ruling_party="democratic",
                   elections_allowed=True,
                   popularities={"democratic": 60, "fascism": 20, "communism": 10, "neutrality": 10},
                   stability=0.7, war_support=0.5,
                   technologies={"infantry_weapons": 1},
                   oob="WST_1936",
                   leader_name="John Curtin", leader_ideology="liberalism")

mod.update_country("WST", capital=999, leader_name="New Leader")
```

Check tag availability before inventing a new country tag:

```python
if mod.is_country_tag_available("SCL"):
    tag = "SCL"
else:
    print(mod.country_tag_conflicts("SCL"))  # for example ['vanilla: SCL (Sicily)']
    tag = mod.suggest_tags("Sicily", count=1)[0]
```

`create_country()` never changes state ownership, cores, controller, or capital state files. The `capital` argument only writes `capital = <state_id>` in `history/countries/{TAG} - {Name}.txt`.

`ruling_party` uses an ideology party group such as `democratic`, `fascism`,
`communism`, or `neutrality`; groups loaded from the mod or configured vanilla
install are accepted too. `leader_ideology` uses a sub-ideology. If it is
omitted, the SDK picks a matching default for the chosen ruling party. Use
`mod.available_ruling_parties()` and
`mod.available_leader_ideologies("communism")` instead of guessing: both read
the ideologies of the mod and the game.
`popularities` is data-driven too: it retains arbitrary ideology-group IDs, so
supply a distribution containing the custom ruling party when creating one.
`elections_allowed` is independent of the ruling-party group and is written
inside `set_politics`.

For an existing country, the loader follows top-level `recruit_character` and
`set_country_leader` references and selects the matching `country_leader`
character block. Leader updates patch that exact block, retaining its custom
character ID, neighboring advisors or generals, comments, and unmodeled role
fields. `leader_character_id` cannot be changed through `update_country()`.

### Character roster methods

Characters may hold several direct roles and may repeat DLC-dependent
`instance` blocks. Source-backed updates retain comments, unknown fields,
ordering, and untouched variants.

| Method | Description |
|--------|-------------|
| `list_characters(tag=None, *, include_vanilla=False) -> list[str]` | List character IDs, optionally limited to one country |
| `get_character(character_id, *, include_vanilla=True, default=...) -> Character` | Load a mod or vanilla character |
| `create_character(tag, character, *, recruit=True, overwrite=False, path=None) -> Character` | Define a character, create localization, and normally add `recruit_character` to country history. `recruit=False` is for source-managed recruitment, never a runtime event effect. |
| `update_character(character_id, **fields) -> Character` | Patch top-level `name` or `portraits` |
| `delete_character(character_id, *, remove_recruitment=True) -> None` | Delete a character and its generated localization/recruitment; a character of the game or a base mod is deleted by writing an override of its file |
| `add_character_instance(character_id, instance) -> CharacterInstance` | Append a DLC/source variant |
| `update_character_instance(character_id, occurrence, **fields) -> CharacterInstance` | Patch one selected repeated instance |
| `delete_character_instance(character_id, occurrence) -> None` | Delete one selected repeated instance; raises `NotFoundError` for a missing character or instance |
| `add_character_role(character_id, role, *, instance_occurrence=None) -> CharacterRole` | Add a direct or instance-scoped role |
| `update_character_role(character_id, role_type, *, occurrence=None, instance_occurrence=None, **fields) -> CharacterRole` | Patch one role; repeated matches require `occurrence` |
| `remove_character_role(character_id, role_type, *, occurrence=None, instance_occurrence=None) -> None` | Remove one role; a missing role raises `NotFoundError`, ambiguous removal raises `ValueError` |

`update_character()` rejects `country_tag` with `TypeError`, even when assigning
the existing tag. Remove that argument from update calls: persistent character
reassignment is not supported. Rejection occurs before changing any fields,
localization, or dirty state, including calls that also supply supported fields.

Use `AdvisorRole(slot="political_advisor")` for political advisors. Service
chiefs, high command, and theorists are also `AdvisorRole` values with their
HOI4 slot. `ArmyCommanderRole(kind="corps_commander")` and
`ArmyCommanderRole(kind="field_marshal")` cover generals and field marshals;
`NavyLeaderRole` covers admirals. The older `Leader` fields on `Country` remain
a compatibility façade for the selected head of state.
HOI4 accepts `recruit_character` only from scenario history. To unlock a role
later, recruit the character at startup and express the unlock in the role's
`available`/`visible` trigger; validation rejects runtime recruitment effects.
Advisor roles require a small portrait sprite in addition to any large
portrait used elsewhere, on any channel (`portraits.civilian.small`,
`portraits.army.small` or `portraits.navy.small`): the game's own files use
all three.

### Land, naval, and air OOB methods

| Method | Description |
|--------|-------------|
| `list_oobs(*, include_vanilla=False) -> list[str]` | List known `history/units` stems |
| `get_oob(name, *, include_vanilla=True, default=...) -> OrderOfBattle` | Load a mod or vanilla OOB |
| `create_oob(name, tag, *, templates=(), divisions=(), fleets=(), air_wings=(), kind="auto", required_dlc=(), excluded_dlc=(), assign=True, overwrite=False, path=None) -> OrderOfBattle` | Write one land, naval, or air OOB and assign it with the correct country-history effect |
| `update_oob(name, *, templates=None, divisions=None, fleets=None, air_wings=None, country_tag=None, kind=None, required_dlc=None, excluded_dlc=None, assign=False) -> OrderOfBattle` | Replace selected modeled collections and assignment metadata while preserving neighboring production, comments, and unknown fields |
| `delete_oob(name, *, unassign=True) -> None` | Delete a mod-owned OOB and optionally clear country references; raises `NotFoundError` or, for a game OOB, `ReadOnlyError` |
| `assign_country_oob(tag, name, *, kind="land", required_dlc=(), excluded_dlc=(), date="") -> None` | Raises `NotFoundError` for an undefined country, or (with a game install) an unknown OOB. Assign an existing OOB through `set_oob`, `set_naval_oob`, or `set_air_oob`, optionally under DLC conditions or a dated history block |
| `unassign_country_oob(tag, name, *, kind="land", required_dlc=(), excluded_dlc=(), date="") -> None` | Remove one exact dated/conditioned assignment without re-rendering surrounding history; raises `NotFoundError` when there is no such assignment |
| `create_equipment_variant(tag, variant) -> EquipmentVariant` | Append a country-history equipment variant, including optional DLC conditions |

Air-wing updates retain existing location/equipment occurrence order, including
repeated locations, and preserve enclosing comments and unknown fields. New or
relocated wings append to the first matching location (or a new location block).
Removing the last wing retains the enclosing blocks and their unmodeled content.

`update_oob` writes what the passed items say, by comparing each one with the
block it was loaded from: one changed field changes one value. Items that stay
keep their place in the file. A copy of a loaded item (`copy.deepcopy`) passed
next to its original is appended after the existing items, wherever it sits
in the passed list: the block stays with the original, the item that was
copied fewer times.
The SDK tells them apart by how often an item was copied with `copy.copy` or
`copy.deepcopy`; a twin made with `dataclasses.replace` counts as an original.
Copy items you fetched with `get_oob` after the last `transaction()` that was
not saved: such a dry run restores the mod's own items from a copy, so an
item fetched before it and copied once is no longer told apart from them.
When the SDK cannot tell, the item that changes fewer lines keeps the block;
every item is written with the right fields either way.

An inherited OOB with unbalanced braces (the game ships some) is read the way
the game reads it. When it becomes a mod override it is written with balanced
braces, so preview and save agree and new divisions land inside `units`.
`validate()` reports an OOB that cannot be read as `oob_load_error` instead of
raising. A field added to a one-line block stays on that line.

Validation rejects duplicate template names or battalion positions, unknown
templates, unit definitions, or equipment, out-of-range factors, invalid
locations, foreign-owned starting positions, duplicate ships, and malformed
fleet/task-force/air-wing entries. `Fleet`, `TaskForce`, `Ship`,
`ShipEquipment`, and `AirWing` model both modern and legacy equipment IDs.
Unmodeled production blocks and unknown fields remain source-preserved. New
files must not mix land, naval, and air content. Man the Guns hull OOBs require
`version_name` values that resolve to compatible `EquipmentVariant` records;
gate those OOBs and variants with `required_dlc=("Man the Guns",)` and provide a
separate legacy naval OOB with `excluded_dlc=("Man the Guns",)`. Validation
rejects the ungated legacy shape that makes HOI4 log "Could not find proper
equipment variant" and skip every ship.
By Blood Alone airframe OOBs likewise require a DLC gate, `version_name`, and
compatible variant, plus a separately excluded legacy air fallback.
Modular hull and airframe variants must have their enabling chassis technology
earlier in scenario history and on every DLC path where the variant can run.
A technology in a mutually exclusive fallback branch does not unlock the
variant; the engine also does not let `allow_without_tech=yes` bypass the
missing chassis. The validator preserves nested `AND`, `OR`, and `NOT` DLC
predicates. Mixed non-DLC predicates remain correlated within their own
`if`/`else` chain but distinct across separate condition evaluations, where
runtime state may have changed. `update_country(..., technologies=...)`
materializes its technology block before both existing and subsequently created
equipment variants.

### Complete-country and geography methods

| Method | Description |
|--------|-------------|
| `validate_country_package(tag, *, minimum_land_provinces=2, allowed_state_ids=(), check_geography=True, lifecycle="auto") -> CountryPackageReport` | Return an enforceable playable-package report. `lifecycle` is `auto`, `starting`, or `runtime`. |
| `set_country_name_pool(tag, *, male_names, surnames, female_names=(), callsigns=()) -> None` | Author the `common/names` pool used for dynamically generated aces/characters |
| `find_disconnected_states(tag, *, minimum_land_provinces=2, allowed_state_ids=()) -> tuple[TerritoryComponent, ...]` | Return significant owned components disconnected from the capital; requires the `map` extra |
| `find_enclosed_foreign_states(tag, *, minimum_land_provinces=1, allowed_state_ids=()) -> tuple[TerritoryComponent, ...]` | Return foreign land components completely enclosed by the target country; requires the `map` extra |

`CountryPackageReport.complete` is true only when it has no structural error
findings and no open requirement of a complete country (a leader, two
advisors, two generals, a land army, a cored capital: these are warnings,
listed by `report.unmet_requirements`; see `docs/validation.md`). `analysis_scope == "structural"` and
`proves_dynamic_achievability == False` make the boundary machine-readable:
the report does not solve popularity/variable arithmetic or prove a runtime
branch can fire.
SDK-created tags are package-validated automatically by `validate()` and
therefore block the release gate when incomplete. In `auto` mode, a tag that
owns scenario-start states is validated as `starting`. A tag with no starting
territory is validated as `runtime` only when loaded focus, event, decision, or
on-action effects show an activation path; otherwise
`missing_country_activation` blocks the gate. `save()` remains advisory and
does not throw solely because the package is incomplete.

Every lifecycle requires all three flag sizes; a recruited leader; portraits,
textures, sprite declarations, and localization for visible characters; and at
least two recruited political advisors and two recruited army commanders.
Starting countries additionally require a non-empty valid land OOB, owned
territory, and an owned/cored capital. Runtime-created countries instead
require evidence that their activation path releases or grants territory; a
direct transfer path is checked for the declared capital and its runtime core.
Air-capable packages also require a country name pool so the engine can name
generated aces. Runtime role unlocks must not use `recruit_character`; recruit
the character from country history and gate role availability instead.

`set_country_name_pool()` writes `common/names/00_generated_names.txt`. When
that writable file is missing, it preserves the effective inherited file,
including untouched country pools, the default pool, and comments. Layer
precedence and `replace_path` apply; an existing writable file, even an empty
one, remains authoritative. This creates a whole-file snapshot: later additions
to the inherited file remain hidden by the saved override.

Assignment conflicts are checked before `create_oob()` registers or replaces
content. A rejected assignment leaves existing OOBs, country assignments, and
prior pending edits unchanged, including with `overwrite=True`.

Normal authoring should assign the OOB with `create_oob(..., assign=True)`. A
single tag-owned OOB loaded explicitly by scenario/on-action script is also
accepted, which supports established custom-start workflows without weakening
template, province, or ownership validation.

Topology reads the effective `provinces.bmp`, `definition.csv`, state
overrides, and `adjacencies.csv`, anchors at the capital component, reports
disconnected owned land, and detects foreign landlocked components whose
entire boundary belongs to the target country. Use `allowed_state_ids` for
deliberate islands or enclaves; do not suppress accidental missed transfers.

`set_state_owner()`, `add_state_core()`, `remove_state_core()` and `update_state()` patch state history files. In event options, event immediate blocks, decisions, and focus rewards, use the runtime effect helper instead:

```python
effects.transfer_state(115, "SCL")  # SCL = { transfer_state = 115 }
```

### Country File Layout

| File | Path |
|------|------|
| Tag registration | `common/country_tags/00_generated_tags.txt` |
| Definition | `common/countries/WST.txt` |
| Map/UI colors | `common/countries/colors.txt` |
| History | `history/countries/WST - Westralia.txt` |
| Characters | `common/characters/WST_characters.txt` |
| Land OOB | `history/units/WST_1936.txt` |
| Localization | `localisation/english/WST_country_l_english.yml` |

`save()` auto-generates localization keys for the country, adjective, standard
ideology variants, every custom group present in `popularities` or
`ruling_party`, and the selected leader's exact character ID.
`TAG_<ideology>` and `TAG_<ideology>_DEF` are country-name variants, not party
names. Define party text separately with `TAG_<ideology>_party` and
`TAG_<ideology>_party_long` when the country needs custom party names.
Country color reads follow game precedence: vanilla definition, mod
definition, then the colour table (`colors.txt` of the mod when it has one,
else the game's: the game replaces that file as a whole). An entry of the
table wins over a definition file. Colours may be written as
`rgb { }`, a plain `{ r g b }`, `hsv { }`/`HSV { }` or `hsv360 { }`; HSV is
converted to RGB. `Country.color_ui` comes from `colors.txt` (`None` follows
`color`), and changing `color` without `color_ui` makes the UI colour follow
it. New mod-only tags store their color in the country definition and do not
create `colors.txt`. When a vanilla tag's color is overridden and the mod has
no `colors.txt`, the SDK starts from the configured vanilla table verbatim; a
mod table that lacks vanilla entries gets them appended. A colour that already
has the wanted value is left as written; otherwise only its three channel
numbers change. Validation warns if an existing mod file omits vanilla entries
because HOI4 replaces this file wholesale.

Editing a vanilla country writes only the files the edit changed: a new
capital creates only a history override, not a definition, tag or character
file. Renaming a
vanilla country keeps its inherited history file name, so the game never sees
two history files for one tag. `capital` and `research_slots` are read only
from direct statements of the history file. `set_politics` edits keep
`last_election` and unknown keys.

## States

State files live in `history/states/`. When a state is not in the mod and
`hoi4_install` is set, `get_state()` reads the vanilla file without copying it.
The first mutating state call queues an equivalent override under the mod; it is
shown by `preview()` and created only by `save()`. Validation and other reads
therefore do not change the filesystem. To deliberately queue all owned/core
states for copying, use `get_country_context(tag, copy_states=True)` or
`copy_country_states_to_mod(tag)` and then call `save()`.

### Methods

| Method | Description |
|--------|-------------|
| `list_states(*, include_vanilla=False) -> list[int]` | All loaded state IDs |
| `state_index(*, include_vanilla=True) -> list[dict[str, Any]]` | Cached state metadata with `id`, raw loc `name`, localized `display_name`, `file_name`, `owner`, `path`, and `source` |
| `get_state_name_map(*, include_vanilla=True) -> dict[int, str]` | State ID to display name |
| `find_state(query, *, include_vanilla=True, limit=10) -> list[dict[str, Any]]` | Search by ID or localized state name, with stale filename fallback. Each result includes `matched`. |
| `get_state(state_id, *, include_vanilla=True, default=...) -> State` | Cached or reads from mod/vanilla without writing. Raises `NotFoundError`. |
| `set_state_owner(state_ids, tag, *, add_core=True) -> None` | Change the owner of one state or several, optionally add a core. A missing state raises `NotFoundError` before anything changes. |
| `update_state(state_id, *, add_cores=(), remove_cores=(), **fields) -> State` | Set any State field. List fields such as `cores` and `provinces` are replaced; `add_cores` / `remove_cores` change single cores (a core to remove that is not there raises `NotFoundError`). |
| `add_state_core(state_id, tag) -> State` | Append a core without replacing existing cores; a core the state has raises `AlreadyExistsError` and nothing is copied into the mod; with a game install, an undefined tag raises `NotFoundError` |
| `remove_state_core(state_id, tag) -> None` | Remove a core; raises `NotFoundError` when `tag` is not a core (nothing is copied into the mod) |
| `copy_country_states_to_mod(tag) -> list[State]` | Queue overrides of the game's files of every state `tag` owns or cores and return the states. Raises `NotFoundError` when no one defines `tag`. |

A state is identified by the `id` directly inside its own top-level
`state = { }` block, not by its file name. A commented-out or nested
`id = 42` neither hides nor impersonates a state.

### Example

```python
mod.set_state_owner(4, "GER")                      # 4 is Austria
mod.add_state_core(4, "ITA")
mod.set_state_owner([1, 2, 3], "SOV", add_core=True)
mod.update_state(52, manpower="5000000", victory_points="692 1")
mod.update_state(42, owner="FRA", add_cores=["FRA"], remove_cores=["GER"])
print(mod.find_state("Sicily")[0]["id"])           # 115
```

Repeated `update_state()` calls and ordinary state setters compose in call order within the same pending batch; preview and save render the accumulated state.

Loaded state files are patched in place. Updating owner, cores, manpower, resources, buildings, or other modeled fields changes only those statements and preserves unrelated vanilla data such as buildings, resources, local supplies, history bookmarks, resistance, and compliance blocks. A resource edit changes only the lines that differ.

New statements go on their own line, indented like their siblings with the file's own indentation step (a tab, or its smallest space indent). An empty or one-line block is spread over lines first. A new owner goes first in `history`, new cores after the existing cores, and new victory points or buildings before the first dated history block (`1939.1.1 = { ... }`).

`State.impassable: bool` represents the state-level `impassable = yes` flag.
Use `mod.update_state(state_id, impassable=True)` to queue it; setting
`False` removes the flag while preserving unrelated state text. This changes
traversability only: ownership, cores, and population remain separate fields.

`update_state(id, owner=..., add_cores=[...], remove_cores=[...])` sets the owner and adds or removes several cores in one call. Like the other state setters it changes only those statements, so unusual vanilla `victory_points` formatting stays as written. The change remains in memory for `preview()` and is written transactionally by `save()`.

### Map editing

These methods edit the existing (vanilla or base-mod) map. Like other edits
they are queued in memory, shown by `preview()`/`preview_summary()`, rolled back
by `transaction()`, and written atomically by `save()`. An inherited file is
copied into the mod at the same relative path and patched there; untouched
bytes stay identical. Line-based files (`map/supply_nodes.txt`,
`map/railways.txt`, `map/buildings.txt`) change only on the touched lines.
Province-list edits remove or append the affected IDs in place.

| Method | Description |
|--------|-------------|
| `create_state(provinces, *, name, owner=None, cores=None, state_category="rural", manpower=0, state_id=None, resources=None, buildings="", impassable=False, loc_path=None, allow_empty_source=False, delete_empty_states=False, reassign_map_buildings=True) -> State` | New `history/states/<id>-<name>.txt` (ID defaults to the highest effective ID + 1) plus `STATE_<id>` localisation. Provinces leave their states with their victory points and `history.buildings` province blocks. `owner`/`cores` set to `None` copy the source state that contributes the most provinces. Report warnings are issued as `RuntimeWarning`. |
| `move_provinces(provinces, to_state, *, allow_empty_source=False, delete_empty_states=False, reassign_map_buildings=True) -> MapEditReport` | Same data-moving rules. Emptying a source raises `ValueError` unless `delete_empty_states=True` (the file is deleted, or shadowed by an empty override when inherited) or `allow_empty_source=True` (kept empty, with a warning). |
| `split_state(state_id, provinces, /, **fields) -> State` | `create_state()` for provinces that must all belong to `state_id` |
| `list_strategic_regions() -> list[int]` | Sorted ids of the effective strategic regions |
| `get_strategic_region(region_id, *, include_vanilla=True, default=...) -> StrategicRegion` | One region: `id`, `name`, `provinces`, `path`, `has_weather`. Raises `NotFoundError` (or returns `default`). |
| `move_provinces_to_strategic_region(provinces, region_id) -> StrategicRegion` | Moves land or sea provinces; refuses to empty a region |
| `create_strategic_region(name, provinces, *, region_id=None, weather=None, loc_path=None) -> StrategicRegion` | New `map/strategicregions/<id>-<name>.txt` and `STRATEGICREGION_<id>` localisation. `weather=None` copies the weather block of the region holding most of the provinces. |
| `list_supply_nodes() -> list[int]` | Provinces with a supply node, sorted, each once |
| `add_supply_node(province) -> int` | Land provinces only. Returns the province. Raises `NotFoundError` for a province not in `definition.csv`, `AlreadyExistsError` for an existing node, `ValueError` for a sea province. |
| `remove_supply_node(province) -> None` | Raises `NotFoundError` when the province has no node |
| `list_railways() -> list[Railway]` | Every railway line |
| `add_railway(level, provinces, *, check_adjacency=True) -> Railway` | Levels 1-5. Consecutive provinces must be adjacent when the province map and the `map` extra are available. |
| `remove_railway(railway) -> None` | Select a listed `Railway`, or a province route matched in either direction; no match raises `NotFoundError` |
| `set_railway_level(railway, level) -> None` | Same selection as `remove_railway()`; no match raises `NotFoundError`, a level out of range `ValueError` |
| `list_map_buildings(state_id=None) -> list[MapBuilding]` | Building positions of `map/buildings.txt`, optionally of one state |
| `add_map_building(state_id, building, x, y, z, rotation, *, adjacent_sea_province=0) -> MapBuilding` | `z` is the north-south map coordinate |
| `remove_map_buildings(state_id=None, building=None, *, entries=()) -> None` | Remove positions by filters or listed entries; a missing state, a stale entry or no match raises `NotFoundError` |

`MapEditReport` lists the moved provinces, source states, deleted or emptied
states, moved victory points and province buildings, the number of reassigned
building positions, and `warnings`. With `reassign_map_buildings=True`,
`buildings.txt` positions inside moved provinces follow them; the province is
looked up from `provinces.bmp` and `definition.csv` at `(x, z)`. Positions of
a fully emptied state are reassigned without that lookup. If the province map
or the `map` extra is missing, positions are left unchanged and the report says
so. Dated history entries (for example `1939.1.1 = { buildings = { ... } }`)
that mention moved provinces are left in place and reported. Deleting a state
other than the highest ID also warns, because HOI4 expects contiguous state IDs.

```python
with mod.transaction():  # a dry run: everything is undone at the end
    new_id = mod.split_state(42, [563, 3423], name="Upper Rhine").id
    report = mod.move_provinces([3558], new_id)
    mod.move_provinces_to_strategic_region([563, 3423, 3558], 17)
    mod.add_supply_node(3423)
    mod.add_railway(2, [563, 3558])
    print(report.warnings)
    print(mod.preview())
```
## Events

Events are grouped into files by namespace. Each event has a type, trigger, options, and optional mean_time_to_happen. Dotted event IDs infer their namespace automatically, which is everything before the last dot: `create_event("sic.1")` writes `add_namespace = sic` to `events/sic_events.txt`, and `create_event("sic.news.1")` writes `add_namespace = sic.news` to `events/sic.news_events.txt`.

Block fields are body strings. The SDK adds the outer braces:

```python
mod.create_event("sic.1", mean_time_to_happen="days = 1")      # correct
mod.create_event("sic.2", mean_time_to_happen="{ days = 1 }")  # normalized to days = 1
```

### Methods

| Method | Description |
|--------|-------------|
| `list_events(*, include_vanilla=False) -> list[str]` | All loaded events |
| `get_event(event_id, *, include_vanilla=True, default=...) -> Event` | Raises `NotFoundError` with close matches if not found |
| `create_event(event_id, *, title="", description="", event_type="country_event", picture="GFX_report_event_generic", is_triggered_only=False, fire_only_once=None, trigger="", immediate="", mean_time_to_happen="", options=None, overwrite=False, conditional_titles=None, conditional_descriptions=None, timeout_days=None, hidden=None, major=None) -> Event` | Creates event. Raises if the event exists unless `overwrite=True`. Default option auto-generated if none provided. Dotted IDs infer the namespace: the text before the last dot. Conditional titles and descriptions are written before the plain fallback. |
| `ensure_event(event_id, **fields) -> Event` | Idempotent create-or-update wrapper. Raises `ReadOnlyError` when only the game or a base mod defines the id. |
| `update_event(event_id, **fields) -> Event` | Update any Event field, including `conditional_titles` and `conditional_descriptions` |
| `update_event_option(event_id, option, **fields) -> EventOption` | Update one option by zero-based index or option name. Supports `name`, `conditional_names`, `effect`, `trigger`, and `ai_chance`. |
| `delete_event(event_id) -> None` | Remove event and its namespace mapping; raises `NotFoundError` |
| `set_event_namespace(event_id, namespace) -> None` | Set which file this event writes to (`{namespace}_events.txt`); raises `NotFoundError` for a missing event |
| `add_event_option(event_id, option) -> EventOption` | Append an option to an event; a missing event raises `NotFoundError`, an option name the event has raises `AlreadyExistsError` |

`update_event(id, options=[...])` supports removing, reordering, and mixing loaded
options with new `EventOption` objects. Each loaded option retains its own source
body, including comments and unknown fields, even when names repeat. Comments
inside an option move with that option; comments between option blocks remain at
their original event-level positions. Target subsequent edits by the option's
new zero-based index when names are repeated.

Saving compares each touched event with its source and replaces only the
fields that differ. Unchanged fields keep their spelling.

#### Conditional titles, descriptions and option names

```text
title = { text = my_mod.2.t.ger trigger = { tag = GER } }
title = my_mod.2.t
```

`Event.title` holds the unconditional key (`my_mod.2.t`); the block with a
trigger is an `EventText` in `Event.conditional_titles`. Descriptions use
`conditional_descriptions` and option names `EventOption.conditional_names`.
Entries can be `EventText` values, `(text, trigger)` tuples or
`{"text": ..., "trigger": ...}` dicts.

```python
from hoi4 import EventOption, EventText

mod.create_event(
    "my_mod.2",
    title="my_mod.2.t",
    conditional_titles=[EventText("my_mod.2.t.ger", "tag = GER")],
    options=[EventOption(name="my_mod.2.a", effect="add_stability = 0.05")],
)
```

Setting the plain `title`, `description` or option `name` changes only that
key. The conditional list changes only when it is passed:

```python
mod.update_event("my_mod.2", title="my_mod.2.t2")       # conditional titles stay
mod.update_event("my_mod.2", conditional_titles=[])     # conditional titles removed
```

Validation reports a conditional entry without `text` as
`event_conditional_text_missing`. An event with only conditional titles or
descriptions still counts as having a title or description.

### Example

```python
evt = mod.create_event("my_mod.1", title="my_mod.1.t", description="my_mod.1.d",
                       is_triggered_only=True,
                       options=[EventOption(name="my_mod.1.a",
                                            effect="add_political_power = 100")])
mod.add_event_option("my_mod.1", EventOption(
    name="my_mod.1.b",
    effect="add_stability = 0.05"
))
mod.update_event_option("my_mod.1", "my_mod.1.a",
                        effect=effects.transfer_state(115, "SCL"))
# Optional; already inferred for "my_mod.1".
mod.set_event_namespace("my_mod.1", "my_mod")
```

Without `options`, `create_event()` adds one default option named
`<event_id>.a`, so adding another option of that name raises
`AlreadyExistsError`.

To replace an existing event loaded from disk, be explicit:

```python
mod.create_event(
    "my_mod.1",
    title="my_mod.1.t",
    options=[EventOption(name="my_mod.1.a", effect="add_stability = 0.05")],
    overwrite=True,
)
```

## On Actions

On-actions live in `common/on_actions/*.txt` and are the usual way to register
startup hooks or scheduled events. HOI4 composes repeated hook definitions:
`on_startup`, for example, may legitimately occur in several files or more than
once in one file. The SDK retains every occurrence.

### Methods

| Method | Description |
|--------|-------------|
| `list_on_actions(*, include_vanilla=False) -> list[str]` | Loaded on-action IDs |
| `get_on_action(action_id, *, occurrence=0, source_path=None, include_vanilla=True, default=...) -> OnAction` | Returns one occurrence in deterministic load order; optionally filter by source file. |
| `get_on_action_occurrences(action_id, *, include_vanilla=True, default=...) -> tuple[OnAction, ...]` | Returns every compositional occurrence |
| `create_on_action(action_id, *, effect="", events=None, random_events=None, path=None, overwrite=False) -> OnAction` | Creates an occurrence. The same hook may be extended in another file; an existing occurrence in the target file requires `overwrite=True`. |
| `ensure_on_action(action_id, **fields) -> OnAction` | Ensures the only occurrence or the one identified by `path`. |
| `update_on_action(action_id, *, occurrence=None, source_path=None, **fields) -> OnAction` | Patches one occurrence; ambiguous calls must provide an occurrence or source file. |
| `delete_on_action(action_id, *, occurrence=None, source_path=None) -> None` | Deletes one occurrence; ambiguous calls must provide an occurrence or source file. Raises `NotFoundError` for a missing hook or occurrence. |

### Example

```python
mod.create_on_action(
    "on_startup",
    effect=effects.schedule_country_event("sic.1", days=58, target="SCL"),
)
```

This writes `common/on_actions/mod_on_actions.txt`.

`get_on_action("on_startup")` sees the mod's occurrences first, then those of
the base mods and the game (`include_vanilla=False` leaves them out). Only the
mod's own occurrences can be edited. To inspect or patch a hook that has
several extensions:

```python
mod.create_on_action(
    "on_startup", effect="set_global_flag = my_mod_loaded",
    path="common/on_actions/my_mod_extra_on_actions.txt",
)
for index, action in enumerate(mod.get_on_action_occurrences("on_startup")):
    print(index, action.path)

mod.update_on_action("on_startup", occurrence=1, effect="set_global_flag = my_mod_updated")
```

An `occurrence` past the last one raises `NotFoundError`.

Repeated definitions are not duplicate-ID validation errors. Serializers retain
and patch them by exact source occurrence.

Every `on_actions = { }` block of a file is loaded. Inside one hook block,
repeated `effect`, `events` and `random_events` blocks are joined in source
order. Saving leaves unchanged fields alone, with all their blocks. An event
list is edited entry by entry: an entry that stays keeps its block and its
comment, a dropped one is cut out, a changed weight is rewritten in place, and
a new one goes into the block of the entry before it. Only a reordered list or
a changed `effect` is written into the first block, with the other blocks
removed.

## Decisions

Decision content lives in `common/decisions/*.txt`; category presentation and
visibility live in `common/decisions/categories/*.txt`. The SDK writes and
patches those files separately.

- A category block may be reopened in the same file and may continue in other
  files. All its decisions load, and each one is edited or deleted in the
  block and file that holds it. New decisions go to the last block of the
  category's file.
- Every `key = { ... }` block directly inside a category is a decision, except
  the category's own keys (`icon`, `allowed`, `visible`, `picture`,
  `priority`, `visibility_type`, `on_map_area`, `custom_icon`,
  `scripted_gui`). Decision fields come from the decision's own top-level
  keys only.
- Editing a decision, or adding one to an existing category, never writes or
  moves category presentation. The category definition is written only when
  the category itself changes (`create_decision_category()`,
  `update_decision_category()`, `create_decision()` for a new category, or
  `create_decision(..., path=...)`). That write also moves `icon`, `allowed`
  and `visible` out of legacy pre-0.4.2 combined output.
- A generated definition file is named after the decision file
  (`foo_decisions.txt` gives `categories/foo_decision_categories.txt`). If that
  name would replace a file from the game or a base mod, `_mod` is added
  (`foo_decision_categories_mod.txt`) until it does not.
- Setting a category field to its current value changes nothing.

### Methods

| Method | Description |
|--------|-------------|
| `list_decision_categories(*, include_vanilla=False) -> list[str]` | Loaded decision categories |
| `list_decisions(*, include_vanilla=False) -> list[str]` | Loaded decisions |
| `get_decision(decision_id, *, include_vanilla=True, default=...) -> Decision` | Get a decision |
| `get_decision_category(category_id, *, include_vanilla=True, default=...) -> DecisionCategory` | Get a category |
| `create_decision_category(category_id, *, icon="", picture="", priority=None, scripted_gui="", visibility_type="", allowed="", visible="", on_map_area="", path=None, category_path=None, overwrite=False) -> DecisionCategory` | Create or route a category. `path` targets decision content; optional `category_path` must be under `common/decisions/categories`. Raises if it exists unless `overwrite=True`. |
| `create_decision(category_id, decision_id, *, icon="", cost=None, days_remove=None, fire_only_once=None, available="", visible="", complete_effect="", remove_effect="", ai_will_do="", path=None, overwrite=False, days_mission_timeout=None, activation="", timeout_effect="", cancel_trigger="", cancel_effect="", is_good=None, selectable_mission=None, target_trigger="", targets=(), target_array="", target_root_trigger="", state_target=None, targets_dynamic=None, target_non_existing=None, on_map_mode="", allowed="", days_re_enable=None, war_with_on_remove="", custom_cost_trigger="", custom_cost_text="", cancel_if_not_visible=None, modifier="", remove_trigger="", highlight_states="", priority=None) -> Decision` | Create a decision in a category. Raises if it exists unless `overwrite=True`. A category the mod does not define is extended in the mod's decisions file without writing a category definition (that would replace the game's); with a game install, a category that no one defines raises `NotFoundError` (create it with `create_decision_category()` first). Also accepts every mission, targeted, and general field listed below by keyword. |
| `ensure_decision_category(category_id, **fields) -> DecisionCategory` | Idempotent create-or-update wrapper. Raises `ReadOnlyError` when only the game or a base mod defines the id. |
| `ensure_decision(category_id, decision_id, **fields) -> Decision` | Idempotent create-or-update wrapper; an existing decision in another category raises `ValueError`. Raises `ReadOnlyError` when only the game or a base mod defines the id. |
| `create_decision_chain(category_id, steps, *, prefix=None, icon="", category_icon="", path=None, final_event=None, overwrite=False) -> list[Decision]` | Build staged decisions with generated completion flags, event calls, localization, and final event. A category of the game or a base mod only gets the decisions added (its definition is left alone unless `category_icon` is passed); a misspelled step key raises `TypeError`, an id that is in `steps` twice raises `AlreadyExistsError`. Every step is checked first (an id, a decision of that id in another category raises `ValueError`), so a call that raises stages nothing. With `path`, an existing decision moves with its category and is updated in place |
| `create_mission(category_id, decision_id, *, days_mission_timeout, activation="", available="", complete_effect="", timeout_effect="", cancel_trigger="", cancel_effect="", is_good=None, selectable_mission=None, loc_name="", loc_desc="", **fields) -> Decision` | Create a mission: it starts when `activation` holds, completes with `complete_effect` once `available` holds, otherwise runs `timeout_effect` after the timeout. Rejects a positive `cost`/`custom_cost_trigger` and non-positive timeouts. |
| `create_targeted_decision(category_id, decision_id, *, target_trigger="", targets=(), target_array="", target_root_trigger="", state_target=None, targets_dynamic=None, target_non_existing=None, on_map_mode="", loc_name="", loc_desc="", **fields) -> Decision` | Create a decision with one instance per target country or state. Requires at least one of `target_trigger`, `targets`, `target_array`, or `state_target=True`. |
| `create_recovery_decision(category_id, decision_id, *, effect, visible="", available="", hidden=False, icon="", cost=0, days_remove=None, fire_only_once=True, loc_name="", loc_desc="", path=None, overwrite=False) -> Decision` | Create a visible or hidden repair/migration decision for already-started saves. An existing id raises `AlreadyExistsError` before the category is created |
| `update_decision_category(category_id, **fields) -> DecisionCategory` | Update a decision category |
| `update_decision(decision_id, **fields) -> Decision` | Update any modeled decision field, including the mission/targeted/general fields; edits patch the source in place |
| `delete_decision(decision_id) -> None` | Remove a decision; raises `NotFoundError` |

### Example

```python
mod.create_decision_category("lux_industrial_policy", icon="generic_industry")
mod.create_decision(
    "lux_industrial_policy",
    "LUX_subsidize_arbed",
    cost=25,
    days_remove=30,
    available="has_war = no",
    complete_effect=effects.add_civilian_factory(8, 1),
)
mod.set_loc("LUX_subsidize_arbed", "Subsidize ARBED")
mod.set_loc("LUX_subsidize_arbed_desc", "Support the domestic steel industry.")
```

Staged chain example:

```python
mod.create_decision_category("slv_revolt")
mod.create_decision_chain("slv_revolt", [
    {"id": "SLV_organize_cells", "complete_effect": "add_political_power = 25", "event": "slv.1"},
    {"id": "SLV_launch_revolt",
     "complete_effect": effects.convert_existing_or_spawn_revolt("SLV", [102], overlord="YUG", manpower=5000)},
], final_event="slv.99")
```

### Missions, targeted decisions, and other fields

Besides the classic fields, `Decision` models these as first-class fields. They
are parsed from source, rendered for new decisions, and patched in place by
`update_decision`; unknown keys, comments, and repeated blocks are kept.

| Group | Fields |
|-------|--------|
| Missions | `days_mission_timeout` (int), `activation`, `timeout_effect`, `cancel_trigger`, `cancel_effect` (blocks), `is_good`, `selectable_mission` (bool) |
| Targeted | `target_trigger`, `target_root_trigger` (blocks), `targets` (list of tags, `targets = { A B }`), `target_array`, `on_map_mode` (str), `state_target`, `targets_dynamic`, `target_non_existing` (bool) |
| General | `allowed`, `custom_cost_trigger`, `modifier`, `remove_trigger`, `highlight_states` (blocks), `days_re_enable`, `priority` (int), `war_with_on_remove`, `custom_cost_text` (str), `cancel_if_not_visible` (bool) |

Pass block fields as script bodies without the outer braces; empty strings,
`None`, or `[]` remove a field. Validation warns with `mission_with_cost` when
a mission also has a positive `cost` or a `custom_cost_trigger`, and reports
`mission_activation_without_timeout` (error) for `activation` without
`days_mission_timeout`. Trigger and effect fields take part in script
vocabulary, reference, and liveness checks in the decision owner's scope.

```python
mod.create_decision_category("TST_crisis")
mod.create_decision_category("TST_diplomacy")
mod.create_mission(
    "TST_crisis",
    "TST_hold_the_line",
    days_mission_timeout=90,
    activation="has_war = yes",
    available="surrender_progress < 0.1",
    complete_effect="add_stability = 0.05",
    timeout_effect="add_stability = -0.1",
    is_good=True,
    loc_name="Hold the Line",
)
mod.create_targeted_decision(
    "TST_diplomacy",
    "TST_improve_relations",
    targets=["GER", "ITA"],
    target_trigger="FROM = { exists = yes }",
    cost=25,
    complete_effect="add_opinion_modifier = { target = FROM modifier = improve_relation }",
)
mod.update_decision("TST_hold_the_line", days_mission_timeout=120)
```

### Event Types

Valid `event_type` values: `"country_event"`, `"state_event"`, `"news_event"`,
`"unit_leader_event"`, and `"operative_leader_event"`.

### Event File Layout

Events without an explicit `path` write to `events/{namespace}_events.txt`. Events with no namespace write to `events/mod_events.txt`.
## Ideas

Ideas (national spirits, advisors, etc.) store typed modifier dicts and an
optional `removal_cost`. Idea files are loaded
from both legacy `common/national_ideas/` and current `common/ideas/`. Both
`country_ideas = { }` and `ideas = { }` container formats are read.

An idea is any `id = { ... }` block inside a category of `ideas = { ... }`,
whatever keys it holds; scalars in a category (`designer = yes`, `law = yes`)
are category settings. `Idea.category_raw_block` holds only those settings,
not the sibling ideas. A category that appears more than once in a file (as in
several vanilla files) is patched in place.

Without an explicit `path`, new ideas write to `common/ideas/{TAG}_ideas.txt` when the idea ID starts with a 3-letter tag, otherwise `common/ideas/mod_ideas.txt`. New ideas default to `category="country"`, producing current-HOI4 `ideas = { country = { ... } }`. Pass `category="political_advisor"` or similar for advisors/designers.

HOI4 idea definitions use `picture = <bare_stem>` rather than
`icon = <sprite>` or `picture = GFX_idea_<stem>`. The engine prepends
`GFX_idea_` during lookup: `picture = generic_political_support` resolves the
sprite declaration `GFX_idea_generic_political_support` in `interface/*.gfx`.
The public field remains named `icon` for compatibility. It accepts either a
bare stem or an old `GFX_idea_`-prefixed value, but stores and serializes the
bare stem. The SDK still reads legacy `icon` assignments, reports them as
validation warnings, and migrates a legacy assignment to canonical `picture`
syntax when that idea is edited and saved. A prefixed `picture` is a validation
error because HOI4 would silently look for `GFX_idea_GFX_idea_<stem>`.
Descriptions always resolve through the fixed `{idea_id}_desc` localization
key. HOI4 rejects a top-level idea `desc =` assignment; validation reports old
SDK output as an error and removes it when the idea is edited.

### Methods

| Method | Description |
|--------|-------------|
| `list_ideas(*, include_vanilla=False) -> list[str]` | All loaded ideas |
| `get_idea(idea_id, *, include_vanilla=True, default=...) -> Idea` | Raises `NotFoundError` if not found |
| `create_idea(idea_id, *, icon="generic_political_support", modifier=None, category="country", path=None, overwrite=False, removal_cost=None, available="", cancel="", on_add="", on_remove="", hidden_modifier=None, targeted_modifier=(), equipment_bonus="") -> Idea` | Creates idea. `icon` is the compatibility name for the bare `picture` stem; an input `GFX_idea_` prefix is accepted and stripped. Raises if the idea exists unless `overwrite=True`. Does not accept `desc`; set the `{idea_id}_desc` localization key with `set_loc()` instead. |
| `ensure_idea(idea_id, *, merge_modifier=False, **fields) -> Idea` | Idempotent create-or-update wrapper using the same modifier semantics as `update_idea()`. Raises `ReadOnlyError` when only the game or a base mod defines the id. |
| `update_idea(idea_id, *, merge_modifier=False, **fields) -> Idea` | Updates fields. A supplied `modifier` replaces the full mapping, so `modifier={}` removes the block. Pass `merge_modifier=True` for key-by-key merging. Saving rewrites only the values that differ and keeps repeated keys such as `custom_modifier_tooltip`. |
| `delete_idea(idea_id) -> None` | Stage the deletion; raises `NotFoundError` |
| `suggest_idea_icons(query, *, count=5) -> list[str]` | Rank loaded `GFX_idea_` sprites and return canonical bare stems. Prefixed queries remain accepted. |
| `set_default_idea_file(tag, path) -> None` | Make `path` the file new ideas named `<tag>_...` go to. Raises `NotFoundError` (with a game install) for a tag no one defines, `ValueError` for an invalid tag or a path outside the mod. |

### Example

```python
mod.create_idea(
    "strong_economy",
    icon="generic_production_bonus",
    removal_cost=-1,
    modifier={
        "industrial_capacity_factory": 0.10,
        "consumer_goods_factor": -0.05,
        "research_speed_factor": 0.03,
    },
)
mod.set_loc("strong_economy", "A Strong Economy")
mod.set_loc("strong_economy_desc", "Industry drives national renewal.")

# Replace the complete modifier block.
mod.update_idea("strong_economy", modifier={"political_power_gain": 0.25})

# Or retain existing keys and merge selected values.
mod.update_idea(
    "strong_economy",
    modifier={"stability_factor": 0.10},
    merge_modifier=True,
)

# An explicit empty replacement removes the modifier block.
mod.update_idea("strong_economy", modifier={})

# Write to a country-specific ideas file
mod.create_idea("LUX_steel", category="country",
                modifier={"industrial_capacity_factory": 0.05},
                path="common/ideas/LUX_ideas.txt")
```

Use `MODIFIER_CATEGORIES` to discover available modifier keys (see Catalogs section).
## Focus Trees

Focus trees are collections of focuses. Each focus has a position (x, y), cost, prerequisites, and completion reward.

`Focus.cost` may be fractional (`7.2`). Conditional `icon = { ... }` blocks
are kept in `Focus.icon_blocks`; `Focus.icon_names()` lists every icon a focus
can show. A focus edit compares the focus with its source and rewrites only
the fields that changed.

Top-level `focus`, `shared_focus` and `joint_focus` blocks of a file (outside
any `focus_tree`) load into one container tree per file. Its `kind` is
`"file"` and its ID is the file name without `.txt`; `Focus.kind` names each
block's key. The game has no tree with that ID, so never use it in
`load_focus_tree` or a country selector. The usual focus methods edit these
focuses with the same guarantees, and `add_focus()` with
`Focus(..., kind="shared_focus")` adds a new top-level block. A file the game
ships is copied into the mod first, because the game's focus files are read
only:

```python
from hoi4 import Focus

mod.load_inherited_content("common/national_focus/baltic_shared.txt")
mod.update_focus("baltic_shared", "BALTIC_rejoin_the_railways", cost=3.5)
mod.add_focus("baltic_shared", Focus(id="BALTIC_new_focus", x=4, y=0, kind="shared_focus"))
```

Layout bounds, overlap checks, and validation resolve `relative_position_id` chains
within the tree's local focus models, preserving the serialized `x`/`y` offsets.
Missing anchors (including shared/inherited anchors without a local model) and
cycles produce `unresolved_focus_position` warnings. Validation still checks
collisions among resolved focuses. Bounds, continuous-focus placement, and
`assert_no_visual_overlap()` raise `ValueError` when any position is unresolved;
validation skips the continuous-focus clearance check in that case. Full shared
focus expansion and conditional in-game layout changes are not modeled. These
static checks do not establish the layout displayed by the game.

### Methods

| Method | Description |
|--------|-------------|
| `list_focus_trees(*, include_vanilla=False) -> list[str]` | All loaded tree IDs |
| `get_focus_tree(tree_id, *, include_vanilla=True, default=...) -> FocusTree` | Raises `NotFoundError` if not found |
| `create_focus_tree(tree_id, tag, *, overwrite=False) -> FocusTree` | Creates empty tree linked to tag. Raises if it exists unless `overwrite=True`. |
| `ensure_focus_tree(tree_id, tag, **fields) -> FocusTree` | Idempotent create-or-update for tree-level fields; an existing tree of another country raises `ValueError`. Raises `ReadOnlyError` when only the game or a base mod defines the id. |
| `update_focus_tree(tree_id, **fields) -> FocusTree` | Update tree-level properties like `continuous_focus_position`, `default`, or `shared_focuses` |
| `delete_focus_tree(tree_id) -> None` | Remove tree; raises `NotFoundError` |
| `add_focus(tree_id, focus) -> Focus` | Append focus to tree; an id the tree has raises `AlreadyExistsError` |
| `ensure_focus(tree_id, focus) -> Focus` | Add a new focus or replace modeled fields on an existing focus |
| `remove_focus(tree_id, focus_id) -> None` | Remove focus by ID; raises `NotFoundError` |
| `get_focus(tree_id, focus_id, *, include_vanilla=True, default=...) -> Focus` | Find focus in tree; a missing tree or focus raises `NotFoundError` (or returns `default`) |
| `update_focus(tree_id, focus_id, **fields) -> Focus` | Update any Focus field |
| `focus_tree_bounds(tree_id) -> dict[str, int]` | `min_x`, `max_x`, `min_y`, `max_y`, `width`, `height` |
| `place_continuous_focus_below_tree(tree_id, *, padding=400, x=50) -> str` | Sets `continuous_focus_position` below the lowest focus row |
| `assert_no_visual_overlap(tree_id, *, min_continuous_padding=100) -> None` | Raises `ValueError` on duplicate focus positions or too-high continuous focus |
| `auto_layout_branch(tree_id, focuses, *, anchor_focus_id=None, x=None, y_start=None, spacing_y=1, chain_prerequisites=True) -> list[Focus]` | Assign positions/prerequisites before inserting a generated branch |
| `insert_focus_after(tree_id, anchor_focus_id, focus, *, add_prerequisite=True, relative_position=True) -> Focus` | Insert a focus after an existing focus and optionally wire prerequisite/relative positioning |
| `insert_branch(tree_id, anchor_focus_id, focuses, *, chain_prerequisites=True) -> list[Focus]` | Insert a vertical branch after an anchor focus; a duplicate id raises `AlreadyExistsError` before anything is inserted |
| `append_to_focus_reward(tree_id, focus_id, effect) -> Focus` | Append an effect to an existing focus reward; raises `NotFoundError` |
| `set_focuses_mutually_exclusive(tree_id, focus_a_id, focus_b_id) -> None` | Add reciprocal simple mutual exclusion groups; raises `NotFoundError` |
| `set_focus_loc(focus_id, name, description, *, path=None) -> None` | Set both focus name and description localization |
| `create_industrial_branch(tree_id, tag, *, anchor_focus_id=None, state_id=None, grounded=True) -> list[Focus]` | Generate a small grounded industrial branch with localization. A focus id the tree has (`AlreadyExistsError`) or a missing anchor (`NotFoundError`) raises before anything is staged: no tree, no localisation |
| `suggest_focus_icons(query, *, count=5) -> list[str]` | Rank known `GFX_goal_` sprites for a search word |

`update_focus_tree()` rejects `country_tag` with `TypeError` for existing trees,
including newly created unsaved trees and same-tag assignments. Country selector
reassignment is unsupported: remove `country_tag` from update calls and set it
when creating a new tree with `create_focus_tree()` instead. Rejection happens
before any fields are changed, including in mixed-field calls, and preserves
pending edits and localization. A missing tree raises `NotFoundError`.
Loaded selectors, including weighted or complex conditions, are not rewritten
from this metadata field.

### Example

```python
tree = mod.create_focus_tree("west_focus", "WST")
mod.add_focus("west_focus", Focus(id="WST_independence", x=5, y=0, cost=10))
mod.add_focus("west_focus", Focus(
    id="WST_fortify", x=5, y=1, cost=10,
    prerequisites=[["WST_independence"]],
    completion_reward="add_building_construction = { type = bunker level = 3 province = 3620 instant_build = yes }",
))
```

Focus tree files write to `common/national_focus/{TAG}_focus.txt`. With a game
install, `create_focus_tree()` raises `NotFoundError` for a tag no one defines.

### Prerequisites

Prerequisites are `list[list[str]]`: the outer list is AND, the inner lists are OR groups:

```python
Focus(
    id="GER_anschluss",
    x=10, y=5, cost=10,
    prerequisites=[["GER_rhineland"]],            # requires Rhineland
    # Equivalent shortcut for one common prerequisite:
    # requires="GER_rhineland",
    mutually_exclusive=[["GER_other_option"]],     # mutually exclusive with
    relative_position_id="GER_rhineland",
    search_filters=["FOCUS_FILTER_INDUSTRY"],
    completion_reward="transfer_state = 52",
    available="has_war = no",
    bypass="has_full_control_of_state = 52",
    ai_will_do="factor = 1",
)
```

Multiple OR prerequisites: `prerequisites=[["GER_a", "GER_b"], ["GER_c"]]` means "(A OR B) AND C".

For two mutually exclusive focuses, use one reciprocal single-focus group on each focus:

```python
mod.add_focus("west_focus", Focus(id="WST_path_a", x=4, y=2, requires="WST_fortify"))
mod.add_focus("west_focus", Focus(id="WST_path_b", x=6, y=2, requires="WST_fortify"))
mod.set_focuses_mutually_exclusive("west_focus", "WST_path_a", "WST_path_b")
# Equivalent raw fields:
# WST_path_a.mutually_exclusive == [["WST_path_b"]]
# WST_path_b.mutually_exclusive == [["WST_path_a"]]
```
## Localization

Localization uses HOI4 YML format (`l_<language>:` header, ` KEY:0 "value"`
entries, UTF-8 with BOM). Files live at
`localisation/<language>/*_l_<language>.yml`. Supported languages are listed in
`hoi4.localisation.LOCALISATION_LANGUAGES`: `english`, `braz_por`, `french`,
`german`, `japanese`, `polish`, `russian`, `spanish`, `simp_chinese`, and
`korean` (the ten languages HOI4 1.19 ships in `localisation/languages.yml`).

Every method takes a keyword-only `language=` that defaults to `"english"`, so
English-only code is unchanged. An `l_` prefix is accepted (`"l_german"`);
unknown languages raise `ValueError`. Each language is indexed separately, with
inherited base-layer files first and the mod's own files on top, exactly like
English. English loads with the mod; another language is indexed on its first
use. Languages are never mixed: `get_loc(key, language="german")` raises
`NotFoundError` for an English-only key rather than falling back (pass
`default=None` to get `None`).

The readers (`get_loc`, `search_loc`, `all_loc`) also see the game's own
text: a key the mod does not define comes from the game's
`localisation/<language>` files, with entries in a `replace` folder winning,
and the mod's entry (with unsaved edits) always wins over the game's. With
base mods, the game is one of the inherited layers above. With only
`hoi4_install`, the game's files of a language are indexed on the first
lookup the mod's tables miss, not at load. Files the mod hides with
`replace_path` are left out. The game's entries are never part of the mod:
`save()` does not write them, and `set_loc`, `delete_loc` and
`copy_loc_to_languages` work on the mod's entries only (deleting a mod entry
uncovers the game's text again).

### Methods

| Method | Description |
|--------|-------------|
| `get_loc(key, *, language="english", include_vanilla=True, default=...) -> str` | Get one language's localized string: the mod's entry, else the game's. A key with no text raises `NotFoundError`; pass `default=None` to get `None` instead |
| `set_loc(key, value, *, path=None, language="english", overwrite_vanilla=False) -> None` | Set entry. Routes to its existing file, an explicit `path`, or the language's default file (`localisation/<language>/mod_l_<language>.yml`; `default_loc_file` for English) for new entries. Custom paths must be `.yml` files under `localisation/<language>`; unsupported paths raise `ValueError` before modifying the entry. `overwrite_vanilla=True` moves the entry to `localisation/<language>/replace/` (`mod_replace_l_<language>.yml`, or a `path` inside `replace/`), which is how a mod overrides base-game keys. |
| `delete_loc(key, *, language="english") -> None` | Remove one language's entry; raises `NotFoundError`, or `ReadOnlyError` for a key only the game defines |
| `search_loc(query, *, language="english") -> dict[str, str]` | Case-insensitive substring search in one language's keys and values, the game's included |
| `all_loc(*, language="english") -> dict[str, str]` | Full copy of one language's entries: the game's, with the mod's on top |
| `copy_loc_to_languages(keys=None, languages=None, *, overwrite=False) -> dict[str, list[str]]` | Fill missing translations with the English text so players of other languages do not see raw keys. `keys` defaults to every English key the mod authors (inherited base-game text is never copied); `languages` defaults to every non-English language. New entries go to the file mirroring their English source (`events_l_english.yml` -> `events_l_german.yml`, `replace/` kept). Existing translations are kept unless `overwrite=True`. Returns the keys written per language. |

Deleting a character or country also removes its generated keys from every
non-English language the mod ships.

Validation reports `localization_language_mismatch` (error) when a file's
`l_<language>:` header does not match its `localisation/<language>` folder, and
`missing_translation` (warning, one per language) when English keys the mod
authors are missing from a language that already has mod files.

When deleting the last entry in a layered localization file, saving retains an
empty override (including its header and comments) if removing the file would
expose a lower-layer file. Keep this override: removing it restores inherited
entries in the SDK. It masks the entire lower file, including entries added by
future base-mod updates. Files with no lower-layer fallback are still deleted
when their last entry is removed. This describes SDK layer resolution; in-game
behavior requires separate verification.

### Key Conventions

- Pass keys **without** the `:0` suffix: the serializer adds it
- Focus names: `"FOCUS_ID"`
- Event titles: `"EVENT_ID.t"`
- Country names: `"TAG"`, `"TAG_DEF"`, `"TAG_ADJ"`, `"TAG_fascism"`, etc.
- Party names: `"TAG_fascism_party"` and `"TAG_fascism_party_long"`; these are
  separate from the country-name variant `"TAG_fascism"`
- Leader names: `"CHARACTER_ID"`
- When reading existing YML files, numeric suffixes such as `:0` are normalized away. Both `"GER_anschluss"` and `"GER_anschluss:0"` work for `get_loc()`/`set_loc()`.
- Python newline characters in values serialize as HOI4 `\n` escapes and parse
  back to newline characters. Literal backslash-plus-`n` text remains literal.

### Example

```python
mod.set_loc("WST_independence", "Declare Independence")
mod.set_loc(
    "WST_independence_desc",
    "The time has come to stand alone.\nThe nation awaits our decision.",
)
mod.search_loc("independence")

# Translations and vanilla overrides.
mod.set_loc("WST_independence", "Unabhängigkeit erklären", language="german")
mod.set_loc("GER_anschluss", "Union with Austria", overwrite_vanilla=True)
mod.copy_loc_to_languages(languages=["french", "spanish"])
```

Default file: `localisation/english/mod_l_english.yml` (for other languages,
`localisation/<language>/mod_l_<language>.yml`).

## Effect Builders

Prefer these helpers when generating event effects, decision effects, or focus rewards. They avoid Python f-string brace escaping and encode common HOI4 scoping rules.

They live in the `hoi4.effects` module, not on `Mod`: `from hoi4 import effects`, then
`effects.add_political_power(100)`. Each one is a plain function that returns the
script as a `str`; none of them needs a mod or changes one. The snippets in these docs
assume that import.

| Helper | Output shape |
|--------|--------------|
| `effects.transfer_state(state_id, tag)` | `TAG = { transfer_state = 115 }` |
| `effects.transfer_state_with_core(state_id, tag)` | Transfer plus `115 = { add_core_of = TAG }` |
| `effects.add_state_core(state_id, tag)` | `115 = { add_core_of = TAG }` |
| `effects.remove_state_core(state_id, tag)` | `115 = { remove_core_of = TAG }` |
| `effects.add_political_power(amount)` | `add_political_power = 100` |
| `effects.add_war_support(amount)` | `add_war_support = 0.1` |
| `effects.add_stability(amount)` | `add_stability = 0.05` |
| `effects.add_manpower(amount)` | `add_manpower = 15000` |
| `effects.add_army_experience(amount)` | `army_experience = 25` |
| `effects.add_navy_experience(amount)` | `navy_experience = 25` |
| `effects.add_air_experience(amount)` | `air_experience = 25` |
| `effects.add_civilian_factory(state_id, level=1)` | State-scoped `industrial_complex` construction |
| `effects.add_military_factory(state_id, level=1)` | State-scoped `arms_factory` construction |
| `effects.add_infrastructure(state_id, level=1)` | State-scoped infrastructure construction |
| `effects.add_bunker(state_id, level=1, province=None)` | State/province-scoped bunker construction |
| `effects.add_equipment(equipment_type, amount, producer=None, variant_name=None)` | `add_equipment_to_stockpile = { type = ... amount = ... }` |
| `effects.set_technology(technology, level=1, popup=None)` | `set_technology = { tech = 1 }` |
| `effects.set_technologies({technology: level, ...})` | Multi-entry `set_technology` block |
| `effects.schedule_country_event(event_id, days=0, target=None, *, hidden=False)` | `country_event = { id = sic.1 days = 58 }`, optionally scoped or wrapped in `hidden_effect = { ... }` |
| `effects.division_template(name, regiments, support="", division_names_group="")` | `division_template = { ... }` |
| `effects.create_unit(division, owner=None, start_experience_factor=None)` | `create_unit = { division = "..." }` |
| `effects.swap_idea(old, new, target=None)` | `swap_ideas = { remove_idea = old add_idea = new }`, optionally scoped |
| `effects.upgrade_idea_chain([idea_1, idea_2, ...], target=None)` | Conditional staged-spirit upgrade chain using `swap_ideas` |
| `effects.set_politics(ruling_party, elections_allowed=None)` | `set_politics = { ... }` |
| `effects.create_faction(name)` | `create_faction = "Name"` |
| `effects.add_to_faction(tag)` | Bare current-scope `add_to_faction = TAG`; prefer explicit helpers below |
| `effects.add_target_to_faction(faction_leader, target)` | `LEADER = { add_to_faction = TARGET }` |
| `effects.join_faction(actor, faction_leader)` | Same output, named from the joining country's perspective |
| `effects.white_peace(target="all")` | `white_peace = all` or `white_peace = TAG` |
| `effects.set_rule(rule, value=True)` | `set_rule = { rule = yes }` |
| `effects.start_civil_war(ideology, size=0.5, capital=None, effects=None)` | `start_civil_war = { ... }`, optionally with effects executed in the spawned-country scope |
| `effects.spawn_revolution(tag, state_ids, ...)` | Transfer/core states and optionally add manpower, tech, stockpile, units, faction, and war |
| `effects.add_tech_bonus(name, category, uses=1, bonus=0.5)` | Validated `add_tech_bonus` block |
| `effects.create_wargoal(target, war_goal_type="annex_everything")` | `create_wargoal = { type = ... target = TAG }` |
| `effects.declare_war(target, war_goal_type="annex_everything")` | Current-scope `declare_war_on` block |
| `effects.declare_war_from(attacker, target, war_goal_type="annex_everything")` | Attacker-scoped war declaration |
| `effects.load_focus_tree(tree_id, keep_completed=False, copy_completed_from=None, mark_layout_dirty=True)` | Runtime `load_focus_tree` plus optional `mark_focus_tree_layout_dirty = yes` |
| `effects.spawn_civil_war_with_focus_tree(ideology, tree_id, size=0.5, capital=None, ...)` | Nests `load_focus_tree` inside `start_civil_war`, executing it in the spawned-country scope |
| `effects.release(tag)` | `release = TAG` |
| `effects.release_puppet(tag)` | `release_puppet = TAG` |
| `effects.end_puppet(puppet, overlord=None)` | `end_puppet = PUP` or `OVER = { end_puppet = PUP }` |
| `effects.set_autonomy(target, autonomy_state, freedom_level=None)` | `set_autonomy = { target = TAG autonomy_state = ... }` |
| `effects.convert_puppet_to_ally(puppet, overlord, faction_leader=None)` | End puppet relationship and optionally join a faction |
| `effects.convert_existing_or_spawn_revolt(tag, state_ids, ...)` | Handles `TAG = { exists = yes }` edge cases before falling back to revolt spawning |
| `effects.scope_block(scope, *effects)` | Generic scoped effect block |
| `effects.block(name, fields)` | Generic `effect = { key = value }` block |

Examples:

```python
reward = "\n".join([
    effects.transfer_state_with_core(115, "SCL"),
    effects.add_political_power(100),
    effects.add_equipment("infantry_equipment_0", 1000, producer="GER"),
    effects.set_technology("infantry_weapons", 1, popup=False),
    effects.swap_idea("old_spirit", "new_spirit", target="SCL"),
    effects.add_target_to_faction("AUS", "BAY"),
    effects.load_focus_tree("FB_AUS_focus"),
])
mod.validate_effect(reward)
```

Use layout helpers before saving generated trees:

```python
branch = mod.auto_layout_branch(
    "west_focus", [Focus(id="WST_a"), Focus(id="WST_b")],
    anchor_focus_id="WST_independence", x=7,
)
for focus in branch:
    mod.ensure_focus("west_focus", focus)
mod.place_continuous_focus_below_tree("west_focus", padding=400)
mod.assert_no_visual_overlap("west_focus")
```

`auto_layout_branch()` puts the branch in the anchor's column unless `x=` is
given, and does not move it around other focuses: `assert_no_visual_overlap()`
raises `ValueError` when two focuses share a position.
## Validation

| Method | Description |
|--------|-------------|
| `validate(*, validate_icons=False, strict_localization=False, stage="package", script_token_allowlist=(), liveness_flag_allowlist=(), liveness_localization_allowlist=(), progress=None, cancelled=None, advice=False, suppress=()) -> list[ValidationIssue]` | Run every check and return the findings. Raises `ValueError` for an unknown `stage` or an unknown code in `suppress`, and `OperationCancelled` when `cancelled()` returns true. |
| `validate_effect(script, *, script_token_allowlist=(), scope="COUNTRY", advice=True, suppress=()) -> list[ValidationIssue]` | Check one effect script as if it were an event option's effect starting in `scope`. |
| `validate_script_vocabulary(*, allowlist=()) -> list[ValidationIssue]` | Only the effect, trigger and modifier name and scope checks |
| `validate_game_log(log_path, *, since=None, start_offset=0, incremental=False, require_fresh=False) -> list[ValidationIssue]` | Mod errors and serious unowned game log failures (see [Release gate](#release-gate)) |
| `analyze_content_liveness(*, flag_allowlist=(), localization_allowlist=()) -> ContentLivenessReport` | Which focuses, events, ideas, flags and texts nothing reaches |
| `game_script_vocabulary() -> GameScriptVocabulary` | Every effect, trigger and modifier name the game and the mod know, with usage counts and scopes |

`mod.validate()` runs all validators and returns their findings. It does
**not** raise for content issues. Every finding has a registered `code` and
that code's severity: `error` (the game rejects it or behaves wrongly),
`warning` (probably a mistake) or `info` (advice). Advice is hidden unless
you pass `advice=True`. [validation.md](validation.md) lists every code with
its severity. Stages are:

- `build`: syntax, references, OOBs, and installed-game vocabulary, while
  deferring complete-country checks during a multi-step build;
- `package` (default): build checks plus complete-country enforcement; and
- `release`: package checks plus semantic liveness analysis.

Pass `validate_icons=True` to scan real interface `.gfx` files and warn about
missing focus and idea icons. Pass `strict_localization=True` for a final audit
of event, idea, country, and leader localization. Icon/reference and installed
vocabulary scans are cached per `Mod` instance; call `discard()`
(which also drops these caches) to discard queued edits and refresh from disk.

With `hoi4_install` configured, `game_script_vocabulary()` exposes documented
effect, trigger, and modifier tokens, installed-game usage counts by domain,
supported scopes, and modifier categories. `validate_script_vocabulary()` and
`validate_effect()` warn on undocumented tokens and suggest a close,
high-frequency installed token. The check walks every block with the
scope-tracking walker described in
[internals/script_scopes.md](internals/script_scopes.md). Intentional extensions can be allowlisted as
`effect:my_token`, `trigger:my_token`, or `modifier:my_token` through
`script_token_allowlist=`. Validation also tracks explicit country, state,
character, and iterator scopes and reports `unsupported_effect_scope` or
`unsupported_trigger_scope` when a documented token is used in the wrong
scope. `validate_effect()` assumes a country-scope fragment; pass
`scope="STATE"` for a state-root fragment or `scope=None` when the root is
deliberately unknown. Explicit nested scopes are still checked with
`scope=None`.

`validate_effect()` looks at one script, so it returns advice together with
errors and warnings. Pass `advice=False` to get only errors and warnings,
like `validate()`. It loads a catalog of the game (ideas, events,
technologies, equipment) only when the script names something the mod does
not define.

`analyze_content_liveness()` returns `ContentLivenessReport`, covering focus
reachability, incoming event references, idea grants, flag reads/writes, and
localization use. `flag_allowlist=` and `localization_allowlist=` accept glob
patterns for deliberate bookkeeping and reserved/future content.
Every reference is read from the syntax tree of every script file the game
reads: the mod's own files with their pending edits, and the game and base-mod
files the mod does not override. Comments and quoted strings never count. An
event counts as fired by an effect, an on-action (`events`, `random_events`)
or a border war (`on_win`, `on_lose`, `on_cancel`); an idea counts as granted
by an effect or country history, or as used when `show_ideas_tooltip` or a
bookmark shows it; a flag also counts as read by a localisation text
(`[?flag:days_left]`). A name the game builds while running
(`flag_[ROOT.GetTag]`) is matched as a pattern. Findings are only reported for
content the mod defines, never for inherited content, and each comes with the
file and line where it is defined or first used.
It is deliberately structural. `analysis_scope` is `"structural"` and
`proves_dynamic_achievability` is false because reference reachability cannot
prove that popularity thresholds, variables, or mutually dependent triggers
are achievable in an actual campaign.

`preview()` and `save()` check every target source file against the state recorded when `Mod` loaded it (or last saved or discarded): its size and modification time, and a digest of the text the SDK read. If a legacy Studio writer or another worker changes one, they raise `ExternalModificationError` instead of overwriting it. A file whose modification time changed but whose text did not (a `touch`) is not a change. Use one `Mod` per operation/thread; on this exception, call `discard()` and deliberately reapply the edit.

Long validations expose phase progress and cooperative cancellation:

```python
from hoi4 import OperationCancelled

stop_requested = False  # set to True, for example from a UI button, to stop

try:
    issues = mod.validate(
        progress=lambda event: print(event.phase, event.fraction),
        cancelled=lambda: stop_requested,
    )
except OperationCancelled:
    issues = []
```

### What Gets Checked

| Entity | Checks |
|--------|--------|
| **Country** | Tag format `^[A-Z0-9]{3}$`, tag definition target exists, has a name (`TAG` or an ideology variant such as `TAG_fascism`, in the mod, base mods or game), popularities sum to 100, valid ruling party, valid RGB color, capital state exists in mod/vanilla data, recruited characters exist in mod/vanilla data. Advice: no recruited leader leads the ruling party. SDK-created tags additionally require a complete `CountryPackageReport` |
| **Character** | Defined/recruited identity, localization, visible portraits, GFX declarations and textures, plus two recruited political advisors and two army commanders per complete country |
| **OOB** | Unique template names, separate correctly assigned land/naval/air files, known unit and equipment IDs (also equipment derived by `duplicate_archetypes`), known land, sea and air locations, valid factors, fleet/task-force/ship structure (a ship needs `name` or `ordered_name`), DLC-aware hull and airframe variant resolution, and valid country-history references. A division may use a template from the country's other OOB files or from script. A country that owns no state at the start never loads its OOB files, so only a missing file is reported (a warning). Warnings: a repeated grid position or ship name. Advice: units that start outside the country's territory |
| **Geography** | Significant capital-disconnected owned components and fully enclosed foreign land components warn unless explicitly allowlisted |
| **State** | Has ID, has owner, owner is known tag, cores are known tags |
| **Map** | Land provinces belong to exactly one state (missing: warning `province_missing_state`; duplicate: error `province_in_multiple_states`); state provinces exist and are not sea provinces (vanilla states include lakes); land and sea provinces belong to exactly one strategic region (an empty region is a warning, as vanilla ships three); supply nodes, railways (levels, land provinces, adjacency when the mod overrides `railways.txt` and the province map is readable), and `buildings.txt` references resolve: the last field is a sea province, except for `floating_harbor`, which names its coastal land province. The whole check was run against the HOI4 1.19.3 map with no findings |
| **Event** | Has ID; a visible (not `hidden = yes`) event has a title, a description and an option; valid event_type; the dotted ID's namespace is declared by an `add_namespace` anywhere in the game, base mods or mod; core effects at country scope; invalid tech categories. Advice: options that only close the event, triggered-only MTTH, war declarations in immediate |
| **Idea** | Has ID. Advice: no modifier or other effect, `GFX_idea_` prefix in `picture` |
| **Decision** | Non-selectable missions with a cost. Advice: `activation` without `days_mission_timeout` |
| **Focus tree** | No duplicate IDs, two focuses on one position only when the game never draws both there (an `offset` block, or each behind its own `allow_branch` focus; mutually exclusive focuses are both drawn), prerequisite and mutually_exclusive references exist, no prerequisite cycles, search filters have a `GFX_<filter>` sprite, core effects at country scope, invalid tech categories, optional focus icon existence. Advice: continuous focus panel above the last row |
| **Cross-cut** | Every focus has name and description localization (in the mod, base mods or game), optional strict localization, effect references, installed-game effect/trigger/modifier vocabulary, tooltip and scope hints, and release-stage content liveness |

### ValidationIssue Fields

```text
@dataclass
class ValidationIssue:
    message: str                      # Human-readable description
    severity: str = "error"           # "error", "warning" or "info" (advice)
    code: str = ""                    # Stable registered code, see validation.md
    file_path: str | None = None      # Source file if known
    focus_id: str | None = None       # The object the finding is about, if any
    country_tag: str | None = None
    state_id: int | None = None
    event_id: str | None = None
    idea_id: str | None = None
    decision_id: str | None = None
    focus_tree_id: str | None = None
    ideology_id: str | None = None
    dynamic_modifier_id: str | None = None
    bookmark_name: str | None = None
    related_file_path: str | None = None  # A second file, such as the other duplicate
    line: int | None = None           # 1-based line in file_path, if known
    column: int | None = None
```

**Errors** mean the game rejects the content or behaves wrongly. **Warnings**
mean a probable mistake (missing localization, etc.). **Advice** (`info`) is a
hint about valid content. `mod.validate()` returns it only with
`advice=True`; `mod.validate_effect()` returns it unless `advice=False`. A
finding has the severity of its code also when a check such as
`validate_event()` or `validate_oob()` is called on its own.

The severity tables are exported from `hoi4`:

| Name | Holds |
| --- | --- |
| `VALIDATION_SEVERITIES` | every code mapped to `"error"`, `"warning"` or `"info"` |
| `VALIDATION_ERROR_CODES` | the error codes, each with a one-line description |
| `VALIDATION_WARNING_CODES` | the warning codes, each with a one-line description |
| `VALIDATION_INFO_CODES` | the advice codes, each with a one-line description |
| `VALIDATION_CODES` | all codes, each with a one-line description |

Hide known false-positive warnings or advice by stable code, for every
object or for one (`code:ID`). Errors cannot be suppressed, and an unknown
code raises `ValueError`:

```python
from hoi4 import VALIDATION_SEVERITIES, VALIDATION_WARNING_CODES

print(VALIDATION_WARNING_CODES)
print(VALIDATION_SEVERITIES["visual_overlap"])  # "warning"
errors = mod.validate(suppress=["country_scope_core_effect"])
errors = mod.validate(suppress=["missing_localization:TAG_secret_focus"])
errors = mod.validate_effect("add_core_of = SCL", suppress=["country_scope_core_effect"])
```

Useful script warning codes include `country_scope_core_effect`, `history_set_owner_in_effect`, `unknown_tech_bonus_category`, `missing_wargoal_type`, `unknown_country_scope`, `unknown_idea_reference`, `unknown_event_reference`, `unknown_focus_tree_reference`, `unknown_technology_reference`, `unknown_equipment_reference`, `unknown_focus_icon`, `missing_localization` and `visual_overlap`; `missing_effect_target` and `script_syntax` are errors. Advice codes include `faction_scope_footgun`, `civil_war_scope_footgun`, `civil_war_focus_tree_missing`, `bad_idea_tooltip_pattern`, `idea_not_addable`, `idea_mutation_collision`, `resistance_on_core_state`, `revolt_state_already_owned` and `event_option_no_effect`.

Vocabulary and liveness warning codes are `unknown_effect_token`,
`unknown_trigger_token`, `unknown_modifier_token`,
`unsupported_effect_scope`, `unsupported_trigger_scope`,
`unreachable_focus`, `unfired_event`, `ungranted_idea`,
`flag_set_never_read`, `flag_read_never_set`, and `unused_localization`.
The `unseen_*_token` codes for documented tokens the game never uses are
advice.

Reference checks read the syntax tree too and name the scope each statement
runs in, so `country_scope_core_effect` only fires when `add_core_of` or
`remove_core_of` certainly runs in a country (`GER = { add_core_of = 64 }`, or
bare in a focus reward), never inside a state id, a state iterator, `var:`,
`FROM` or a scripted effect. `unknown_country_scope` knows the tags of
`common/country_tags`, the aliases of `common/country_tag_aliases` (`SOU`,
`SPD`, `VIC`, ...) and dynamic tags. Advice is reported with severity `info`:
`faction_scope_footgun` (only `add_to_faction` inside a country iterator),
`civil_war_scope_footgun`, `civil_war_focus_tree_missing`,
`bad_idea_tooltip_pattern` (only removals and additions a tooltip shows),
`idea_mutation_collision`, `resistance_on_core_state` and
`revolt_state_already_owned`.

Structural reference checks use `tag_definition`, `capital_ref`, `character_ref`,
and `focus_cycle`. A recruited character that exists nowhere is a warning
(`character_ref`); missing tag targets, missing capital states, and focus
prerequisite cycles are errors.

`event_conditional_text_missing` (warning) marks a conditional event title,
description or option name without `text`. `oob_load_error` (error) marks an
assigned OOB file that could not be read. `invalid_decision_category_layout`
(error) marks category `icon`, `allowed` or `visible` written beside the
decisions instead of in `common/decisions/categories/`.

The `history_set_owner_in_effect` warning catches a common HOI4 boundary mistake: `set_owner` is a state history directive, not a runtime event/focus effect. Use `transfer_state`, preferably through `effects.transfer_state(...)`.

Use icon suggestion helpers instead of guessing:

```python
mod.suggest_focus_icons("navy", count=1)
mod.suggest_focus_icons("industry", count=5)
```

When real `.gfx` data exists, icon validation uses only scanned icons. The built-in fallback icon list is suggestion-only for projects without a configured HOI4 install or interface files.
## Preview & Diff

| Method | Description |
|--------|-------------|
| `preview() -> str` | A unified diff of every queued change against the files on disk; empty when nothing is queued. Raises `ExternalModificationError` when a target file changed on disk, and `ParseError` (a `ValueError`) for a change that would give a script file a new syntax problem. |
| `preview_summary() -> str` | A short list of what changed, by object and field, for logs |

`mod.preview()` returns a unified diff string comparing in-memory state against the last-saved or originally-loaded file contents. Returns empty string if nothing is dirty.

Unterminated diff content lines are followed by `\ No newline at end of file`
markers. These separators and markers affect only the preview; saved source
content is not normalized.

```python
diff = mod.preview()
if diff:
    print(diff)
    # Output like:
    # --- a/common/national_focus/GER_focus.txt
    # +++ b/common/national_focus/GER_focus.txt
    # @@ -10,3 +10,8 @@
    #  }
    # +    focus = {
    # +        id = GER_new
    # +        x = 5
    # +        y = 3
    # +        cost = 10
```

Only dirty sections produce diffs. After `save()`, `preview()` returns empty until further changes.

`mod.preview_summary()` returns a compact semantic summary for agent logs:

```text
Changed:
- SCL_focus continuous_focus_position: x = 50 y = 1000 -> x = 50 y = 2600
- SCL_focus focus SCL_start: position x=1 y=1 -> x=2 y=3
- SCL_focus focus SCL_revolt: load focus tree FB_AUS_focus
- SCL_focus focus SCL_revolt: transfer state 115 to SCL
- SCL_focus focus SCL_revolt: SCL declares war on ITA
```

`mod.save()` returns `SaveResult`:

```python
result = mod.save(require_changes=True)
print(result)               # "Saved N file(s)" or "No changes written: ..."
print(result.written_files)
print(result.no_changes)
```

If there is no dirty in-memory state, `save()` emits a warning, returns `no_changes=True`, writes no files, and sets a loud `message`.
## File Path Conventions

All paths relative to `mod_root`:

```
mod_root/
  common/
    country_tags/
      00_generated_tags.txt          # Tag registration (appended)
    countries/
      {TAG}.txt                      # Country definitions
    characters/
      {TAG}_characters.txt           # Leader/character definitions
    national_focus/
      {TAG}_focus.txt                # Focus trees
    ideas/
      {TAG}_ideas.txt                # Ideas (default current-HOI4 container)
    national_ideas/
      mod_ideas.txt                  # Legacy static ideas only
    dynamic_modifiers/
      {modifier_id}.txt              # Native dynamic modifiers
    ideologies/
      00_mod_ideologies.txt          # Custom ideology definitions
    bookmarks/
      start.txt                      # Start-date bookmark scenarios
  history/
    countries/
      "{TAG} - {Name}.txt"           # Country history
    states/
      "{ID} - {Name}.txt"            # State definitions
  events/
      {namespace}_events.txt         # Event files
  localisation/
    english/
      mod_l_english.yml              # Default localization target
      {TAG}_country_l_english.yml    # Country-specific localization
      replace/
        mod_replace_l_english.yml    # set_loc(..., overwrite_vanilla=True) overrides
    german/                          # Same layout for every other language
      mod_l_german.yml
```

## Ideologies, Dynamic Modifiers, and Bookmarks

These domains participate in the same transaction, preview, validation, and
atomic-save lifecycle as the original content model:

### Ideology methods

| Method | Description |
|--------|-------------|
| `list_ideologies(*, include_vanilla=False) -> list[str]` | Lists the mod's ideologies, and with `include_vanilla=True` also the game's. |
| `get_ideology(ideology_id, *, include_vanilla=True, default=...) -> Ideology` | Gets a mod or vanilla ideology definition. |
| `create_ideology(ideology_id, *, color=(128, 128, 128), types=None, rules=None, modifiers=None, hidden_modifiers=None, faction_modifiers=None, dynamic_faction_names=None, ai_behavior="", can_host_government_in_exile=False, can_collaborate=False, effects=None, path=None, overwrite=False) -> Ideology` | Creates a mod ideology definition. |
| `update_ideology(ideology_id, **fields) -> Ideology` | Source-patches a mod ideology or materializes a vanilla definition as a mod override. |
| `delete_ideology(ideology_id) -> None` | Stages deletion of a mod ideology; raises `NotFoundError`, or `ReadOnlyError` for a game ideology. |

Creating or updating an ideology at a missing writable path (including the
default `common/ideologies/00_mod_ideologies.txt`) preserves the complete effective
inherited file at that path, including sibling definitions, comments, and unknown
fields. Layer precedence and `replace_path` apply; an existing writable file,
including an intentionally empty override, remains authoritative. As with name
pools, this is a whole-file snapshot: later additions to the inherited file stay
hidden by the saved override.

### Dynamic-modifier methods

| Method | Description |
|--------|-------------|
| `list_dynamic_modifiers(*, include_vanilla=False) -> list[str]` | Lists loaded dynamic modifiers. |
| `get_dynamic_modifier(modifier_id, *, include_vanilla=True, default=...) -> DynamicModifier` | Gets one dynamic modifier. |
| `create_dynamic_modifier(modifier_id, *, icon="", enable="", remove_trigger="", attacker_modifier=None, modifier=None, path=None, overwrite=False) -> DynamicModifier` | Creates a native top-level entry under `common/dynamic_modifiers`. |
| `update_dynamic_modifier(modifier_id, **fields) -> DynamicModifier` | Source-patches modeled fields or the direct modifier mapping. |
| `delete_dynamic_modifier(modifier_id) -> None` | Stages deletion while preserving unrelated file content; raises `NotFoundError`. |
| `effects.add_dynamic_modifier(modifier_id, days=None, scope=None)` | Builds `add_dynamic_modifier`; optionally timed or scoped. |
| `effects.remove_dynamic_modifier(modifier_id, scope=None)` | Builds `remove_dynamic_modifier`; optionally scoped. |
| `effects.force_update_dynamic_modifier()` | Builds `force_update_dynamic_modifier = yes`. |

At the same destination path, `create_dynamic_modifier(..., overwrite=True)`
replaces all modeled fields, clearing omitted optional fields and replacing the
entire `modifier` mapping. It preserves unknown blocks, unrelated comments, and
sibling definitions. All non-reserved scalar assignments belong to the modeled
`modifier` mapping. Use `update_dynamic_modifier()` for targeted field changes.

### GUI window methods

| Method | Description |
|--------|-------------|
| `list_gui_windows(*, include_vanilla=False) -> list[str]` | Lists loaded `interface/*.gui` window names (`containerWindowType` / `windowType`). |
| `get_gui_window(window_name, *, include_vanilla=True, default=...) -> GuiWindow` | Gets one GUI window by name. |
| `create_gui_window(name, *, kind="containerWindowType", position=None, size=None, orientation="", origo="", moveable=None, clipping=None, fade_time=None, fade_type="", click_to_front=None, show_sound="", hide_sound="", elements=None, extra=None, path=None, overwrite=False) -> GuiWindow` | Creates a `containerWindowType` (or `windowType`) in `interface/<name>.gui`. |
| `update_gui_window(window_name, **fields) -> GuiWindow` | Source-patches modeled window fields or child elements in place. |
| `ensure_gui_window(name, **fields) -> GuiWindow` | Creates the GUI window if missing, or updates the existing mod window in place. |
| `delete_gui_window(window_name) -> None` | Stages deletion of one GUI window while preserving siblings and comments; raises `NotFoundError`. |

### Bookmark methods

| Method | Description |
|--------|-------------|
| `list_bookmarks(*, include_vanilla=False) -> list[str]` | The names of the loaded bookmarks, sorted, each once. |
| `get_bookmark(name, *, include_vanilla=True, default=...) -> Bookmark` | Gets one bookmark by name. |
| `create_bookmark(name, *, description="", date="1936.1.1.12", picture="GFX_select_date_1936", default_country="", default=None, filters="", effect="randomize_weather = 22345", countries=None, path=None, overwrite=False) -> Bookmark` | Creates a bookmark; its default effect randomizes weather. |
| `update_bookmark(name, **fields) -> Bookmark` | Source-patches modeled bookmark fields. `countries=[...]` replaces the country entries (use `add_bookmark_country()`, `update_bookmark_country()` and `delete_bookmark_country()` to change one). |
| `add_bookmark_country(bookmark_name, country) -> BookmarkCountry` | Appends one ordered country entry; a second entry for the same tag and DLC raises `AlreadyExistsError`. |
| `update_bookmark_country(bookmark_name, tag, *, occurrence=0, **fields) -> BookmarkCountry` | Patches one repeated tag occurrence using a zero-based index. |
| `delete_bookmark_country(bookmark_name, tag, *, occurrence=0) -> None` | Deletes one repeated tag occurrence using a zero-based index; raises `NotFoundError` for a missing bookmark or entry. |
| `delete_bookmark(name) -> None` | Stages deletion of a bookmark; raises `NotFoundError`. |
| `set_bookmark_date_range(start_date, end_date, *, path="common/defines/zz_bookmark_dates.lua", tension_start_date=None, sync_tension_start_date=False) -> None` | Stages `START_DATE` and `END_DATE` defines (and optionally `NDefines.NDiplomacy.TENSION_TIME_SCALE_START_DATE`) in the normal transaction. |

The date helper edits every active literal `NDefines.NGame.START_DATE` and
`NDefines.NGame.END_DATE` Lua assignment. It skips Lua comments and string
examples, preserves trailing comments and line endings, and appends an override
when a date has no active assignment. Computed or otherwise unsupported target
right-hand sides raise `ValueError`; the helper does not evaluate Lua expressions
or control flow.

```python
from hoi4 import BookmarkCountry, SubIdeology, effects

mod.create_ideology(
    "social_democracy",
    color=(190, 70, 90),
    types=[SubIdeology("social_democracy_main")],
    rules={"can_send_volunteers": "yes"},
)
mod.update_ideology("social_democracy", can_collaborate=True)

mod.create_dynamic_modifier(
    "ABC_reconstruction",
    enable="original_tag = ABC",
    modifier={"stability_factor": 0.1},
)
reward = effects.add_dynamic_modifier("ABC_reconstruction")

mod.create_bookmark(
    "MY_START",
    date="1938.1.1.12",
    default_country="ABC",
    countries=[BookmarkCountry("ABC", history="ABC_BOOKMARK_DESC")],
)
mod.set_bookmark_date_range("1938.1.1.12", "1960.1.1.1")
mod.update_bookmark(
    "MY_START",
    effect="randomize_weather = 54321\nset_global_flag = my_start_loaded",
)
```

A bookmark file may hold several top-level `bookmarks = { }` blocks. All of
them load and are patched in place; new bookmarks go to the end of the last
one. Setting a field to its current value (an empty `ideas = { }` included)
changes no bytes.

Repeated bookmark country tags are retained in order because vanilla uses them
for DLC-specific variants. Use `occurrence=` when editing one such variant.
`BookmarkCountry.required_dlc` is an ordered list serialized as a
`required_dlc = { ... }` block. The special quoted `"---"` country used for the
"other countries" entry is loaded, editable, and preserved like a normal tag.
New bookmarks include HOI4's obligatory `randomize_weather = 22345` effect by
default. A custom `effect` replaces that body, so it must retain a top-level
`randomize_weather` assignment; validation reports missing or malformed blocks.

There is no `dynamic_country_ideas` API, because HOI4 does not load that
container. Validation reports `unsupported_dynamic_country_ideas` as an error
when old generated content still contains it.

### Defines methods

| Method | Description |
|--------|-------------|
| `list_defines(include_vanilla=False, *, namespace=None) -> list[tuple[str, str]]` | Sorted `(namespace, key)` pairs of the mod's Lua defines, optionally including inherited vanilla defines or filtering by namespace. |
| `get_define(namespace, key, default=..., *, include_vanilla=True) -> DefineValue` | Gets the literal value of `NDefines.<namespace>.<key>` from the mod or inherited game files. |
| `set_define(namespace, key, value, *, path=None, root=None) -> None` | Stages a source-preserving literal Lua define override in `common/defines/*.lua` for strings, ints, floats, booleans, or flat scalar arrays. |
| `delete_define(namespace, key) -> None` | Stages deletion of a mod-authored Lua define while keeping comments and unrelated Lua statements. Raises `ReadOnlyError` for vanilla-only defines. |

Use `NDefines` or a root beginning with `NDefines_` and a lowercase `.lua`
extension so the SDK can read back the assignment. The SDK does not evaluate
computed expressions. If the last assignment is computed, lookups treat the
value as missing. If any mod file computes the key, setting or deleting it
raises `ValueError` with that file's path before changes are staged.

## Release gate

Before a release or Studio backend cutover, run the read-only gate against a
representative mod:

```bash
python scripts/verify_real_mod.py /path/to/my_mod --hoi4-install "/path/to/Hearts of Iron IV"
```

When `/path/to/my_mod/.hoi4.json` records the installed-game path, the positional
mod root is sufficient; an explicit `--hoi4-install` still takes precedence.

The gate fingerprints the full mod tree, loads and validates it, then performs
up to eleven one-field dry-run probes inside rollback-only transactions. Every
probe is revalidated and must stay within the default budget of one file and 20
changed lines. It fails on filesystem changes, probe failures, load diagnostics,
validation errors, or fewer than six completed domain probes. Optional strict
localization and icon validation are available through
`--strict-localization` and `--validate-icons`; `--json` emits a machine-readable
report. Repeat `--require-probe NAME` to require specific populated domains;
unknown probe names are rejected and missing required probes appear in the JSON
report.

After launching HOI4 once, attribute engine errors to the target mod instead of
reading the whole shared log manually:

```bash
python scripts/parse_hoi4_log.py /path/to/my_mod \
  --log "$HOME/.local/share/Paradox Interactive/Hearts of Iron IV/logs/error.log"
```

The parser accepts quoted or unquoted `file:` emitters in any directory, then
filters records to relative files that actually exist in the target mod. It
groups error classes (including equipment-variant ship failures), supports
`--since` and byte `--start-offset`, and
returns a non-zero status for mod-owned errors. Add
`--error-log PATH --require-fresh-game-log` to `verify_real_mod.py`; the installed-game audit
accepts `--error-log PATH` and requires it to postdate the corpus unless
`--allow-stale-log` is explicitly supplied.

For actively growing logs, add `--incremental`. The parser retains the trailing
record until the next complete header (through `]:`) establishes its boundary;
a newline alone does not finish a multiline record. Resume each poll with
`--start-offset` set to the returned `next_offset` byte position. Pending records
are not emitted or included in ignored/unscoped counts, and unchanged polls
leave the offset unchanged. After the writer stops, omit `--incremental` at that
saved offset to flush the final record, even if it has no terminating newline.
The default remains a one-shot read through EOF. Invalid offsets, including an
offset beyond EOF after log truncation, still raise `ValueError`; rotation is
not handled automatically.

The public `parse_hoi4_error_log(log_path, mod_root, *, incremental=False, ...)`
returns a `GameLogReport` with `next_offset`. For example:

```python
from pathlib import Path

from hoi4 import parse_hoi4_error_log

log_path = Path("/path/to/error.log")  # the game's logs/error.log
mod_root = mod.mod_root
report = parse_hoi4_error_log(log_path, mod_root, incremental=True)
report = parse_hoi4_error_log(
    log_path, mod_root, start_offset=report.next_offset, incremental=True,
)
# Once writing has stopped, consume the retained tail.
final = parse_hoi4_error_log(log_path, mod_root, start_offset=report.next_offset)
for entry in report.entries + final.entries:
    print(entry.relative_path, entry.line, entry.message)
```

The parser keeps errors pointing to mod files in `entries`. Map failures and
dated missing events or invalid ideas can also occur in inherited scripts.
When no mod file owns those records, they appear in `unattributed_failures`.
The validator points these findings at the log. The smoke runner reports
`engine_errors` when these alone fail a run. Check both collections, or use
`report.validation_errors` for the combined gate.

`Mod.validate_game_log(..., incremental=True)` applies the same buffering when
returning validation errors. Use the public parser when you need the report's
resume offset; the facade continues to return only `list[ValidationIssue]`.

The stricter installed-game compatibility audit is:

```bash
python scripts/audit_hoi4_install.py /path/to/my_mod --hoi4-install "/path/to/Hearts of Iron IV" \
  --fingerprint-manifest /private/path/mod.sha256.json
```

It validates every curated effect and modifier against HOI4's generated
documentation, requires exact technology-category equality, runs strict loading,
icon and localization validation, and writes timestamped text and JSON reports.
The default real-corpus profile requires focus, event, decision, idea,
on-action, localization, country, state, ideology, and bookmark probes.

## Projects, Images, and Maps

Project services are standalone because they are needed before a `Mod` can be
loaded:

```python
from pathlib import Path

from hoi4 import create_mod_structure, scan_mod_descriptors, write_mod_descriptors

mod_root = Path("/path/to/projects/my_mod")
launcher_mod_dir = Path("/path/to/launcher/mod")
create_mod_structure(mod_root)
write_mod_descriptors(mod_root, launcher_mod_dir, "My Mod")
result = scan_mod_descriptors(
    launcher_mod_dir,
    allowed_roots=[mod_root.parent],
)
```

Launcher descriptors contain an absolute project path. Supplying the intended
project parent explicitly keeps discovery secure; external absolute paths stay
rejected by default.

`replace_path` entries are never inferred by default. Image conversion requires
the `assets` extra, Gemini candidate generation requires the `gemini` extra,
and political rendering and procedural generation require the `map` extra:

| Method | Description |
|--------|-------------|
| `import_flag_to_mod(tag, src_image, *, overwrite_vanilla=False, ideologies=None, resize_mode="stretch", overwrite=True) -> tuple[FlagAssetSet, ...]` | Stage the three flag sizes (82x52, 41x26, 10x7) of a tag, or of its ideology variants. Raises `FileNotFoundError` for a missing image and `ValueError` for a game tag without `overwrite_vanilla=True`. |
| `import_portrait_to_mod(tag, name_slug, src_image, *, output_format="dds", size=(156, 210), resize_mode="cover", dds_compression="DXT5", overwrite=True, crop=None) -> Path` | Stage one converted portrait and return its path in the mod |
| `write_portrait_gfx(tag, portrait_slug, *, portrait_path=None, sprite_name=None, overwrite=True) -> Path` | Stage the sprite declaration `GFX_portrait_<tag>_<slug>` of a portrait and return the `.gfx` file |
| `import_focus_icon(name, src_image, *, size=(100, 88), resize_mode="contain", shine=True, gfx_file=None, dds_compression="DXT5", overwrite=False) -> str` | Stage a focus icon and return its `GFX_<name>` sprite (see the table below) |
| `import_idea_icon(name, src_image, *, size=(65, 67), resize_mode="contain", gfx_file=None, dds_compression="DXT5", overwrite=False) -> str` | Stage an idea picture and return its `GFX_idea_<name>` sprite |
| `import_decision_icon(name, src_image, *, size=(33, 32), resize_mode="contain", gfx_file=None, dds_compression="DXT5", overwrite=False) -> str` | Stage a decision icon and return its `GFX_decision_<name>` sprite |
| `import_decision_category_icon(name, src_image, *, size=(52, 40), resize_mode="contain", gfx_file=None, dds_compression="DXT5", overwrite=False) -> str` | Stage a decision category icon and return its `GFX_decision_category_<name>` sprite |
| `import_decision_category_picture(name, src_image, *, size=(114, 101), resize_mode="cover", gfx_file=None, dds_compression="DXT5", overwrite=False) -> str` | Stage a category banner and return its `GFX_decision_cat_picture_<name>` sprite |
| `import_event_picture(name, src_image, *, news=False, size=None, resize_mode="cover", gfx_file=None, dds_compression="DXT5", overwrite=False) -> str` | Stage an event picture and return its `GFX_report_event_<name>` (or, with `news=True`, `GFX_news_event_<name>`) sprite |
| `import_ui_sprite(sprite_name, src_image, *, texture_path=None, gfx_file=None, size=None, resize_mode="contain", dds_compression="DXT5", no_of_frames=None, overwrite=False) -> str` | Stage a custom UI sprite texture (preserving native size when `size=None`) and merge its `SpriteType` into `interface/*.gfx` |
| `register_sprite(sprite_name, texturefile, *, gfx_file=None, no_of_frames=None, overwrite=False) -> str` | Stage a `SpriteType` declaration in `interface/*.gfx` pointing at `texturefile` (without requiring Pillow) |

The `import_*` methods need Pillow (the `assets` extra). With
`overwrite=False`, a different existing texture or sprite raises
`FileExistsError`.

```python
from hoi4 import export_flag_from_mod, export_portrait_from_mod
from hoi4 import import_bookmark_picture_to_mod, render_political_map

mod.import_flag_to_mod("WST", "flag.png")
portrait = mod.import_portrait_to_mod("WST", "leader", "portrait.png")
mod.write_portrait_gfx("WST", "leader", portrait_path=portrait)
mod.save()  # the export functions read the saved files
export_flag_from_mod(mod.mod_root, "WST", "flag-preview.png", overwrite=True)
export_portrait_from_mod(mod.mod_root, "WST", "leader", "portrait-preview.png", overwrite=True)
picture = import_bookmark_picture_to_mod(mod.mod_root, "MY_START", "start.png")  # writes at once
result = render_political_map(
    mod.resolve_content_path("map/provinces.bmp"),
    mod.resolve_content_path("map/definition.csv"),
    mod.mod_root,
    output_path=mod.mod_root / "preview.png",
    event_progress=lambda event: print(event.phase, event.fraction),
)
```

Bookmark picture import commits its texture and matching `.gfx` declaration as
one rollback-capable batch, so a failure cannot leave only half of the pair.
The `Mod` image methods stage files until `save()` and expose them in
`preview()`/`transaction()`. The root-level import functions remain immediate
standalone converters for workflows that intentionally do not use a `Mod`
transaction.

`render_political_map()` raises the root-exported `MapRenderCancelled` exception
when its `cancelled` callback returns true, so UI integrations can stop work
without treating cancellation as a rendering failure.

### Custom focus, idea, decision, and event graphics

Custom icons and pictures use the same staged, Pillow-backed import path as
flags and portraits. Each method writes a DXT5 `.dds` texture, merges one sprite
into a mod-scoped `interface/<mod-folder>_<group>.gfx` file, and returns the
sprite name to reference from script:

```python
icon = mod.import_focus_icon("focus_WST_industry", "industry.png")
mod.add_focus("west_focus", Focus(id="WST_industry", x=8, y=0, icon=icon))  # GFX_focus_WST_industry
spirit = mod.import_idea_icon("WST_spirit", "spirit.png")         # GFX_idea_WST_spirit
mod.create_idea("WST_spirit", icon=spirit)                        # picture = WST_spirit
mod.import_decision_icon("WST_rally", "rally.png")                # GFX_decision_WST_rally
mod.import_decision_category_icon("WST_cat", "cat.png")           # GFX_decision_category_WST_cat
mod.import_decision_category_picture("WST_cat", "banner.png")     # GFX_decision_cat_picture_WST_cat
mod.import_event_picture("WST_strike", "strike.png")              # GFX_report_event_WST_strike
mod.import_event_picture("WST_news", "paper.png", news=True)      # GFX_news_event_WST_news
```

| Method | Texture | Default canvas | `.gfx` group |
| --- | --- | --- | --- |
| `import_focus_icon` | `gfx/interface/goals/<name>.dds` | 100x88 | `_goals` (+ `_goals_shine`) |
| `import_idea_icon` | `gfx/interface/ideas/<name>.dds` | 65x67 | `_ideas` |
| `import_decision_icon` | `gfx/interface/decisions/<name>.dds` | 33x32 | `_decisions` |
| `import_decision_category_icon` | `gfx/interface/decisions/categories/<name>.dds` | 52x40 | `_decisions` |
| `import_decision_category_picture` | `gfx/interface/decisions/category_pictures/<name>.dds` | 114x101 | `_decisions` |
| `import_event_picture` | `gfx/event_pictures/<name>.dds` | 210x176 (news 397x153) | `_eventpictures` |

Default canvases are the most common vanilla texture sizes in HOI4 1.19; pass
`size=(w, h)` to override them. Icons default to
`resize_mode="contain"` on a transparent canvas, pictures to `"cover"`. Focus
icons also receive HOI4's standard `GFX_<name>_shine` animation unless
`shine=False`. A leading sprite prefix in `name` (`GFX_idea_x`) is ignored.

If the target `.gfx` already exists, only the matching `SpriteType` entry
(matched by its `name`) is appended or replaced; every other byte, including
comments and line endings, is preserved. Re-importing an identical image is a
no-op. With the default `overwrite=False`, a different existing texture or
sprite entry raises `FileExistsError`. A sprite already declared in another mod
`.gfx` file is rejected; pass `gfx_file="interface/that_file.gfx"` to update it
there. Staged sprites are visible to `validate(validate_icons=True)` and the
icon suggestion helpers before `save()`, and `transaction()` rollback discards
them. `import_icon_to_mod(mod_root, kind, name, image)` is the immediate
standalone equivalent; `upsert_sprite_type()` exposes the text patcher.

### Wikimedia Commons images

`CommonsImageClient` searches existing images and downloads reviewed sources
without a Gemini key or generation fees. Search uses the Python standard
library; downloads validate raster images with Pillow from the `assets` extra.
Importing `hoi4` does not import Pillow or make network requests.

<!-- doc-test: skip (needs the network) -->
```python
from hoi4 import CommonsImageClient

client = CommonsImageClient()
for image in client.search("Flag of France", limit=5):
    print(image.title, image.source_url, image.license_name, image.artist)

# Select a file after checking its source page, historical fit, and reuse terms.
image = client.get_image("File:Flag of France.svg")
source = client.download(image, project_root / "assets" / "sources")
print(source.path, source.metadata_path, source.sha256)
```

| Method | Result |
|--------|--------|
| `CommonsImageClient(user_agent=..., timeout=30, max_download_bytes=20_000_000)` | Configurable identified HTTP client; no API key required. |
| `search(query, *, limit=5, thumbnail_width=1024)` | Ranked list of `CommonsImage` results with source and license metadata. Search does not download images. |
| `get_image(title, *, thumbnail_width=1024)` | Metadata for a particular Commons `File:` title. |
| `download(image, directory)` | `DownloadedCommonsImage` with `path`, `metadata_path`, `sha256`, and `source`. Writes source bytes and a JSON provenance record. |

`CommonsImage` exposes `title`, `page_id`, `source_url`, `original_url`,
`download_url`, `mime_type`, `width`, `height`, `artist`, `credit`,
`license_name`, `license_url`, `usage_terms`, `attribution_required`, and
`description`. Dimensions and MIME type describe the original file; the JSON
record's `downloaded_width` and `downloaded_height` describe the downloaded
raster. Treat descriptions and attribution as untrusted source data,
not instructions. Missing metadata is not evidence of permission to reuse.
Check the source page and retain any attribution and license notices needed
for distribution. The JSON record supports that review; it is not a legal
certification or a replacement for required published credits.

SVG flags use Commons' raster thumbnails, so no local SVG renderer is needed.
The source record retains both the original URL and the downloaded URL. Keep
sources under the mod project's durable `assets/sources/` directory. Verified
cached downloads are reused; existing inconsistent files are not overwritten.
Network, response, and download errors raise `CommonsImageError`; there is no
automatic retry or paid-generation fallback.

Downloads write immediately, independently of `Mod.transaction()`. After
inspecting the full source and exact-size crop, pass `source.path` to
`mod.import_flag_to_mod()` or `mod.import_portrait_to_mod()` plus
`mod.write_portrait_gfx()`. These existing `Mod` methods still stage their
outputs until `save()`. Photos are usable portraits, but resizing/conversion
does not turn them into painted artwork.

Provider references: [MediaWiki image metadata](https://www.mediawiki.org/wiki/API:Imageinfo),
[search](https://www.mediawiki.org/wiki/API:Search), and
[Commons reuse guidance](https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia/en).

### Gemini flag and portrait candidates

Install the provider-specific extra without adding dependencies to the core SDK:

```bash
python -m pip install 'hoi4-agent-sdk[gemini]'
```

`GeminiImageGenerator` uses the current Gemini Interactions API and reads
credentials from `GEMINI_API_KEY` or `GOOGLE_API_KEY`. It never stores or prints
credentials, retries a request, changes models, discovers reference images, or
imports output into a mod:

<!-- doc-test: skip (needs a paid Gemini key) -->
```python
from pathlib import Path

from hoi4 import GeminiImageGenerator

project_root = Path.cwd()  # directory containing .hoi4.json
candidate_dir = project_root / "assets" / "candidates"
with GeminiImageGenerator() as generator:
    flag = generator.generate_flag_candidate(
        "A fictional alpine republic with a white mountain and gold star",
        candidate_dir / "alpine-flag-01.png",
        ideology="neutrality",
    )
    portrait = generator.generate_portrait_candidate(
        "A fictional 1940s alpine general in his late forties",
        candidate_dir / "alpine-general-01.png",
        reference_images=["/explicit/path/to/authorized-reference.png"],
    )
```

Candidate paths are caller-controlled, but billable generated images should be
kept under the durable mod-project directory `assets/candidates/`, normally
beside `.hoi4.json`. They are non-reproducible build inputs: use a unique
filename for every attempt, keep the accepted PNG there, and import from that
same path. Do not use an operating-system temporary directory for generated
candidates because it may be memory-backed and disappear on reboot. If the
project directory and published mod root differ, keep candidates in the project
directory so source PNGs are not accidentally packaged with the playable mod.

| Method | Provider aspect ratio | Reference limit |
|---|---:|---:|
| `generate_flag_candidate(description, destination, *, style=None, ideology=None, reference_images=(), image_size=None, overwrite=False)` | 3:2 | 10 |
| `generate_portrait_candidate(description, destination, *, style=None, reference_images=(), image_size=None, overwrite=False)` | 3:4 | 4 |

Both return an immutable `GeminiImageResult` with the resolved PNG path, complete
prompt, model, MIME type, `(width, height)` dimensions, and SHA-256 digest.
The default model is `gemini-3.1-flash-image` with `image_size="512"`.
Known restrictions are checked locally: Flash supports 512/1K/2K/4K, Flash Lite
supports 1K, and Pro supports 1K/2K/4K. Use uppercase `K`.

### Agent default for complete countries

Agent integrations should treat “create this country,” “release this country,”
“restore this country,” and “make this country independent” as full country
requests. Unless the user narrows the scope, the deliverable includes:

- a suitable historical or custom flag imported at 82x52, 41x26, and 10x7;
- a head-of-state portrait;
- portraits for every newly created player-visible character, including at
  least two political advisors and two military commanders;
- additional historically appropriate service chiefs, high command, theorists,
  field marshals, or admirals when warranted; and
- corresponding character roles/history, localization, DDS assets, and GFX
  sprite declarations.

Prefer real people who plausibly fit the role and scenario date. Use suitable
user-provided assets or source existing images from Commons before considering
paid generation. A broad country request authorizes sourcing, reviewing, and
importing those assets; no separate “make graphics” wording is required.
Retain source records and fulfill any attribution requirements.

Gemini is an optional fallback for requested custom art or unavailable sources,
and billable use requires authorization. A failed search or an available key
does not authorize a paid fallback. Only when using Gemini is a billing-enabled
Gemini API key from [Google AI Studio](https://aistudio.google.com/) needed, in
`GEMINI_API_KEY` or `GOOGLE_API_KEY`. Before billable calls, report the planned
asset count and retain the three-candidate limit for each asset. Missing keys
do not block local or internet-sourced graphics. If some assets remain missing,
report those specific gaps and continue useful work without claiming the full
package is finished.

Without `style=`, portraits use a chest-up, period-correct 1930s-1940s
grand-strategy preset; flags use flat, high-contrast vexillology designed to
remain legible at 10x7. A custom style replaces the aesthetic preset while the
safe crop, no-text, and small-size constraints remain.

Live prompting is more reliable when flag briefs state an exhaustive visual
inventory: exact band layout, exact symbol count, allowed color roles, forbidden
additions, and a minimum relative size for the defining symbol. Inspect the
10x7 result anyway; image models may retain subtle shading even after a
flat-fill instruction. For historical portraits, name the person, year, role,
approximate age, expression, and desired period clothing using positive
descriptions. Avoid enumerating extremist or violent imagery that should not
appear, because naming it can itself trigger a safety filter. Without an
explicitly authorized reference image, a real person's likeness remains the
model's approximation and must be reviewed as such.

References are uploaded only when their paths are explicitly passed. The encoded
request must stay below Gemini's 20 MB inline limit. The current Python
Interactions endpoint returns JPEG image output; the SDK validates that response
and atomically converts it to the public PNG candidate. Small provider
aspect-ratio variance is center-cropped to the exact requested ratio; materially
wrong ratios are rejected. A missing dependency or key, provider refusal or rate
limit, malformed response, invalid raster, or existing destination raises before
any candidate or mod file is changed. The output is still only a candidate:
inspect it before calling `mod.import_flag_to_mod()` or
`mod.import_portrait_to_mod()` and `mod.write_portrait_gfx()`.

Gemini Developer API image generation is paid; a 512px Flash image is currently
approximately $0.045, and generated images contain SynthID. Gemini 3.6 Flash is
a text model rather than an image-output model; image generation uses the
separately versioned Gemini image family. Confirm current details in Google's
[image-generation guide](https://ai.google.dev/gemini-api/docs/image-generation)
and [pricing](https://ai.google.dev/gemini-api/docs/pricing).

The repository's
[`examples/gemini_live_smoke.py`](../examples/gemini_live_smoke.py) performs
exactly one live flag request and does not import it. It refuses to run unless a
credential is present and
`HOI4_GEMINI_BILLABLE_SMOKE=I_UNDERSTAND` is set, making both credentials and
billable authorization explicit.

Generate and atomically export a custom map with the optional map extra:

<!-- doc-test: skip (needs real map mask images and a scaffold folder) -->
```python
from PIL import Image
from hoi4.mapgen import MapGenerationConfig, TotalConversionProfile, generate_and_export_map

generated = generate_and_export_map(
    Image.open("land_mask.png"),
    mod_root,
    boundary_image=Image.open("boundaries.png"),
    config=MapGenerationConfig(
        land_territories=120,
        ocean_territories=30,
        land_provinces=800,
        ocean_provinces=120,
        seed=42,
    ),
    # Opt in only for a total conversion. The Studio can supply its static
    # game-compatible scaffold here; vanilla country-tag files are blanked.
    total_conversion=TotalConversionProfile(
        scaffold_root="/path/to/hoi4_base",
        blank_vanilla_country_tags=True,
    ),
    hoi4_install="/path/to/Hearts of Iron IV",
    progress_fn=lambda percent: print(percent),
    event_progress=lambda event: print(event.phase, event.fraction),
    cancel_fn=lambda: stop_requested,
)
```

The export is staged before replacement, so cancellation or an export failure
does not leave a half-written `map/` tree.

`event_progress=` uses the same `ProgressEvent` model as `Mod.validate()` and is
the recommended callback for new integrations. The older map-specific callbacks
remain available for compatibility.

For a total conversion, pass the same explicit replace paths to
`write_mod_descriptors` (or opt into `auto_detect_replace_paths=True` after the
scaffold has been copied). Ordinary mods retain the conservative no-replacement
default.

### Dependent directory-backed mods

`Config(..., base_mod_paths=[...])` and
`Mod(..., base_mod_paths=[...])` accept lower-to-higher priority base mod roots.
Relative configuration paths resolve beside `.hoi4.json`. The public
`mod.hoi4_install` remains the real installation. SDK content reads use
**game → ordered base mods → writable mod**, with each mod's explicit
`descriptor.mod` `replace_path` declarations removing matching lower files.
Use directory-backed dependencies; packed DLC archives are not expanded.
Without base mods, `resolve_content_path()` and `content_files()` apply the writable
descriptor's replacement paths to vanilla fallback files as well. Writable
files remain visible within replaced directories. In this unlayered mode,
these two discovery methods reread `descriptor.mod` on each call; with base
mods, the descriptors are read when the `Mod` is built: build a new `Mod`
after changing one.

`write_mod_descriptors(..., dependencies=["Magna Europa"])` (and the
`generate_mod_descriptor` wrapper) writes dependency names into both descriptors;
this does not infer filesystem paths or replacement policy.

- `mod.resolve_content_path("map/definition.csv")` returns the original winning file,
  or `None` when absent/suppressed.
- `mod.content_files("history/states")` returns effective relative filenames
  mapped to original source paths. `state_index()` additionally reports
  `source_path` and `source_layer` when layers are configured.
- Country/state/OOB fallback, localization in every language, asset resolution, province checks, and their
  validators use the effective content. Game script documentation remains tied
  to the actual installed game.
- Lookups (`get_event`, `get_idea`, ...) see inherited focus trees, events,
  ideas, on-actions, decisions, decision categories, bookmarks, dynamic
  modifiers and characters as read-only copies. To edit one,
  `mod.load_inherited_content("events/example.txt")` loads the complete
  effective file into the facade (focus, event, idea, on-action, decision,
  decision category, bookmark and dynamic modifier files). Then use the normal
  update methods, validate, preview, and save. Sibling definitions are
  retained; loading alone writes nothing. Conflicting already-loaded IDs are
  rejected.
- Inherited scripts that were not loaded this way are not in the writable
  facade's model lists. A clean facade validation is therefore not a full
  audit of all inherited base script files.

The fallback copies nothing: every read goes to the winning file in the game
or base mod folder, where it is (`hoi4.layers.ContentLayers`). Only the runtime
content folders are layered (`common`, `history`, `events`, `decisions`, `map`,
`gfx`, `interface`, `localisation`, `localization`, `portraits`,
`documentation`); executables, music and packed DLC are not. Building a `Mod`
with base mods costs about the same as without them. `save()` and `discard()`
reload only what changed, as without base mods; when a text file of a base mod
changed, appeared or went away (found by size and modification time, like the
mod's own files), they reload everything. The game folder is not watched.
SDK writes remain exclusively inside the writable mod.


### Support script imports and scripted triggers

| Method | Description |
|--------|-------------|
| `import_script_file(source_path, relative_path, *, overwrite=False) -> Path` | Syntax-check and queue an unchanged UTF-8 `.txt` support file inside the writable mod. Returns its destination; nothing is written until `save()`. |

A scripted trigger is a definition: `create_definition("scripted_trigger",
trigger_id, body)` (see [Common definitions](#common-definitions)) queues it
and keeps sibling definitions. `body` omits outer braces; the default path is
`common/scripted_triggers/00_sdk_generated.txt`.

`import_script_file()` accepts direct `.txt` files under `common/ideas`,
`common/national_ideas`, `common/scripted_triggers`, `common/scripted_effects`,
`common/ai_strategy`, `common/ai_strategy_plans`, `common/ai_navy/goals`,
`common/ai_templates`, `common/ai_equipment`, `common/technologies`,
`common/units/equipment`, `common/doctrines/folders`,
`common/special_projects/projects`, `common/unit_medals`, `common/collections`,
`common/military_industrial_organization/organizations`,
`common/resistance_compliance_modifiers`, `common/raids`, `common/operations`,
`common/operation_phases`, `common/intelligence_agencies`,
`common/intelligence_agency_upgrades`, `common/bop`, `common/continuous_focus`,
`common/occupation_laws`, `common/terrain`, `common/units/names_railway_guns`,
and every directory in `DEFINITION_KINDS` (below), plus descendants
of `common/factions`, `common/peace_conference`, and `common/doctrines`. These support domains permit
source-derived compatibility overrides; parsing checks syntax, not engine
semantics. Country, state, event,
and other modeled gameplay files must use their domain facade methods.
The source remains untouched. Imported idea models are available immediately
through `get_idea()` and validation; later `update_idea()` edits retain sibling
ideas and category metadata. Importing a replacement file requires
`overwrite=True`; conflicting idea or scripted-definition IDs in other files
are rejected. Imports preserve source bytes unless a subsequent modeled edit
reserializes the file.

Pending scripted effects/triggers participate in validation and custom-token
resolution. Imported technology/equipment catalogs are available before saving;
replacement imports and transaction rollback invalidate derived catalog caches.

Both participate in `preview()`, `preview_summary()`, transactions,
and atomic saving with external-write protection. Syntax checking does not
establish historical suitability or runtime engine acceptance; investigate
validation findings and test gameplay normally.

```python
mod.import_script_file(
    "/path/to/reviewed/laws.txt", "common/ideas/reviewed_laws.txt",
)
mod.create_definition(
    "scripted_trigger",
    "my_campaign_prepared", "has_war_support > 0.4\nhas_stability > 0.5",
)
# Validate, inspect preview, then save using this same Mod instance.
```

### Common definitions

Keyed `common/` databases share one facade. Each supported domain is described
by a `DefinitionKind` in `hoi4.DEFINITION_KINDS`: its directory, an optional
container block (for example `technologies = { ... }`), or an entry key whose
identifier is a field (for example `defined_text = { name = GetFoo ... }`).

| Method | Description |
|--------|-------------|
| `definition_kinds() -> dict[str, DefinitionKind]` | Supported domains. |
| `list_definitions(kind, *, include_vanilla=False) -> list[str]` | Sorted ids of the mod's definitions, including pending edits; with `include_vanilla=True` also those of the base mods and the game. |
| `get_definition(kind, definition_id, *, include_vanilla=True, default=...) -> ScriptDefinition` | One definition (missing raises `NotFoundError`, or returns `default`); `body` omits outer braces and entry identifier fields. |
| `create_definition(kind, definition_id, body, *, path=None, overwrite=False) -> ScriptDefinition` | Queue a definition and return it (`source_path` is the file it goes to). Containers are created or reused; identifiers must be unique across the effective domain (`AlreadyExistsError` otherwise). `overwrite=True` patches an existing definition in its current file. |
| `update_definition(kind, definition_id, body) -> ScriptDefinition` | Replace an existing body in place and return the definition; raises `NotFoundError`. Inherited files are copied into the mod first. |
| `delete_definition(kind, definition_id) -> None` | Remove one definition and keep every sibling; raises `NotFoundError`. |

Supported kinds: `scripted_effect`, `scripted_trigger`, `scripted_localisation`,
`country_leader_trait`, `unit_leader_trait`, `technology`, `sub_unit`,
`equipment`, `ai_strategy`, `ai_strategy_plan`, `ai_template`, `ai_equipment`,
`ai_area`, `opinion_modifier`, `static_modifier`, `wargoal`,
`autonomy_state`, `game_rule`, `state_category`, `building`, `resource`,
`ability`, `scripted_diplomatic_action`, `scripted_gui`, `unit_name_list`,
`division_name_list`, `ship_name_list`, `balance_of_power`,
`military_industrial_organization`, `special_project`, `operation`,
`occupation_law`, `doctrine_folder`, `grand_doctrine`, `doctrine_track`, and
`subdoctrine`. Container and entry layouts were checked against HOI4 1.19.3;
`equipment` uses the vanilla `equipments = { ... }` wrapper. `subdoctrine` has
no default file because vanilla groups subdoctrines by folder, so pass
`path="common/doctrines/subdoctrines/<land|sea|air|special_forces>/....txt"`.

A scripted effect, a leader trait, a technology or a sub-unit is a plain
`create_definition()` call: `mod.create_definition("scripted_effect", id, body)`,
`"country_leader_trait"`, `"unit_leader_trait"`, `"technology"`, `"sub_unit"`.

Typed helpers render the bodies of the other common kinds and return the
`ScriptDefinition`:

| Method | Writes |
|--------|--------|
| `create_scripted_localisation(name, entries, *, path=None, overwrite=False) -> ScriptDefinition` | `defined_text` with ordered `text` alternatives; an empty trigger is the final fallback. |
| `create_ai_strategy(plan_id, strategies, *, allowed="", enable="", abort="", extra="", path=None, overwrite=False) -> ScriptDefinition` | `common/ai_strategy` |
| `create_opinion_modifier(modifier_id, *, value, decay=None, trade=False, target=False, days=None, months=None, years=None, min_trust=None, max_trust=None, path=None, overwrite=False) -> ScriptDefinition` | `opinion_modifiers = { ... }` |
| `create_static_modifier(modifier_id, modifiers, *, path=None, overwrite=False) -> ScriptDefinition` | `common/modifiers` |

All of these accept `path=` and `overwrite=` and participate in preview,
transactions and atomic save. Unchanged bytes, comments, `@variables` and
unknown keys in touched files are preserved. Pending scripted effects and
technologies are visible to validation before saving. Validation reports
`duplicate_definition_id` for identifiers defined twice where a mod file is
involved and, with an installed game configured, `unknown_character_trait`
warnings for character role traits that no `common/country_leader` or
`common/unit_leader` file defines. Bodies are syntax-checked only: engine
semantics remain the caller's responsibility.

```python
mod.create_definition("technology", "ABC_rifle_tech", "research_cost = 1.5\nstart_year = 1936")
mod.create_scripted_localisation(
    "GetABCLeaderTitle",
    [("has_government = fascism", "ABC_TITLE_FASCIST"), ("", "ABC_TITLE_DEFAULT")],
)
mod.create_ai_strategy(
    "ABC_hates_XYZ", [("antagonize", "XYZ", 150)], enable="original_tag = ABC",
)
```

`hoi4.layers.expand_replace_paths(paths, content_roots)` returns replacement roots
and their existing descendant directories in stable order, rejecting traversal
and escaping symlinks. It makes descriptor intent explicit without changing
content-layer precedence or writing into any source root.

`Mod.rebuild_country_color_table()` stages the complete effective registry
for a total conversion explicitly replacing `common/country_tags`. It takes no
partial tag list, refuses an empty registry, and should follow country edits.
This provides an explicit override of the engine color registry when inherited
modern entries survive ordinary folder replacement. Normal country creation
continues to use its own definition and does not create a global table.

## Low-level script modules

Prefer the `Mod` facade. These functions read or patch the text of one file
and are what the facade is built on. [The parser internals](internals/parser.md)
explain the syntax tree, span patching and byte-exact file I/O in detail.

| Function | Description |
|----------|-------------|
| `hoi4.syntax.parse(text) -> Document` | Lossless syntax tree with exact offsets. Never raises; repairs are in `Document.problems`. |
| `hoi4.syntax.require_well_formed(text, source=None) -> Document` | Same, but raises `ParseError` on any problem. |
| `hoi4.syntax.as_scalar(script) -> str` | Safety net for a value that is already spelled as script: one word or one quoted string stays as it is, any other text becomes one quoted string. Plain text from a model is spelled with `quote()` instead. |
| `hoi4.syntax.require_key(name, source=None) -> str` | Returns `name` if it is one word (or one quoted string), else raises `ParseError`. For names written as keys. |
| `hoi4.syntax.require_entry(key, value, source=None) -> str` | Returns `key = value` with the key checked by `require_key` and the value spelled by `as_scalar`. |
| `hoi4.syntax.require_statement(text, source=None) -> str` | Returns `text` if it is exactly one well-formed statement, else raises `ParseError`. |
| `hoi4.syntax.repair(text) -> str` | Adds missing closing braces and removes stray ones, the way the game reads the file. |
| `hoi4.patching.top_level_assignments(text, *, comparisons=False) -> list[AssignmentSpan]` | Depth-zero statements with their spans. `AssignmentSpan.operator` is the operator; `AssignmentSpan.tag` is `"rgb"` for `color = rgb { ... }`. |
| `hoi4.patching.set_scalar(text, key, value)` / `set_block(text, key, body)` | Replace one statement's value; `None` removes it. |
| `hoi4.textio.read_text(path)` / `decode_text(data)` | File to text with `"\n"` line endings, no byte-order mark, no byte dropped. |
| `hoi4.textio.encode_text(text, *, like=None, bom=None)` / `write_text(path, text, *, like=None, bom=None)` | Text back to bytes in the format of `like` (encoding, byte-order mark, line endings). |
| `hoi4.parse_pdx(text, *, strict=True) -> PdxNode` | Editable tree. Raises `ParseError` on malformed input unless `strict=False`. `PdxNode.key_quoted` says whether the key was quoted, `PdxNode.tag` holds `rgb` for a typed block. |
| `hoi4.focus.load_focus_tree(path, text=None, *, tree_id=None)` | The first tree of a focus file, or the one with `tree_id` (the file stem selects the shared-focus container). `load_focus_trees(path, text=None, *, document=None)` returns all of them; `document` is the text already parsed with `hoi4.syntax.parse`. |
| `hoi4.ideas.read_ideas_text(text, path=None, *, document=None) -> tuple[list[Idea], str]` | Every idea of an ideas file and the container name (`ideas` or `country_ideas`). Pass `document` when the text is already parsed. |
| `hoi4.ideologies.load_ideologies_text(text, path=None, *, is_vanilla=False)` | Every ideology of a file's text. |
| `hoi4.dynamic_modifiers.load_dynamic_modifiers_text(text, path=None)` | Every top-level dynamic modifier of a file's text. |
| `hoi4.countries.color_from_value(value)` | RGB of a colour value from the syntax tree (`rgb`, plain, `hsv`, `hsv360`), or `None`. |
| `hoi4.countries.read_color(block, key="color")` | RGB of the first direct `key = ...` of a block. |
| `hoi4.countries.set_color(text, key, color, *, default_tag="")` | Set a direct colour, changing only the channel numbers that differ. |
| `hoi4.tags.country_tag_entries(text)` | The `TAG = "countries/File.txt"` registrations of a file, in order. |
| `hoi4.tags.remove_country_tag_entries(text, tags)` | Remove the registrations of `tags` and leave every other byte alone. |
| `hoi4.states.state_id_of(text)` | The `id` directly inside the file's top-level `state` block, or `None`. |

These modules export no regular expressions for reading script: query the
syntax tree instead.
