"""Validation for the SDK's extended Studio-facing content models."""

from __future__ import annotations

import contextlib

from .bookmarks import (
    Bookmark,
    is_bookmark_country_key,
    normalize_required_dlc,
    require_bookmark_date,
)
from .dynamic_modifiers import DynamicModifier
from .ideologies import Ideology, VANILLA_AI_BEHAVIORS
from .parser import ParseError
from .patching import top_level_assignments
from .paths import SCRIPT_ID_RE
from .script import validate_script_syntax
from .types import ValidationIssue


_SCRIPT_ID = SCRIPT_ID_RE


def validate_ideology(ideology: Ideology) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    location = str(ideology.path) if ideology.path else None
    if not _SCRIPT_ID.fullmatch(ideology.id):
        issues.append(
            _error(
                f"Invalid ideology ID '{ideology.id}'",
                "invalid_ideology_id",
                location,
                ideology_id=ideology.id,
            )
        )
    color = ideology.color
    if not isinstance(color, (tuple, list)) or len(color) != 3:
        issues.append(
            _error(
                f"Ideology '{ideology.id}' colour must contain exactly three RGB channels",
                "invalid_ideology_color",
                location,
                ideology_id=ideology.id,
            )
        )
    elif any(isinstance(channel, bool) or not isinstance(channel, int) for channel in color):
        issues.append(
            _error(
                f"Ideology '{ideology.id}' colour channels must be integers in 0..255",
                "invalid_ideology_color",
                location,
                ideology_id=ideology.id,
            )
        )
    elif any(channel < 0 or channel > 255 for channel in color):
        issues.append(
            _error(
                f"Ideology '{ideology.id}' has a colour channel outside 0..255",
                "invalid_ideology_color",
                location,
                ideology_id=ideology.id,
            )
        )
    subtype_ids = [subtype.name for subtype in ideology.types]
    for subtype_id in subtype_ids:
        if not _SCRIPT_ID.fullmatch(subtype_id):
            issues.append(
                _error(
                    f"Ideology '{ideology.id}' has invalid subtype ID '{subtype_id}'",
                    "invalid_subideology_id",
                    location,
                    ideology_id=ideology.id,
                )
            )
    duplicates = sorted({value for value in subtype_ids if subtype_ids.count(value) > 1})
    for duplicate in duplicates:
        issues.append(
            _error(
                f"Ideology '{ideology.id}' repeats subtype '{duplicate}'",
                "duplicate_subideology_id",
                location,
                ideology_id=ideology.id,
            )
        )
    if ideology.ai_behavior and ideology.ai_behavior not in VANILLA_AI_BEHAVIORS:
        issues.append(
            _error(
                f"Ideology '{ideology.id}' has unknown AI behavior '{ideology.ai_behavior}'",
                "invalid_ideology_ai_behavior",
                location,
                ideology_id=ideology.id,
            )
        )
    return issues


def validate_dynamic_modifier(
    modifier: DynamicModifier,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    location = str(modifier.path) if modifier.path else None
    if not _SCRIPT_ID.fullmatch(modifier.id):
        issues.append(
            _error(
                f"Invalid dynamic modifier ID '{modifier.id}'",
                "invalid_dynamic_modifier_id",
                location,
                dynamic_modifier_id=modifier.id,
            )
        )
    for field_name in ("enable", "remove_trigger"):
        for syntax_issue in validate_script_syntax(getattr(modifier, field_name)):
            issues.append(
                _error(
                    f"Dynamic modifier '{modifier.id}' {field_name}: {syntax_issue}",
                    "invalid_dynamic_modifier_script",
                    location,
                    dynamic_modifier_id=modifier.id,
                )
            )
    return issues


def validate_bookmark(bookmark: Bookmark) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    location = str(bookmark.path) if bookmark.path else None
    date_error = _validate_date(bookmark.date)
    if date_error:
        issues.append(
            _error(
                f"Bookmark '{bookmark.name}' has invalid date '{bookmark.date}': {date_error}",
                "invalid_bookmark_date",
                location,
                bookmark_name=bookmark.name,
            )
        )
    effect_issues = validate_script_syntax(bookmark.effect)
    for syntax_issue in effect_issues:
        issues.append(
            _error(
                f"Bookmark '{bookmark.name}' effect: {syntax_issue}",
                "invalid_bookmark_effect",
                location,
                bookmark_name=bookmark.name,
            )
        )
    weather_effect_found = False
    if not effect_issues:
        # The structural syntax error is already reported above in normal
        # cases; malformed assignment shapes still need a useful result.
        with contextlib.suppress(ParseError):
            weather_effect_found = any(
                span.key == "randomize_weather" and not span.is_block
                for span in top_level_assignments(bookmark.effect)
            )
    if not weather_effect_found:
        issues.append(
            _error(
                f"Bookmark '{bookmark.name}' must set randomize_weather in its effect block",
                "bookmark_randomize_weather_missing",
                location,
                bookmark_name=bookmark.name,
            )
        )
    tags = [country.tag for country in bookmark.countries]
    for tag in tags:
        if not is_bookmark_country_key(tag):
            issues.append(
                _error(
                    f"Bookmark '{bookmark.name}' has invalid country tag '{tag}'",
                    "invalid_bookmark_country_tag",
                    location,
                    country_tag=tag,
                    bookmark_name=bookmark.name,
                )
            )
    if bookmark.default_country and bookmark.default_country not in tags:
        issues.append(
            ValidationIssue(
                message=(
                    f"Bookmark '{bookmark.name}' defaults to '{bookmark.default_country}', "
                    "which has no country entry"
                ),
                severity="warning",
                code="bookmark_default_country_missing",
                bookmark_name=bookmark.name,
                file_path=location,
            )
        )
    variants: set[tuple[str, tuple[str, ...], str]] = set()
    for country in bookmark.countries:
        try:
            required_dlc = normalize_required_dlc(country.required_dlc)
        except ValueError as error:
            issues.append(
                _error(
                    f"Bookmark country '{country.tag}' required DLC list: {error}",
                    "invalid_bookmark_required_dlc",
                    location,
                    country_tag=country.tag,
                    bookmark_name=bookmark.name,
                )
            )
            required_dlc = []
        identity = (
            country.tag,
            tuple(required_dlc),
            country.available.strip(),
        )
        if identity in variants:
            issues.append(
                ValidationIssue(
                    message=(
                        f"Bookmark '{bookmark.name}' repeats an indistinguishable "
                        f"'{country.tag}' country variant"
                    ),
                    severity="warning",
                    code="duplicate_bookmark_country_variant",
                    country_tag=country.tag,
                    bookmark_name=bookmark.name,
                    file_path=location,
                )
            )
        variants.add(identity)
        for syntax_issue in validate_script_syntax(country.available):
            issues.append(
                _error(
                    f"Bookmark country '{country.tag}' availability: {syntax_issue}",
                    "invalid_bookmark_available",
                    location,
                    country_tag=country.tag,
                    bookmark_name=bookmark.name,
                )
            )
    return issues


def _validate_date(value: str) -> str | None:
    try:
        require_bookmark_date(value)
    except ValueError as error:
        return str(error)
    return None


def _error(
    message: str,
    code: str,
    file_path: str | None,
    *,
    country_tag: str | None = None,
    ideology_id: str | None = None,
    dynamic_modifier_id: str | None = None,
    bookmark_name: str | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        message=message,
        severity="error",
        code=code,
        file_path=file_path,
        country_tag=country_tag,
        ideology_id=ideology_id,
        dynamic_modifier_id=dynamic_modifier_id,
        bookmark_name=bookmark_name,
    )
