"""Bookmark authoring."""

from __future__ import annotations

from typing import Any, Unpack

import copy
from pathlib import Path

from ..fields import BookmarkCountryFields, BookmarkFields
from ..bookmarks import (
    DEFAULT_BOOKMARK_EFFECT,
    Bookmark,
    BookmarkCountry,
    normalize_required_dlc,
    require_bookmark_country_key,
    require_bookmark_date,
)
from ..paths import (
    resolve_mod_output_path,
    safe_file_stem,
)
from ..script import (
    normalize_block_body,
)
from ..errors import AlreadyExistsError, NotFoundError, already_exists
from ._defines import DefinesLayer
from ._shared import MISSING, _D, _Missing
from ._shared import (
    _check_fields,
    _check_model,
    _require_items,
    _set_fields,
)


def _checked_bookmark_countries(method: str, countries: object) -> list[BookmarkCountry]:
    """Return copies of ``countries`` with tag and DLC names in their written form.

    It raises before anything changes, and it leaves the caller's own objects
    as they are.
    """
    checked: list[BookmarkCountry] = []
    for country in _require_items(method, "countries", countries, (BookmarkCountry,)):
        entry = copy.copy(country)
        entry.tag = require_bookmark_country_key(country.tag)
        entry.required_dlc = normalize_required_dlc(country.required_dlc)
        entry.ideas = list(country.ideas)
        entry.focuses = list(country.focuses)
        entry.touched_fields = set(country.touched_fields)
        entry.source_index = None
        checked.append(entry)
    return checked


def _missing_bookmark_country(
    bookmark: Bookmark, tag: str, occurrence: int, count: int
) -> NotFoundError:
    return NotFoundError(
        f"Bookmark '{bookmark.name}' has no entry {occurrence} for country '{tag}' "
        f"({count} entries for that tag).",
        kind="bookmark country",
        id=tag,
    )


