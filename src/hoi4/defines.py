"""Source-preserving parser and patcher for HOI4 ``common/defines/*.lua`` files.

Supports both mod override assignments (``NDefines.NGame.START_DATE = "2020.1.1.12"``)
and vanilla nested table definitions (``NDefines = { NGame = { START_DATE = ... } }``)
for string, integer, float, boolean, and simple ``{ ... }`` scalar-array literals.
Comments, formatting, line endings, and untouched Lua statements are preserved.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, TypeAlias

from .textio import read_text

DEFAULT_DEFINES_PATH = "common/defines/zz_mod_defines.lua"
DEFAULT_DEFINE_ROOT = "NDefines"

DEFINE_ROOTS: tuple[str, ...] = (
    "NDefines",
    "NDefines_Graphics",
    "NDefines_CareerProfile",
)

GRAPHICS_DEFINE_NAMESPACES: frozenset[str] = frozenset(
    {
        "NAirGfx",
        "NFriendGUI",
        "NFrontend",
        "NGraphics",
        "NInterface",
        "NMapIcons",
        "NMapMode",
        "NSound",
        "NWiki",
    }
)

CAREER_PROFILE_DEFINE_NAMESPACES: frozenset[str] = frozenset(
    {
        "NCareerProfile",
        "NCareerProfileGUI",
    }
)

_LUA_KEYWORDS: frozenset[str] = frozenset(
    {
        "and",
        "break",
        "do",
        "else",
        "elseif",
        "end",
        "false",
        "for",
        "function",
        "goto",
        "if",
        "in",
        "local",
        "nil",
        "not",
        "or",
        "repeat",
        "return",
        "then",
        "true",
        "until",
        "while",
    }
)

_LUA_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LONG_BRACKET_RE = re.compile(r"\[(=*)\[")
_LINE_BREAK_RE = re.compile(r"[\r\n]")
_HEX_NUMBER_RE = re.compile(r"0[xX][0-9A-Fa-f]+(?:\.[0-9A-Fa-f]*)?(?:[pP][+-]?[0-9]+)?")
_DEC_NUMBER_RE = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

_TWO_CHAR_SYMBOLS: frozenset[str] = frozenset(
    {"..", "==", "~=", "<=", ">=", "//", "<<", ">>", "::"}
)

# Tokens that continue an expression after a literal.
_LUA_CONTINUATION_TOKENS: frozenset[str] = frozenset(
    {
        "..",
        "+",
        "-",
        "*",
        "/",
        "//",
        "%",
        "^",
        "and",
        "or",
        "==",
        "~=",
        "=",
        "~",
        "<",
        "<=",
        ">",
        ">=",
        "&",
        "|",
        "<<",
        ">>",
        ".",
        ":",
        "(",
        "[",
    }
)

DefineScalar: TypeAlias = str | int | float | bool
DefineValue: TypeAlias = str | int | float | bool | list[str | int | float | bool]
DefineValueInput: TypeAlias = str | int | float | bool | Sequence[str | int | float | bool]


@dataclass(frozen=True)
class LuaDefine:
    """One parsed HOI4 Lua define assignment.

    ``root`` is the top-level Lua table (typically ``"NDefines"``, or
    ``"NDefines_Graphics"`` / ``"NDefines_CareerProfile"``).
    """

    namespace: str
    key: str
    value: DefineValue
    root: str = DEFAULT_DEFINE_ROOT
    path: Path | None = None


class _LuaToken(NamedTuple):
    kind: str
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class _DefineOccurrence:
    root: str
    namespace: str
    key: str
    stmt_start: int
    rhs_start: int
    rhs_end: int
    stmt_end: int
    value: DefineValue | None
    literal_kind: str | None
    in_table: bool
    trailing_sep_end: int | None = None
    root_start: int = 0
    root_end: int = 0


def default_root_for_namespace(namespace: str) -> str:
    """Return the HOI4 Lua root table name for ``namespace``."""

    if namespace in GRAPHICS_DEFINE_NAMESPACES:
        return "NDefines_Graphics"
    if namespace in CAREER_PROFILE_DEFINE_NAMESPACES:
        return "NDefines_CareerProfile"
    return DEFAULT_DEFINE_ROOT


def require_define_identifier(value: str, *, label: str = "define identifier") -> str:
    """Validate and return a Lua identifier for a define root, namespace, or key.

    Raises:
        TypeError: ``value`` is not a string.
        ValueError: ``value`` is empty, not a valid Lua identifier, or a Lua keyword.
    """

    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string, got {type(value).__name__}")
    if not _LUA_IDENTIFIER_RE.fullmatch(value) or value in _LUA_KEYWORDS:
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _normalize_scalar(value: object, *, label: str = "define value") -> DefineScalar:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be a finite float, got {value!r}")
        return value
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError(f"{label} may not contain NUL characters")
        return value
    raise TypeError(
        f"Unsupported {label} type {type(value).__name__}; "
        "expected str, int, float, bool, or a flat sequence of those scalars"
    )


def normalize_define_value(value: object) -> DefineValue:
    """Validate and normalize a Python value for a HOI4 Lua define literal.

    Raises:
        TypeError: ``value`` or an array element has an unsupported type.
        ValueError: A float is non-finite or a string contains a NUL byte.
    """

    if isinstance(value, (bool, int, float, str)):
        return _normalize_scalar(value)
    if isinstance(value, (bytes, bytearray)):
        raise TypeError(f"Unsupported define value type {type(value).__name__}")
    if isinstance(value, Sequence):
        return [_normalize_scalar(item, label="define array element") for item in value]
    raise TypeError(
        f"Unsupported define value type {type(value).__name__}; "
        "expected str, int, float, bool, or a flat sequence of those scalars"
    )


def define_values_equal(left: DefineValue, right: DefineValue) -> bool:
    """Compare two normalized define values strictly by both type and value.

    Python treats ``True == 1`` and ``1 == 1.0``, whereas Lua distinguishes
    booleans from numbers and preserves integer vs float literal forms.
    """

    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        assert isinstance(right, list)
        return len(left) == len(right) and all(
            type(a) is type(b) and a == b for a, b in zip(left, right, strict=True)
        )
    return left == right


def _escape_lua_string(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def format_lua_literal(value: DefineValueInput) -> str:
    """Render a Python scalar or flat scalar sequence as a Lua literal.

    Raises:
        TypeError: ``value`` or an array element has an unsupported type.
        ValueError: A float is non-finite or a string contains a NUL byte.
    """

    normalized = normalize_define_value(value)
    if isinstance(normalized, bool):
        return "true" if normalized else "false"
    if isinstance(normalized, int):
        return str(normalized)
    if isinstance(normalized, float):
        return repr(normalized)
    if isinstance(normalized, str):
        return _escape_lua_string(normalized)
    if not normalized:
        return "{ }"
    items = ", ".join(format_lua_literal(item) for item in normalized)
    return f"{{ {items} }}"


def _unescape_lua_string(literal: str) -> str:
    body = literal[1:-1]
    out: list[str] = []
    index = 0
    length = len(body)
    simple = {
        "a": "\a",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "v": "\v",
        "\\": "\\",
        '"': '"',
        "'": "'",
        "\n": "\n",
    }
    while index < length:
        char = body[index]
        if char != "\\" or index + 1 >= length:
            out.append(char)
            index += 1
            continue
        nxt = body[index + 1]
        if nxt in simple:
            out.append(simple[nxt])
            index += 2
            continue
        if nxt == "\r":
            out.append("\n")
            index += 3 if index + 2 < length and body[index + 2] == "\n" else 2
            continue
        if nxt == "z":
            index += 2
            while index < length and body[index].isspace():
                index += 1
            continue
        if nxt == "x" and index + 3 < length:
            hex_part = body[index + 2 : index + 4]
            if all(c in "0123456789abcdefABCDEF" for c in hex_part):
                out.append(chr(int(hex_part, 16)))
                index += 4
                continue
        if nxt.isdigit():
            end = index + 2
            while end < length and end < index + 4 and body[end].isdigit():
                end += 1
            out.append(chr(int(body[index + 1 : end]) & 0xFF))
            index = end
            continue
        out.append(nxt)
        index += 2
    return "".join(out)


def _tokenize_lua(source: str) -> list[_LuaToken]:
    """Tokenize Lua source while skipping line and long-bracket comments."""

    tokens: list[_LuaToken] = []
    index = 0
    length = len(source)
    while index < length:
        start = index
        char = source[index]
        if char.isspace():
            index += 1
            continue
        if source.startswith("--", index):
            index += 2
            opener = _LONG_BRACKET_RE.match(source, index)
            if opener is not None:
                closing = "]" + opener.group(1) + "]"
                end = source.find(closing, opener.end())
                index = length if end < 0 else end + len(closing)
            else:
                line_end = _LINE_BREAK_RE.search(source, index)
                index = length if line_end is None else line_end.start()
            continue
        if char in {'"', "'"}:
            index += 1
            while index < length:
                if source[index] == "\\":
                    index += 2
                elif source[index] == char:
                    index += 1
                    break
                else:
                    index += 1
            tokens.append(_LuaToken("string", source[start:index], start, index))
            continue
        if char == "[":
            opener = _LONG_BRACKET_RE.match(source, index)
            if opener is not None:
                closing = "]" + opener.group(1) + "]"
                end = source.find(closing, opener.end())
                index = length if end < 0 else end + len(closing)
                tokens.append(_LuaToken("long_string", source[start:index], start, index))
                continue
        if char.isdigit() or (char == "." and index + 1 < length and source[index + 1].isdigit()):
            hex_match = _HEX_NUMBER_RE.match(source, index)
            if hex_match is not None:
                index = hex_match.end()
                tokens.append(_LuaToken("number", source[start:index], start, index))
                continue
            dec_match = _DEC_NUMBER_RE.match(source, index)
            if dec_match is not None:
                index = dec_match.end()
                tokens.append(_LuaToken("number", source[start:index], start, index))
                continue
        if char.isalpha() or char == "_":
            index += 1
            while index < length and (source[index].isalnum() or source[index] == "_"):
                index += 1
            text = source[start:index]
            kind = "boolean" if text in {"true", "false"} else "identifier"
            tokens.append(_LuaToken(kind, text, start, index))
            continue
        two = source[index : index + 2]
        if two in _TWO_CHAR_SYMBOLS:
            index += 2
            tokens.append(_LuaToken("symbol", two, start, index))
            continue
        index += 1
        tokens.append(_LuaToken("symbol", char, start, index))
    return tokens


def _parse_number_token(text: str, sign: int = 1) -> int | float | None:
    lowered = text.lower()
    if lowered.startswith("0x"):
        if "." in lowered or "p" in lowered:
            try:
                value = float.fromhex(text)
            except ValueError:
                return None
            return -value if sign < 0 else value
        try:
            int_value = int(text, 16)
        except ValueError:
            return None
        return -int_value if sign < 0 else int_value
    if "." in text or "e" in lowered:
        try:
            float_value = float(text)
        except ValueError:
            return None
        return -float_value if sign < 0 else float_value
    try:
        int_value = int(text, 10)
    except ValueError:
        return None
    return -int_value if sign < 0 else int_value


def _parse_scalar_literal(
    tokens: list[_LuaToken], index: int
) -> tuple[DefineScalar, str, int, int, int] | None:
    """Parse one scalar literal at ``tokens[index]``.

    Returns ``(value, kind, start_offset, end_offset, next_token_index)`` or ``None``.
    """

    if index >= len(tokens):
        return None
    token = tokens[index]
    if token.kind == "string":
        if len(token.text) < 2 or token.text[-1] != token.text[0]:
            return None
        return (_unescape_lua_string(token.text), "string", token.start, token.end, index + 1)
    if token.kind == "boolean":
        return (token.text == "true", "boolean", token.start, token.end, index + 1)
    if token.kind == "number":
        parsed = _parse_number_token(token.text)
        if parsed is None:
            return None
        kind = "float" if isinstance(parsed, float) else "int"
        return (parsed, kind, token.start, token.end, index + 1)
    if token.kind == "symbol" and token.text in {"-", "+"} and index + 1 < len(tokens):
        nxt = tokens[index + 1]
        if nxt.kind == "number":
            sign = -1 if token.text == "-" else 1
            parsed = _parse_number_token(nxt.text, sign=sign)
            if parsed is None:
                return None
            kind = "float" if isinstance(parsed, float) else "int"
            return (parsed, kind, token.start, nxt.end, index + 2)
    return None


def _parse_rhs_literal(
    tokens: list[_LuaToken], index: int, source: str, *, in_table: bool
) -> tuple[DefineValue, str, int, int, int] | None:
    """Parse a scalar or flat ``{ ... }`` array literal at ``tokens[index]``."""

    if index >= len(tokens):
        return None
    token = tokens[index]
    if token.kind == "symbol" and token.text == "{":
        items: list[DefineScalar] = []
        cursor = index + 1
        while cursor < len(tokens):
            current = tokens[cursor]
            if current.kind == "symbol" and current.text == "}":
                end_offset = current.end
                next_idx = cursor + 1
                if _has_continuation(tokens, next_idx, end_offset, source, in_table=in_table):
                    return None
                return (items, "array", token.start, end_offset, next_idx)
            scalar = _parse_scalar_literal(tokens, cursor)
            if scalar is None:
                return None
            value, _, _, _, after_scalar = scalar
            items.append(value)
            cursor = after_scalar
            if cursor >= len(tokens):
                return None
            sep = tokens[cursor]
            if sep.kind == "symbol" and sep.text in {",", ";"}:
                cursor += 1
            elif sep.kind == "symbol" and sep.text == "}":
                continue
            else:
                return None
        return None

    scalar = _parse_scalar_literal(tokens, index)
    if scalar is None:
        return None
    value, kind, start_offset, end_offset, next_idx = scalar
    if _has_continuation(tokens, next_idx, end_offset, source, in_table=in_table):
        return None
    return (value, kind, start_offset, end_offset, next_idx)


def _has_continuation(
    tokens: list[_LuaToken],
    next_idx: int,
    literal_end: int,
    source: str,
    *,
    in_table: bool,
) -> bool:
    if next_idx >= len(tokens):
        return False
    following = tokens[next_idx]
    if in_table:
        if following.kind == "symbol" and following.text in {",", ";", "}"}:
            return False
        if following.text in _LUA_CONTINUATION_TOKENS:
            return True
        between = source[literal_end : following.start]
        return "\n" not in between and "\r" not in between
    if following.text in _LUA_CONTINUATION_TOKENS:
        return True
    between = source[literal_end : following.start]
    return "\n" not in between and "\r" not in between and following.text != ";"


def _skip_balanced_braces(tokens: list[_LuaToken], open_index: int) -> int:
    """Given ``tokens[open_index].text == '{'``, return index after matching ``'}'``."""

    depth = 0
    index = open_index
    while index < len(tokens):
        text = tokens[index].text
        if tokens[index].kind == "symbol":
            if text == "{":
                depth += 1
            elif text == "}":
                depth -= 1
                if depth == 0:
                    return index + 1
        index += 1
    return len(tokens)


def _is_define_root(name: str) -> bool:
    return name in DEFINE_ROOTS or name.startswith("NDefines_")


def _require_define_root(value: str) -> str:
    root = require_define_identifier(value, label="define root")
    if not _is_define_root(root):
        raise ValueError(f"Unsupported define root {root!r}. Expected NDefines or NDefines_*")
    return root


def _scan_table_defines(
    tokens: list[_LuaToken],
    source: str,
    root_name: str,
    root_open_index: int,
) -> tuple[list[_DefineOccurrence], int]:
    """Scan a nested ``NDefines = { NGame = { KEY = <val>, ... }, ... }`` table."""

    found: list[_DefineOccurrence] = []
    index = root_open_index + 1
    while index < len(tokens):
        tok = tokens[index]
        if tok.kind == "symbol" and tok.text == "}":
            return found, index + 1
        if (
            tok.kind == "identifier"
            and index + 2 < len(tokens)
            and tokens[index + 1].kind == "symbol"
            and tokens[index + 1].text == "="
            and tokens[index + 2].kind == "symbol"
            and tokens[index + 2].text == "{"
        ):
            namespace = tok.text
            ns_cursor = index + 3
            while ns_cursor < len(tokens):
                entry_tok = tokens[ns_cursor]
                if entry_tok.kind == "symbol" and entry_tok.text == "}":
                    ns_cursor += 1
                    break
                if (
                    entry_tok.kind == "identifier"
                    and ns_cursor + 1 < len(tokens)
                    and tokens[ns_cursor + 1].kind == "symbol"
                    and tokens[ns_cursor + 1].text == "="
                ):
                    key = entry_tok.text
                    rhs_index = ns_cursor + 2
                    parsed = _parse_rhs_literal(tokens, rhs_index, source, in_table=True)
                    if parsed is not None:
                        value, literal_kind, rhs_start, rhs_end, after_rhs = parsed
                        trailing_sep_end: int | None = None
                        stmt_end = rhs_end
                        if (
                            after_rhs < len(tokens)
                            and tokens[after_rhs].kind == "symbol"
                            and tokens[after_rhs].text in {",", ";"}
                        ):
                            trailing_sep_end = tokens[after_rhs].end
                            stmt_end = trailing_sep_end
                            after_rhs += 1
                        found.append(
                            _DefineOccurrence(
                                root=root_name,
                                namespace=namespace,
                                key=key,
                                stmt_start=entry_tok.start,
                                rhs_start=rhs_start,
                                rhs_end=rhs_end,
                                stmt_end=stmt_end,
                                value=value,
                                literal_kind=literal_kind,
                                in_table=True,
                                trailing_sep_end=trailing_sep_end,
                            )
                        )
                        ns_cursor = after_rhs
                        continue
                    # Unsupported/complex expression inside nested table: record and skip safely.
                    rhs_start = tokens[rhs_index].start if rhs_index < len(tokens) else entry_tok.end
                    skip_cursor = rhs_index
                    depth = 0
                    while skip_cursor < len(tokens):
                        cur = tokens[skip_cursor]
                        if cur.kind == "symbol":
                            if cur.text == "{":
                                depth += 1
                            elif cur.text == "}":
                                if depth == 0:
                                    break
                                depth -= 1
                            elif cur.text in {",", ";"} and depth == 0:
                                skip_cursor += 1
                                break
                        skip_cursor += 1
                    rhs_end = (
                        tokens[skip_cursor - 1].end if skip_cursor > rhs_index else rhs_start
                    )
                    found.append(
                        _DefineOccurrence(
                            root=root_name,
                            namespace=namespace,
                            key=key,
                            stmt_start=entry_tok.start,
                            rhs_start=rhs_start,
                            rhs_end=rhs_end,
                            stmt_end=rhs_end,
                            value=None,
                            literal_kind=None,
                            in_table=True,
                        )
                    )
                    ns_cursor = skip_cursor
                    continue
                if entry_tok.kind == "symbol" and entry_tok.text == "{":
                    ns_cursor = _skip_balanced_braces(tokens, ns_cursor)
                else:
                    ns_cursor += 1
            index = ns_cursor
            continue
        if tok.kind == "symbol" and tok.text == "{":
            index = _skip_balanced_braces(tokens, index)
        else:
            index += 1
    return found, index


def _scan_defines(source: str) -> list[_DefineOccurrence]:
    tokens = _tokenize_lua(source)
    occurrences: list[_DefineOccurrence] = []
    index = 0
    brace_depth = 0
    while index < len(tokens):
        tok = tokens[index]
        if tok.kind == "symbol":
            if tok.text == "{":
                brace_depth += 1
            elif tok.text == "}":
                brace_depth = max(0, brace_depth - 1)
            index += 1
            continue

        if (
            brace_depth == 0
            and tok.kind == "identifier"
            and _is_define_root(tok.text)
            and (index == 0 or tokens[index - 1].text not in {".", ":"})
        ):
            # Form 1: Nested table `NDefines = { NGame = { KEY = val, ... }, ... }`
            if (
                index + 2 < len(tokens)
                and tokens[index + 1].kind == "symbol"
                and tokens[index + 1].text == "="
                and tokens[index + 2].kind == "symbol"
                and tokens[index + 2].text == "{"
            ):
                nested, next_index = _scan_table_defines(tokens, source, tok.text, index + 2)
                occurrences.extend(nested)
                index = next_index
                continue

            # Form 2: Dotted override `NDefines.<Namespace>.<Key> = <rhs>`
            if (
                index + 5 < len(tokens)
                and tokens[index + 1].kind == "symbol"
                and tokens[index + 1].text == "."
                and tokens[index + 2].kind == "identifier"
                and tokens[index + 3].kind == "symbol"
                and tokens[index + 3].text == "."
                and tokens[index + 4].kind == "identifier"
                and tokens[index + 5].kind == "symbol"
                and tokens[index + 5].text == "="
            ):
                root_name = tok.text
                namespace = tokens[index + 2].text
                key = tokens[index + 4].text
                rhs_index = index + 6
                parsed = _parse_rhs_literal(tokens, rhs_index, source, in_table=False)
                if parsed is not None:
                    value, literal_kind, rhs_start, rhs_end, after_rhs = parsed
                    trailing_sep_end: int | None = None
                    stmt_end = rhs_end
                    if (
                        after_rhs < len(tokens)
                        and tokens[after_rhs].kind == "symbol"
                        and tokens[after_rhs].text == ";"
                    ):
                        trailing_sep_end = tokens[after_rhs].end
                        stmt_end = trailing_sep_end
                        after_rhs += 1
                    occurrences.append(
                        _DefineOccurrence(
                            root=root_name,
                            namespace=namespace,
                            key=key,
                            stmt_start=tok.start,
                            rhs_start=rhs_start,
                            rhs_end=rhs_end,
                            stmt_end=stmt_end,
                            value=value,
                            literal_kind=literal_kind,
                            in_table=False,
                            trailing_sep_end=trailing_sep_end,
                            root_start=tok.start,
                            root_end=tok.end,
                        )
                    )
                    index = after_rhs
                    continue
                rhs_start = tokens[rhs_index].start if rhs_index < len(tokens) else tokens[index + 5].end
                occurrences.append(
                    _DefineOccurrence(
                        root=root_name,
                        namespace=namespace,
                        key=key,
                        stmt_start=tok.start,
                        rhs_start=rhs_start,
                        rhs_end=rhs_start,
                        stmt_end=rhs_start,
                        value=None,
                        literal_kind=None,
                        in_table=False,
                        root_start=tok.start,
                        root_end=tok.end,
                    )
                )
                index += 6
                continue
        index += 1
    return occurrences


def _define_assignments(
    text: str, *, path: Path | None,
) -> list[tuple[tuple[str, str], LuaDefine | None]]:
    """Keep non-literal assignments in source order so they mask earlier values."""
    assignments: list[tuple[tuple[str, str], LuaDefine | None]] = []
    for occ in _scan_defines(text):
        entry = None
        if occ.value is not None:
            entry = LuaDefine(occ.namespace, occ.key, occ.value, occ.root, path)
        assignments.append(((occ.namespace, occ.key), entry))
    return assignments


def parse_defines_text(text: str, *, path: Path | None = None) -> list[LuaDefine]:
    """Parse all literal HOI4 Lua defines from ``text`` in source order.

    Supports both ``NDefines.<Namespace>.<Key> = <literal>`` overrides and
    vanilla nested ``NDefines = { <Namespace> = { <Key> = <literal> } }``
    tables. Computed or non-literal Lua expressions are skipped.
    """

    return [entry for _, entry in _define_assignments(text, path=path) if entry is not None]


def load_defines_file(path: str | Path, *, text: str | None = None) -> list[LuaDefine]:
    """Load all literal HOI4 Lua defines from ``path``.

    Raises:
        OSError: ``path`` cannot be read when ``text`` is omitted.
    """

    file_path = Path(path)
    source = read_text(file_path) if text is None else text
    return parse_defines_text(source, path=file_path)


def _detect_newline(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    if "\r" in text and "\n" not in text:
        return "\r"
    return "\n"


def _line_bounds(text: str, start: int, end: int) -> tuple[int, int] | None:
    """Return full-line slice ``(line_start, line_end_with_newline)`` if statement owns the line."""

    prev_nl = max(text.rfind("\n", 0, start), text.rfind("\r", 0, start))
    line_start = prev_nl + 1
    if text[line_start:start].strip():
        return None
    line_end = end
    length = len(text)
    while line_end < length and text[line_end] in {" ", "\t"}:
        line_end += 1
    if line_end < length and text.startswith("--", line_end):
        # Include an inline single-line comment belonging to the deleted line,
        # but do not swallow a multi-line long comment.
        if _LONG_BRACKET_RE.match(text, line_end + 2) is not None:
            return None
        nl = _LINE_BREAK_RE.search(text, line_end + 2)
        line_end = length if nl is None else nl.start()
    if line_end < length:
        if text[line_end : line_end + 2] == "\r\n":
            line_end += 2
        elif text[line_end] in {"\n", "\r"}:
            line_end += 1
        else:
            return None
    return (line_start, line_end)


def _deletion_span(text: str, occ: _DefineOccurrence) -> tuple[int, int]:
    full_line = _line_bounds(text, occ.stmt_start, occ.stmt_end)
    if full_line is not None:
        return full_line
    start = occ.stmt_start
    end = occ.stmt_end
    while end < len(text) and text[end] in {" ", "\t"}:
        end += 1
    return (start, end)


def patch_defines_text(
    original: str,
    updates: Mapping[tuple[str, str], DefineValueInput] | None = None,
    *,
    deletions: Collection[tuple[str, str]] = (),
    roots: Mapping[tuple[str, str], str] | None = None,
    require_string_keys: Collection[tuple[str, str]] = (),
) -> str:
    """Patch and/or delete literal Lua defines while preserving surrounding source text.

    Every active assignment matching an updated ``(namespace, key)`` is patched
    in place, preserving comments, indentation, formatting, and line endings.
    New entries not yet present in ``original`` are appended in the file's
    newline style. Computed or unsupported RHS expressions on targeted keys
    raise ``ValueError`` instead of partially rewriting code.

    Raises:
        TypeError: A namespace, key, root, or value has an invalid type.
        ValueError: An identifier or value is invalid, or a targeted assignment
            uses a computed/unsupported Lua expression.
    """

    normalized_updates: dict[tuple[str, str], DefineValue] = {}
    for (namespace, key), value in (updates or {}).items():
        ns = require_define_identifier(namespace, label="define namespace")
        k = require_define_identifier(key, label="define key")
        normalized_updates[(ns, k)] = normalize_define_value(value)

    normalized_deletions: set[tuple[str, str]] = set()
    for namespace, key in deletions:
        ns = require_define_identifier(namespace, label="define namespace")
        k = require_define_identifier(key, label="define key")
        normalized_deletions.add((ns, k))

    overlap = set(normalized_updates) & normalized_deletions
    if overlap:
        pair = sorted(overlap)[0]
        raise ValueError(f"Define {pair[0]}.{pair[1]} cannot be both updated and deleted")

    normalized_roots: dict[tuple[str, str], str] = {}
    for (namespace, key), root_name in (roots or {}).items():
        ns = require_define_identifier(namespace, label="define namespace")
        k = require_define_identifier(key, label="define key")
        normalized_roots[(ns, k)] = _require_define_root(root_name)

    string_only = set(require_string_keys)
    targeted = set(normalized_updates) | normalized_deletions
    occurrences = _scan_defines(original)
    edits: list[tuple[int, int, str]] = []
    found_updates: set[tuple[str, str]] = set()

    for occ in occurrences:
        pair = (occ.namespace, occ.key)
        if pair not in targeted:
            continue
        if occ.value is None or (pair in string_only and occ.literal_kind != "string"):
            raise ValueError(
                f"Unsupported Lua expression for {occ.root}.{occ.namespace}.{occ.key}"
            )
        if pair in normalized_deletions:
            del_start, del_end = _deletion_span(original, occ)
            edits.append((del_start, del_end, ""))
            continue
        new_value = normalized_updates[pair]
        target_root = normalized_roots.get(pair)
        root_changed = target_root is not None and target_root != occ.root
        if root_changed and occ.in_table:
            # An entry inside ``NDefines = { ... }`` shares its root table with
            # siblings, so remove it here and let the append pass emit the
            # target root override unless another occurrence already uses it.
            del_start, del_end = _deletion_span(original, occ)
            edits.append((del_start, del_end, ""))
            continue
        found_updates.add(pair)
        if root_changed:
            assert target_root is not None
            edits.append((occ.root_start, occ.root_end, target_root))
        if not define_values_equal(occ.value, new_value):
            edits.append((occ.rhs_start, occ.rhs_end, format_lua_literal(new_value)))

    result = original
    for start, end, replacement in sorted(edits, key=lambda item: (item[0], item[1]), reverse=True):
        result = result[:start] + replacement + result[end:]

    newline = _detect_newline(original)
    for pair, value in normalized_updates.items():
        if pair in found_updates:
            continue
        namespace, key = pair
        root_name = normalized_roots.get(pair, default_root_for_namespace(namespace))
        if result and not result.endswith(("\n", "\r")):
            result += newline
        result += f"{root_name}.{namespace}.{key} = {format_lua_literal(value)}{newline}"

    return result
