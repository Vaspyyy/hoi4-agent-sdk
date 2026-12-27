"""Lua defines authoring (``common/defines/*.lua``)."""

from __future__ import annotations

import functools
from pathlib import Path

from .._file_cache import cached_file_result
from ..defines import (
    DEFAULT_DEFINES_PATH,
    DefineValue,
    DefineValueInput,
    LuaDefine,
    _define_assignments,
    _require_define_root,
    default_root_for_namespace,
    normalize_define_value,
    require_define_identifier,
)
from ..errors import ReadOnlyError, not_found
from ._core import CoreLayer
from ._shared import MISSING, _D, _Missing


def _copy_define_value(value: DefineValue) -> DefineValue:
    return list(value) if isinstance(value, list) else value


class DefinesLayer(CoreLayer):
    """Lua defines authoring (``common/defines/*.lua``)."""

    # ── Defines ──────────────────────────────────────────────────

    def _inherited_defines(self) -> dict[tuple[str, str], LuaDefine]:
        """Effective inherited Lua defines from game and base mods, cached per lookup cycle."""

        cache_key = ("defines_map", "")
        cached: dict[tuple[str, str], LuaDefine] | None = self._inherited_found.get(cache_key)
        if cached is not None:
            return cached
        result: dict[tuple[str, str], LuaDefine] = {}
        base = self._base_content
        if base is not None:
            for relative, source in base.glob("common/defines", "*.lua").items():
                if self._mod_hides_inherited(relative):
                    continue
                target = self.mod_root / relative
                if target in self._dirty_define_files and self._define_file_has_staged_content(
                    target
                ):
                    continue
                try:
                    entries = cached_file_result(
                        "lua_defines",
                        source,
                        functools.partial(_define_assignments, path=source),
                    )
                except Exception:
                    continue
                for pair, entry in entries:
                    if entry is None:
                        result.pop(pair, None)
                    else:
                        result[pair] = entry
        self._inherited_found[cache_key] = result
        return result

    def _require_editable_define(self, pair: tuple[str, str]) -> None:
        # Moving or deleting a literal can expose a computed assignment in
        # another file, even when the last assignment is itself a literal.
        source = self._computed_define_sources.get(pair)
        if source is not None:
            raise ValueError(
                f"Unsupported Lua expression for {pair[0]}.{pair[1]} in "
                f"{source.relative_to(self.mod_root)}"
            )

    def _define_file_has_staged_content(self, target: Path) -> bool:
        if any(source == target for source in self._define_sources.values()):
            return True
        return bool(self._original_files.get(target))

    def list_defines(
        self,
        include_vanilla: bool = False,
        *,
        namespace: str | None = None,
    ) -> list[tuple[str, str]]:
        """Return sorted ``(namespace, key)`` pairs for the mod's Lua defines.

        Args:
            include_vanilla: Include defines inherited from the game and base mods.
            namespace: Restrict results to one Lua namespace such as ``"NGame"``.

        Raises:
            TypeError: ``namespace`` is not a string or ``None``.
            ValueError: ``namespace`` is not a valid Lua identifier.
        """

        selected_ns = (
            require_define_identifier(namespace, label="define namespace")
            if namespace is not None
            else None
        )
        keys: set[tuple[str, str]] = set(self._defines)
        if include_vanilla:
            keys |= self._inherited_defines().keys() - self._computed_define_sources.keys()
        if selected_ns is not None:
            keys = {pair for pair in keys if pair[0] == selected_ns}
        return sorted(keys)

    def get_define(
        self,
        namespace: str,
        key: str,
        default: _D | _Missing = MISSING,
        *,
        include_vanilla: bool = True,
    ) -> DefineValue | _D:
        """Return the literal value of ``NDefines.<namespace>.<key>``.

        The mod's own define (including staged edits) wins; otherwise inherited
        game/base-mod defines are consulted when ``include_vanilla`` is true.
        An effective computed expression hides earlier literals and is treated
        as missing because the SDK does not evaluate Lua.

        Args:
            namespace: Lua defines namespace, such as ``"NGame"`` or ``"NDiplomacy"``.
            key: Define key name, such as ``"START_DATE"``.
            default: Returned instead of raising ``NotFoundError`` when missing.
            include_vanilla: Fall back to game and base-mod defines.

        Raises:
            TypeError: ``namespace`` or ``key`` is not a string.
            ValueError: ``namespace`` or ``key`` is not a valid Lua identifier.
            NotFoundError: No define exists for ``namespace``/``key`` and no
                ``default`` was given.
        """

        ns = require_define_identifier(namespace, label="define namespace")
        name = require_define_identifier(key, label="define key")
        pair = (ns, name)
        own = self._defines.get(pair)
        if own is not None:
            return _copy_define_value(own.value)
        if include_vanilla and pair not in self._computed_define_sources:
            inherited = self._inherited_defines().get(pair)
            if inherited is not None:
                return _copy_define_value(inherited.value)
        if default is not MISSING:
            return default
        known = {f"{n}.{k}" for n, k in self.list_defines(include_vanilla)}
        raise not_found("define", f"{ns}.{name}", known)

    def set_define(
        self,
        namespace: str,
        key: str,
        value: DefineValueInput,
        *,
        path: str | Path | None = None,
        root: str | None = None,
    ) -> None:
        """Stage a literal Lua define assignment in ``common/defines/*.lua``.

        Updates the define in place while preserving comments, formatting, and
        untouched Lua statements in its target file.

        Args:
            namespace: Lua defines namespace, such as ``"NGame"`` or ``"NDiplomacy"``.
            key: Define key name, such as ``"START_DATE"``.
            value: String, integer, float, boolean, or flat sequence of those scalars.
            path: Target ``.lua`` file inside ``common/defines/``. Without it,
                updates the define's current mod file or writes to
                ``common/defines/zz_mod_defines.lua``.
            root: Optional top-level Lua table name, either ``NDefines`` or
                a name starting with ``NDefines_`` (defaults to existing root,
                ``"NDefines_Graphics"`` for graphics namespaces,
                ``"NDefines_CareerProfile"`` for career-profile namespaces, or
                ``"NDefines"``).

        Raises:
            TypeError: An argument or array element has an unsupported type.
            ValueError: An identifier, value, or ``path`` is invalid, or the mod
                assigns a computed expression to this key.
        """

        ns = require_define_identifier(namespace, label="define namespace")
        name = require_define_identifier(key, label="define key")
        normalized_value = normalize_define_value(value)
        resolved_root = _require_define_root(root) if root is not None else None
        pair = (ns, name)
        self._require_editable_define(pair)
        existing = self._defines.get(pair)
        old_source = self._define_sources.get(pair)

        defines_dir = self.mod_root / "common" / "defines"
        if path is not None:
            target = self._output_path(path)
            if target.parent != defines_dir or target.suffix != ".lua":
                raise ValueError(
                    "set_define() supports only .lua files directly under common/defines/"
                )
        elif old_source is not None:
            target = old_source
            self._note_target(target)
        else:
            target = self._output_path(DEFAULT_DEFINES_PATH)

        if target not in self._original_files and target.is_file():
            self._original_files[target] = self._read_noted_text(target)

        if resolved_root is None:
            if existing is not None:
                resolved_root = existing.root
            else:
                inherited = self._inherited_defines().get(pair)
                resolved_root = (
                    inherited.root
                    if inherited is not None
                    else default_root_for_namespace(ns)
                )

        if old_source is not None and old_source != target:
            previous_files = list(self._define_files.get(pair, ()))
            if old_source not in previous_files:
                previous_files.append(old_source)
            for other in previous_files:
                if other == target:
                    continue
                self._note_target(other)
                self._deleted_defines_by_file.setdefault(other, set()).add(pair)
                self._dirty_define_files.add(other)
            self._define_files[pair] = [target]

        deleted_for_target = self._deleted_defines_by_file.get(target)
        if deleted_for_target is not None:
            deleted_for_target.discard(pair)
            if not deleted_for_target:
                del self._deleted_defines_by_file[target]

        self._defines[pair] = LuaDefine(
            namespace=ns,
            key=name,
            value=normalized_value,
            root=resolved_root,
            path=target,
        )
        self._define_sources[pair] = target
        tracked_files = self._define_files.setdefault(pair, [])
        if target not in tracked_files:
            tracked_files.append(target)
        self._dirty_defines.add(pair)
        self._dirty_define_files.add(target)
        self._dirty.add("defines")
        self._inherited_found.pop(("defines_map", ""), None)

    def delete_define(self, namespace: str, key: str) -> None:
        """Stage deletion of a mod-authored Lua define from ``common/defines/*.lua``.

        Removes every active mod assignment of ``namespace.key`` while keeping
        surrounding comments and unrelated Lua statements intact.

        Raises:
            TypeError: ``namespace`` or ``key`` is not a string.
            ValueError: An identifier is invalid or the mod assigns a computed
                expression to this key.
            ReadOnlyError: Only the game or a base mod defines this key;
                override it with ``set_define()`` instead.
            NotFoundError: No define exists for ``namespace``/``key``.
        """

        ns = require_define_identifier(namespace, label="define namespace")
        name = require_define_identifier(key, label="define key")
        pair = (ns, name)
        self._require_editable_define(pair)
        if pair not in self._defines:
            if pair in self._inherited_defines():
                raise ReadOnlyError(
                    f"Define '{ns}.{name}' comes from the game or a base mod; "
                    "override it with set_define() instead of deleting it.",
                    kind="define",
                    id=f"{ns}.{name}",
                )
            known = {f"{n}.{k}" for n, k in self._defines}
            raise not_found("define", f"{ns}.{name}", known)

        del self._defines[pair]
        primary = self._define_sources.pop(pair, None)
        files = list(self._define_files.pop(pair, []))
        if primary is not None and primary not in files:
            files.append(primary)
        for source in files:
            self._note_target(source)
            self._deleted_defines_by_file.setdefault(source, set()).add(pair)
            self._dirty_define_files.add(source)
        self._dirty_defines.add(pair)
        self._dirty.add("defines")
        self._inherited_found.pop(("defines_map", ""), None)