class BookmarksLayer(DefinesLayer):
    """Bookmark authoring."""

    # ── Bookmarks ────────────────────────────────────────────────

    def list_bookmarks(self, *, include_vanilla: bool = False) -> list[str]:
        """Return the sorted names of the mod's bookmarks, each once."""
        return self._listed("bookmark", (bookmark.name for bookmark in self._bookmarks), include_vanilla=include_vanilla)

    def get_bookmark(self, name: str, *, include_vanilla: bool = True, default: _D | _Missing = MISSING) -> Bookmark | _D:
        """Return the bookmark called ``name``.

        Args:
            default: Returned instead of raising ``NotFoundError`` when it
                does not exist. Without it, a missing id raises.

        Raises:
            NotFoundError: No bookmark has this name.
        """
        own = {item.name: item for item in reversed(self._bookmarks)}
        return self._lookup("bookmark", own, name, include_vanilla=include_vanilla, default=default)

    def _mod_bookmark(self, name: str) -> Bookmark:
        own = {item.name: item for item in reversed(self._bookmarks)}
        return self._mod_definition("bookmark", own, name)

    def create_bookmark(
        self,
        name: str,
        *,
        description: str = "",
        date: str = "1936.1.1.12",
        picture: str = "GFX_select_date_1936",
        default_country: str = "",
        default: bool | None = None,
        filters: str = "",
        effect: str = DEFAULT_BOOKMARK_EFFECT,
        countries: list[BookmarkCountry] | None = None,
        path: str | Path | None = None,
        overwrite: bool = False,
    ) -> Bookmark:
        """Create a bookmark (a start date on the game's start screen); staged until ``save()``.

        Args:
            date: The start date in HOI4's ``year.month.day.hour`` format.
            picture: The sprite name of the bookmark picture.
            filters: Body of the bookmark's ``filters`` block.
            effect: Body of the ``effect`` block run when the bookmark starts.
            countries: The selectable countries. Their tags and DLC lists are
                checked and normalized.
            path: The output file. Without it, ``common/bookmarks/<name>.txt``.
            overwrite: Replace an existing bookmark of this name.

        Returns:
            The new bookmark.

        Raises:
            TypeError: ``countries`` holds something that is not a ``BookmarkCountry``; nothing changed.
            AlreadyExistsError: A bookmark of this name exists and
                ``overwrite`` is false.
            ValueError: A country tag or a DLC name is not valid, or ``path``
                is outside the mod.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("create_bookmark() requires a non-empty name")
        existing = next((item for item in self._bookmarks if item.name == name), None)
        if existing is not None and not overwrite:
            raise AlreadyExistsError(f"Bookmark '{name}' already exists")
        # Every check comes before the old bookmark goes, so a call that
        # raises leaves it as it was.
        selected_countries = _checked_bookmark_countries("create_bookmark", countries or [])
        target = (
            self._output_path(path)
            if path is not None
            else self.mod_root
            / "common"
            / "bookmarks"
            / f"{safe_file_stem(name, fallback='bookmark')}.txt"
        )
        filters = normalize_block_body(filters)
        effect = normalize_block_body(effect)
        if existing is not None:
            self.delete_bookmark(name)
        bookmark = Bookmark(
            name=name,
            description=description,
            date=date,
            picture=picture,
            default_country=default_country,
            default=default,
            filters=filters,
            effect=effect,
            countries=selected_countries,
            path=target,
        )
        self._bookmarks.append(bookmark)
        self._dirty_bookmarks.add((target, None))
        self._dirty_bookmark_files.add(target)
        self._dirty.add("bookmarks")
        return bookmark

    def update_bookmark(self, name: str, **fields: Unpack[BookmarkFields]) -> Bookmark:
        """Patch fields of a bookmark; ``path=`` moves it to another file.

        Returns:
            The updated bookmark.

        Raises:
            NotFoundError: No bookmark is called ``name``.
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        bookmark = self._mod_bookmark(name)
        _check_fields("update_bookmark", bookmark, kwargs, allow_path=True)
        if "countries" in kwargs:
            kwargs["countries"] = _checked_bookmark_countries(
                "update_bookmark", kwargs["countries"]
            )
        old_path = bookmark.path
        old_source_index = bookmark.source_index
        if "path" in kwargs:
            kwargs["path"] = self._output_path(kwargs["path"])
        if "filters" in kwargs:
            kwargs["filters"] = normalize_block_body(kwargs["filters"])
        if "effect" in kwargs:
            kwargs["effect"] = normalize_block_body(kwargs["effect"])
        _set_fields(bookmark, kwargs, allow_path=True)
        if old_path is not None and bookmark.path != old_path:
            # ``source_index`` is file-local: a moved bookmark must append in
            # its destination file instead of colliding with an existing slot.
            bookmark.source_index = None
        bookmark.touched_fields.update(key for key in kwargs if key != "path")
        if old_path is not None:
            self._dirty_bookmark_files.add(old_path)
            if bookmark.path != old_path:
                self._dirty_bookmarks.add((old_path, old_source_index))
        if bookmark.path is not None:
            self._dirty_bookmark_files.add(bookmark.path)
            self._dirty_bookmarks.add((bookmark.path, bookmark.source_index))
        self._dirty.add("bookmarks")
        return bookmark

    def add_bookmark_country(self, bookmark_name: str, country: BookmarkCountry) -> BookmarkCountry:
        """Append a country entry to a bookmark.

        Returns:
            The added entry (the object passed in, now part of the bookmark).

        Raises:
            TypeError: ``country`` is not a ``BookmarkCountry``; nothing changed.
            NotFoundError: No bookmark is called ``bookmark_name``.
            AlreadyExistsError: The bookmark already has an entry for this tag
                with the same ``required_dlc``; use ``update_bookmark_country()``.
        """
        _check_model("add_bookmark_country", country, "country", (BookmarkCountry,))
        bookmark = self._mod_bookmark(bookmark_name)
        tag = require_bookmark_country_key(country.tag)
        required_dlc = normalize_required_dlc(country.required_dlc)
        if any(
            existing.tag == tag and existing.required_dlc == required_dlc
            for existing in bookmark.countries
        ):
            raise already_exists(
                "bookmark country",
                tag,
                hint=f"Bookmark '{bookmark_name}' has an entry for it; "
                "use update_bookmark_country() to change it.",
            )
        if country.source_index is not None or any(
            existing is country
            for existing_bookmark in self._bookmarks
            for existing in existing_bookmark.countries
        ):
            entry = copy.copy(country)
            entry.ideas = list(country.ideas)
            entry.focuses = list(country.focuses)
            entry.touched_fields = set(country.touched_fields)
            entry.source_index = None
        else:
            entry = country
        entry.tag = tag
        entry.required_dlc = required_dlc
        bookmark.countries.append(entry)
        if bookmark.path is not None:
            self._dirty_bookmark_files.add(bookmark.path)
            self._dirty_bookmarks.add((bookmark.path, bookmark.source_index))
        self._dirty.add("bookmarks")
        return entry

    def update_bookmark_country(
        self,
        bookmark_name: str,
        tag: str,
        *,
        occurrence: int = 0,
        **fields: Unpack[BookmarkCountryFields],
    ) -> BookmarkCountry:
        """Patch one country entry of a bookmark (zero-based ``occurrence`` of ``tag``).

        Returns:
            The updated entry.

        Raises:
            NotFoundError: The bookmark, or that entry, does not exist.
            TypeError: A field name is unknown; nothing changed.
        """
        kwargs: dict[str, Any] = dict(fields)
        bookmark = self._mod_bookmark(bookmark_name)
        tag = require_bookmark_country_key(tag)
        matches = [country for country in bookmark.countries if country.tag == tag]
        if occurrence < 0 or occurrence >= len(matches):
            raise _missing_bookmark_country(bookmark, tag, occurrence, len(matches))
        country = matches[occurrence]
        _check_fields("update_bookmark_country", country, kwargs)
        if "available" in kwargs:
            kwargs["available"] = normalize_block_body(kwargs["available"])
        if "required_dlc" in kwargs:
            kwargs["required_dlc"] = normalize_required_dlc(kwargs["required_dlc"])
        _set_fields(country, kwargs)
        country.touched_fields.update(kwargs)
        if bookmark.path is not None:
            self._dirty_bookmark_files.add(bookmark.path)
            self._dirty_bookmarks.add((bookmark.path, bookmark.source_index))
        self._dirty.add("bookmarks")
        return country

    def delete_bookmark_country(
        self,
        bookmark_name: str,
        tag: str,
        *,
        occurrence: int = 0,
    ) -> None:
        """Remove one country entry from a bookmark.

        ``occurrence`` picks among repeated entries of the same tag (zero-based).

        Raises:
            NotFoundError: The bookmark, or that occurrence of ``tag`` in it,
                does not exist.
        """
        bookmark = self._mod_bookmark(bookmark_name)
        tag = require_bookmark_country_key(tag)
        indices = [index for index, country in enumerate(bookmark.countries) if country.tag == tag]
        if occurrence < 0 or occurrence >= len(indices):
            raise _missing_bookmark_country(bookmark, tag, occurrence, len(indices))
        del bookmark.countries[indices[occurrence]]
        if bookmark.path is not None:
            self._dirty_bookmark_files.add(bookmark.path)
            self._dirty_bookmarks.add((bookmark.path, bookmark.source_index))
        self._dirty.add("bookmarks")

    def delete_bookmark(self, name: str) -> None:
        """Stage the deletion of a bookmark.

        Raises:
            NotFoundError: No bookmark is called ``name``.
        """
        bookmark = self._mod_bookmark(name)
        self._bookmarks.remove(bookmark)
        if bookmark.path is not None:
            self._dirty_bookmark_files.add(bookmark.path)
        self._dirty.add("bookmarks")

    def set_bookmark_date_range(
        self,
        start_date: str,
        end_date: str,
        *,
        path: str | Path = "common/defines/zz_bookmark_dates.lua",
        tension_start_date: str | None = None,
        sync_tension_start_date: bool = False,
    ) -> None:
        """Stage ``START_DATE``/``END_DATE`` (and optional tension date) defines.

        Patches ``NDefines.NGame.START_DATE`` and ``NDefines.NGame.END_DATE`` in
        ``path``. When ``tension_start_date`` is provided or
        ``sync_tension_start_date=True``, also patches
        ``NDefines.NDiplomacy.TENSION_TIME_SCALE_START_DATE`` (HOI4's engine
        define in ``00_defines.lua``) so non-1936 scenarios have accurate world
        tension decay math.

        Raises:
            ValueError: A date is not a valid ``Y.M.D[.H]`` date, both
                ``tension_start_date`` and ``sync_tension_start_date=True`` are
                given, ``path`` is not a ``.lua`` file under ``common/defines/``,
                or a targeted date uses a computed Lua expression.
        """

        start = require_bookmark_date(start_date, label="bookmark start date")
        end = require_bookmark_date(end_date, label="bookmark end date")
        if tension_start_date is not None and sync_tension_start_date:
            raise ValueError(
                "Pass either tension_start_date or sync_tension_start_date=True, not both"
            )
        resolved_tension = (
            start
            if sync_tension_start_date
            else (
                require_bookmark_date(tension_start_date, label="tension start date")
                if tension_start_date is not None
                else None
            )
        )
        target = resolve_mod_output_path(self.mod_root, path)
        dates = {("NGame", "START_DATE"): start, ("NGame", "END_DATE"): end}
        if resolved_tension is not None:
            dates[("NDiplomacy", "TENSION_TIME_SCALE_START_DATE")] = resolved_tension
        # Check the whole range before staging any part of it.
        for pair in dates:
            self._require_editable_define(pair)
        for (namespace, key), value in dates.items():
            self.set_define(namespace, key, value, path=path)
        self._bookmark_date_defines = (target, start, end, resolved_tension)
        self._dirty.add("bookmark_dates")
