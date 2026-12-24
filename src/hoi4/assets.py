"""Safe, optional-Pillow image helpers for HOI4 flags, portraits, and icons.

Pillow is imported lazily so the core SDK remains usable without image tooling.
No ImageMagick subprocess is required for the formats Pillow can read and write.
"""

from __future__ import annotations

import io
import os
import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any, Literal

from .errors import Hoi4Error
from .layers import relative_content_path
from .patching import (
    AssignmentSpan,
    append_assignment,
    block_bodies_equivalent,
    replace_assignment,
    replace_assignment_body,
    top_level_assignments,
)
from .paths import require_country_tag, require_script_id, resolve_mod_output_path
from .script import pdx_string
from .textio import decode_text


FLAG_SIZES: dict[str, tuple[int, int]] = {
    "large": (82, 52),
    "medium": (41, 26),
    "small": (10, 7),
}
VANILLA_FLAG_IDEOLOGIES: tuple[str, ...] = (
    "neutrality",
    "democratic",
    "fascism",
    "communism",
)
PORTRAIT_SIZE = (156, 210)
BOOKMARK_PICTURE_SIZE = (180, 104)
FOCUS_ICON_SIZE = (100, 88)
IDEA_ICON_SIZE = (65, 67)
DECISION_ICON_SIZE = (33, 32)
DECISION_CATEGORY_ICON_SIZE = (52, 40)
DECISION_CATEGORY_PICTURE_SIZE = (114, 101)
EVENT_PICTURE_SIZE = (210, 176)
NEWS_EVENT_PICTURE_SIZE = (397, 153)
FOCUS_SHINE_OVERLAY = "gfx/interface/goals/shine_overlay.dds"
DDS_LIMITATION = (
    "DDS export uses Pillow's single-level DXT encoder and does not generate mipmaps. "
    "DXT5 is the recommended portrait output. Older Pillow releases may not provide "
    "or may ignore the requested compression; upgrade Pillow or export a TGA portrait instead."
)

_ASSET_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_EXPORT_FORMATS: dict[str, str] = {
    ".bmp": "BMP",
    ".dds": "DDS",
    ".jpeg": "JPEG",
    ".jpg": "JPEG",
    ".png": "PNG",
    ".tga": "TGA",
    ".webp": "WEBP",
}


class ImageBackendUnavailableError(Hoi4Error, RuntimeError):
    """Raised when an image operation needs the optional Pillow dependency."""


class UnsupportedImageFormatError(Hoi4Error, ValueError):
    """Raised when an input or requested output is not supported safely."""


class DDSExportUnsupportedError(Hoi4Error, RuntimeError):
    """Raised when the active Pillow build cannot encode the requested DDS."""


@dataclass(frozen=True)
class FlagAssetSet:
    """The three HOI4 sizes generated for one tag/ideology combination."""

    tag: str
    ideology: str | None
    large: Path
    medium: Path
    small: Path

    @property
    def paths(self) -> tuple[Path, Path, Path]:
        """The large, medium and small flag files, in that order."""
        return self.large, self.medium, self.small


@dataclass(frozen=True)
class BookmarkPictureAsset:
    """Texture and sprite declaration created for a bookmark picture."""

    sprite_name: str
    texture: Path
    gfx: Path


def import_flag_to_mod(
    mod_root: str | Path,
    tag: str,
    src_image: str | Path,
    overwrite_vanilla: bool = False,
    *,
    ideologies: Iterable[str | None] | None = None,
    resize_mode: Literal["stretch", "cover", "contain"] = "stretch",
    overwrite: bool = True,
) -> tuple[FlagAssetSet, ...]:
    """Import a source image as the three TGA sizes HOI4 expects.

    ``overwrite_vanilla=True`` writes the base flag and the four vanilla ideology
    variants.  Alternatively, pass an explicit ``ideologies`` name or iterable
    where ``None`` means the unsuffixed base flag.
    """

    normalized_tag = require_country_tag(tag)
    if ideologies is not None and overwrite_vanilla:
        raise ValueError("Pass either overwrite_vanilla or ideologies, not both")
    if isinstance(ideologies, (bytes, bytearray)):
        raise TypeError("ideologies must be an ideology name or iterable of names, not bytes")
    selected_ideologies: tuple[str | None, ...]
    if ideologies is None:
        selected_ideologies = (None, *VANILLA_FLAG_IDEOLOGIES) if overwrite_vanilla else (None,)
    elif isinstance(ideologies, str):
        selected_ideologies = (ideologies,)
    else:
        selected_ideologies = tuple(ideologies)
    if not selected_ideologies:
        raise ValueError("At least one flag variant is required")
    selected_ideologies = tuple(
        dict.fromkeys(_require_ideology(value) for value in selected_ideologies)
    )

    root = _require_mod_root(mod_root)
    image = _open_raster(src_image)
    sets: list[FlagAssetSet] = []
    writes: list[tuple[Path, Any, str, dict[str, object]]] = []
    for ideology in selected_ideologies:
        suffix = "" if ideology is None else f"_{ideology}"
        targets = {
            "large": resolve_mod_output_path(root, f"gfx/flags/{normalized_tag}{suffix}.tga"),
            "medium": resolve_mod_output_path(
                root, f"gfx/flags/medium/{normalized_tag}{suffix}.tga"
            ),
            "small": resolve_mod_output_path(root, f"gfx/flags/small/{normalized_tag}{suffix}.tga"),
        }
        for size_name, target in targets.items():
            resized = _resize_image(image, FLAG_SIZES[size_name], resize_mode)
            writes.append((target, resized, "TGA", {}))
        sets.append(
            FlagAssetSet(
                tag=normalized_tag,
                ideology=ideology,
                large=targets["large"],
                medium=targets["medium"],
                small=targets["small"],
            )
        )
    _write_images_atomically(writes, overwrite=overwrite)
    return tuple(sets)


def find_flag_path(
    mod_root: str | Path,
    tag: str,
    *,
    ideology: str | None = None,
    size: Literal["large", "medium", "small"] = "large",
) -> Path | None:
    """Return an existing flag path without leaving ``mod_root``.

    Looks for ``gfx/flags/[medium/|small/]<TAG>[_<ideology>].tga`` in the mod
    only; ``None`` when there is no such file.

    Raises:
        ValueError: The tag, ideology or size is not valid.
        NotADirectoryError: ``mod_root`` is not a folder.
    """

    normalized_tag = require_country_tag(tag)
    normalized_ideology = _require_ideology(ideology)
    if size not in FLAG_SIZES:
        raise ValueError(f"Unknown flag size {size!r}; expected one of {tuple(FLAG_SIZES)}")
    root = _require_mod_root(mod_root, create=False)
    size_dir = "" if size == "large" else f"{size}/"
    suffix = "" if normalized_ideology is None else f"_{normalized_ideology}"
    path = resolve_mod_output_path(root, f"gfx/flags/{size_dir}{normalized_tag}{suffix}.tga")
    return path if path.is_file() else None


def export_flag_from_mod(
    mod_root: str | Path,
    tag: str,
    destination: str | Path,
    *,
    ideology: str | None = None,
    size: Literal["large", "medium", "small"] = "large",
    overwrite: bool = False,
) -> Path:
    """Export a mod TGA flag to PNG, JPEG, TGA, BMP, or WebP; written at once.

    The format follows the ending of ``destination``.

    Returns:
        The written file.

    Raises:
        FileNotFoundError: The mod has no such flag.
        FileExistsError: ``destination`` exists and ``overwrite`` is false.
        UnsupportedImageFormatError: The ending is not a supported format
            (DDS is refused for flags).
        ImageBackendUnavailableError: Pillow is not installed.
    """

    source = find_flag_path(mod_root, tag, ideology=ideology, size=size)
    if source is None:
        raise FileNotFoundError(f"No {size} flag found for {tag}")
    target = Path(destination).expanduser().resolve(strict=False)
    output_format = _output_format(target, allow_dds=False)
    image = _open_raster(source)
    image = _prepare_for_format(image, output_format)
    _write_images_atomically([(target, image, output_format, {})], overwrite=overwrite)
    return target


def import_portrait_to_mod(
    mod_root: str | Path,
    tag: str,
    name_slug: str,
    src_image: str | Path,
    *,
    output_format: Literal["dds", "tga"] = "dds",
    size: tuple[int, int] = PORTRAIT_SIZE,
    resize_mode: Literal["stretch", "cover", "contain"] = "cover",
    dds_compression: Literal["DXT1", "DXT3", "DXT5"] = "DXT5",
    overwrite: bool = True,
    crop: tuple[int, int, int, int] | None = None,
) -> Path:
    """Import a leader portrait at the standard 156x210 size by default.

    ``crop`` is a ``(left, upper, right, lower)`` box in pixels of the source
    image, cut out before the resize: for a face in a group photo, or for the
    square of a small advisor portrait. Without it ``"cover"`` keeps the
    centre of the image.

    DDS output is encoded directly with Pillow; ImageMagick is not used.  See
    :data:`DDS_LIMITATION` for the intentional codec/mipmap limitations.  TGA is
    available as a broadly supported lossless fallback.
    """

    normalized_tag = require_country_tag(tag)
    normalized_slug = _require_asset_stem(name_slug, label="portrait slug")
    if output_format not in {"dds", "tga"}:
        raise ValueError("Portrait output_format must be 'dds' or 'tga'")
    if size[0] <= 0 or size[1] <= 0:
        raise ValueError("Portrait dimensions must be positive")

    root = _require_mod_root(mod_root)
    source = _open_raster(src_image)
    if crop is not None:
        left, upper, right, lower = crop
        if not (0 <= left < right <= source.width and 0 <= upper < lower <= source.height):
            raise ValueError(
                f"Portrait crop {crop!r} is not a box inside the "
                f"{source.width}x{source.height} image (left, upper, right, lower)"
            )
        source = source.crop((left, upper, right, lower))
    image = _resize_image(source, size, resize_mode)
    target = resolve_mod_output_path(
        root, f"gfx/leaders/{normalized_tag}/{normalized_slug}.{output_format}"
    )
    pillow_format = output_format.upper()
    options: dict[str, object] = {}
    if pillow_format == "DDS":
        options["pixel_format"] = dds_compression
    _write_images_atomically(
        [(target, _prepare_for_format(image, pillow_format), pillow_format, options)],
        overwrite=overwrite,
    )
    return target


def find_portrait_path(
    mod_root: str | Path,
    tag: str,
    name_slug: str,
    *,
    preference: Iterable[str] = ("dds", "tga"),
) -> Path | None:
    """Find an existing portrait in a caller-defined format preference order.

    Looks for ``gfx/leaders/<TAG>/<name_slug>.<ext>`` in the mod only, trying
    each extension of ``preference`` (``dds``, ``tga`` or ``png``); ``None``
    when there is none.

    Raises:
        ValueError: The tag, slug or an extension is not valid.
        NotADirectoryError: ``mod_root`` is not a folder.
    """

    normalized_tag = require_country_tag(tag)
    normalized_slug = _require_asset_stem(name_slug, label="portrait slug")
    root = _require_mod_root(mod_root, create=False)
    if isinstance(preference, (bytes, bytearray)):
        raise TypeError(
            "preference must be a format name or iterable of format names, not bytes"
        )
    raw_preferences = (preference,) if isinstance(preference, str) else tuple(preference)
    validated_extensions: list[str] = []
    for extension in raw_preferences:
        normalized_extension = str(extension).lower().removeprefix(".")
        if normalized_extension not in {"dds", "tga", "png"}:
            raise ValueError(f"Unsupported portrait preference: {extension!r}")
        validated_extensions.append(normalized_extension)
    for normalized_extension in validated_extensions:
        candidate = resolve_mod_output_path(
            root,
            f"gfx/leaders/{normalized_tag}/{normalized_slug}.{normalized_extension}",
        )
        if candidate.is_file():
            return candidate
    return None


def export_portrait_from_mod(
    mod_root: str | Path,
    tag: str,
    name_slug: str,
    destination: str | Path,
    *,
    preference: Iterable[str] = ("dds", "tga"),
    dds_compression: Literal["DXT1", "DXT3", "DXT5"] = "DXT5",
    overwrite: bool = False,
) -> Path:
    """Export a portrait to a Pillow raster format, including DDS.

    DDS-to-DDS exports copy the original bytes and therefore preserve compression
    and mipmaps without requiring Pillow.  Any newly encoded DDS has the limitation
    documented by :data:`DDS_LIMITATION`. Written at once; the format follows
    the ending of ``destination``.

    Returns:
        The written file.

    Raises:
        FileNotFoundError: The mod has no such portrait.
        FileExistsError: ``destination`` exists and ``overwrite`` is false.
        UnsupportedImageFormatError: The ending is not a supported format.
        ImageBackendUnavailableError: Pillow is needed and not installed.
    """

    source = find_portrait_path(mod_root, tag, name_slug, preference=preference)
    if source is None:
        raise FileNotFoundError(f"No portrait found for {tag}/{name_slug}")
    target = Path(destination).expanduser().resolve(strict=False)
    output_format = _output_format(target, allow_dds=True)
    if source.suffix.lower() == ".dds" and output_format == "DDS":
        _copy_file_atomically(source, target, overwrite=overwrite)
        return target

    image = _prepare_for_format(_open_raster(source), output_format)
    options: dict[str, object] = {}
    if output_format == "DDS":
        options["pixel_format"] = dds_compression
    _write_images_atomically([(target, image, output_format, options)], overwrite=overwrite)
    return target


def write_portrait_gfx(
    mod_root: str | Path,
    tag: str,
    portrait_slug: str,
    *,
    portrait_path: str | Path | None = None,
    sprite_name: str | None = None,
    overwrite: bool = True,
) -> Path:
    """Write a non-clobbering, per-portrait ``.gfx`` sprite declaration."""

    root = _require_mod_root(mod_root)
    normalized_tag = require_country_tag(tag)
    normalized_slug = _require_asset_stem(portrait_slug, label="portrait slug")
    if portrait_path is None:
        selected_portrait = find_portrait_path(root, normalized_tag, normalized_slug)
        if selected_portrait is None:
            raise FileNotFoundError(f"No portrait found for {normalized_tag}/{normalized_slug}")
    else:
        selected_portrait = Path(portrait_path)
        if not selected_portrait.is_absolute():
            selected_portrait = root / selected_portrait
        selected_portrait = selected_portrait.resolve(strict=False)
        if not selected_portrait.is_relative_to(root):
            raise ValueError("Portrait texture path escapes the mod root")
        if not selected_portrait.is_file():
            raise FileNotFoundError(f"Portrait texture does not exist: {selected_portrait}")

    resolved_sprite_name = require_script_id(
        sprite_name or f"GFX_portrait_{normalized_tag}_{normalized_slug}",
        label="portrait sprite name",
    )
    texture_path = selected_portrait.relative_to(root).as_posix()
    output = resolve_mod_output_path(
        root, f"interface/{normalized_tag}_{normalized_slug}_portrait.gfx"
    )
    content = (
        "spriteTypes = {\n"
        "\tspriteType = {\n"
        f"\t\tname = {pdx_string(resolved_sprite_name)}\n"
        f"\t\ttexturefile = {pdx_string(texture_path)}\n"
        "\t}\n"
        "}\n"
    )
    _write_bytes_atomically(output, content.encode("utf-8"), overwrite=overwrite)
    return output


def import_bookmark_picture_to_mod(
    mod_root: str | Path,
    bookmark_key: str,
    src_image: str | Path,
    *,
    sprite_name: str | None = None,
    output_format: Literal["dds", "tga"] = "dds",
    resize_mode: Literal["stretch", "cover", "contain"] = "cover",
    dds_compression: Literal["DXT1", "DXT3", "DXT5"] = "DXT5",
    overwrite: bool = True,
) -> BookmarkPictureAsset:
    """Create a 180x104 bookmark texture and its ``spriteTypes`` declaration.

    Writes ``gfx/interface/<key>.<format>`` and
    ``interface/<key>_bookmark.gfx`` at once, outside any ``Mod``
    transaction; ``Mod`` has no staged version of this function.

    Args:
        sprite_name: Defaults to ``GFX_<bookmark_key>``.
        resize_mode: ``"cover"`` crops to fill, ``"contain"`` pads, and
            ``"stretch"`` distorts.

    Returns:
        The sprite name and the two written files.

    Raises:
        ValueError: The key, sprite name or format is not valid.
        FileNotFoundError: ``src_image`` does not exist.
        FileExistsError: A target exists and ``overwrite`` is false.
        UnsupportedImageFormatError: The image cannot be read.
        ImageBackendUnavailableError: Pillow is not installed.
    """

    root = _require_mod_root(mod_root)
    normalized_key = _require_asset_stem(bookmark_key, label="bookmark key")
    resolved_sprite = require_script_id(
        sprite_name or f"GFX_{normalized_key}", label="bookmark sprite name"
    )
    if output_format not in {"dds", "tga"}:
        raise ValueError("Bookmark output_format must be 'dds' or 'tga'")

    texture = resolve_mod_output_path(
        root, f"gfx/interface/{normalized_key.lower()}.{output_format}"
    )
    gfx = resolve_mod_output_path(root, f"interface/{normalized_key.lower()}_bookmark.gfx")
    image = _resize_image(_open_raster(src_image), BOOKMARK_PICTURE_SIZE, resize_mode)
    pillow_format = output_format.upper()
    options: dict[str, object] = {}
    if pillow_format == "DDS":
        options["pixel_format"] = dds_compression
    texture_path = texture.relative_to(root).as_posix()
    content = (
        "spriteTypes = {\n"
        "\tspriteType = {\n"
        f"\t\tname = {pdx_string(resolved_sprite)}\n"
        f"\t\ttexturefile = {pdx_string(texture_path)}\n"
        "\t}\n"
        "}\n"
    )
    _write_asset_batch_atomically(
        [(texture, _prepare_for_format(image, pillow_format), pillow_format, options)],
        [(gfx, content.encode("utf-8"))],
        overwrite=overwrite,
    )
    return BookmarkPictureAsset(sprite_name=resolved_sprite, texture=texture, gfx=gfx)


@dataclass(frozen=True)
class _IconKindSpec:
    label: str
    texture_dir: str
    sprite_prefix: str
    gfx_suffix: str
    size: tuple[int, int]
    resize_mode: Literal["stretch", "cover", "contain"] = "contain"


_ICON_KINDS: dict[str, _IconKindSpec] = {
    "focus": _IconKindSpec(
        "focus icon", "gfx/interface/goals", "GFX_", "goals", FOCUS_ICON_SIZE
    ),
    "idea": _IconKindSpec(
        "idea icon", "gfx/interface/ideas", "GFX_idea_", "ideas", IDEA_ICON_SIZE
    ),
    "decision": _IconKindSpec(
        "decision icon",
        "gfx/interface/decisions",
        "GFX_decision_",
        "decisions",
        DECISION_ICON_SIZE,
    ),
    "decision_category": _IconKindSpec(
        "decision category icon",
        "gfx/interface/decisions/categories",
        "GFX_decision_category_",
        "decisions",
        DECISION_CATEGORY_ICON_SIZE,
    ),
    "decision_category_picture": _IconKindSpec(
        "decision category picture",
        "gfx/interface/decisions/category_pictures",
        "GFX_decision_cat_picture_",
        "decisions",
        DECISION_CATEGORY_PICTURE_SIZE,
        "cover",
    ),
    "event": _IconKindSpec(
        "event picture",
        "gfx/event_pictures",
        "GFX_report_event_",
        "eventpictures",
        EVENT_PICTURE_SIZE,
        "cover",
    ),
    "news_event": _IconKindSpec(
        "news event picture",
        "gfx/event_pictures",
        "GFX_news_event_",
        "eventpictures",
        NEWS_EVENT_PICTURE_SIZE,
        "cover",
    ),
}
ICON_KINDS: tuple[str, ...] = tuple(_ICON_KINDS)


@dataclass(frozen=True)
class IconAsset:
    """Texture and sprite declarations created for one custom icon or picture.

    ``shine_sprite_name`` and ``shine_gfx`` are set only for focus icons
    imported with ``shine=True``.
    """

    kind: str
    name: str
    sprite_name: str
    texture: Path
    gfx: Path
    shine_sprite_name: str | None = None
    shine_gfx: Path | None = None


def render_sprite_type(
    sprite_name: str,
    texture_path: str,
    *,
    no_of_frames: int | None = None,
) -> str:
    """Render one plain ``SpriteType`` entry without a trailing newline.

    Raises:
        ValueError: ``sprite_name`` is invalid or ``no_of_frames`` is not a
            positive integer.
    """

    name = pdx_string(require_script_id(sprite_name, label="sprite name"))
    lines = [
        "SpriteType = {",
        f"\tname = {name}",
        f"\ttexturefile = {pdx_string(texture_path)}",
    ]
    if no_of_frames is not None:
        if (
            isinstance(no_of_frames, bool)
            or not isinstance(no_of_frames, int)
            or no_of_frames < 1
        ):
            raise ValueError(
                f"no_of_frames must be a positive integer, got {no_of_frames!r}"
            )
        lines.append(f"\tnoOfFrames = {no_of_frames}")
    lines.append("}")
    return "\n".join(lines)


def render_focus_shine_sprite(sprite_name: str, texture_path: str) -> str:
    """Render HOI4's standard animated focus-shine ``SpriteType`` entry."""

    name = pdx_string(require_script_id(sprite_name, label="shine sprite name"))
    texture = pdx_string(texture_path)
    overlay = pdx_string(FOCUS_SHINE_OVERLAY)
    animations = "".join(
        "\tanimation = {\n"
        f"\t\tanimationmaskfile = {texture}\n"
        f"\t\tanimationtexturefile = {overlay}\n"
        f"\t\tanimationrotation = {rotation}\n"
        "\t\tanimationlooping = no\n"
        "\t\tanimationtime = 0.75\n"
        "\t\tanimationdelay = 0\n"
        '\t\tanimationblendmode = "add"\n'
        '\t\tanimationtype = "scrolling"\n'
        "\t\tanimationrotationoffset = { x = 0.0 y = 0.0 }\n"
        "\t\tanimationtexturescale = { x = 1.0 y = 1.0 }\n"
        "\t}\n"
        for rotation in ("-90.0", "90.0")
    )
    return (
        "SpriteType = {\n"
        f"\tname = {name}\n"
        f"\ttexturefile = {texture}\n"
        '\teffectFile = "gfx/FX/buttonstate.lua"\n'
        f"{animations}"
        "\tlegacy_lazy_load = no\n"
        "}"
    )


def upsert_sprite_type(
    text: str,
    sprite_name: str,
    entry: str,
    *,
    overwrite: bool = True,
) -> str:
    """Insert or replace one sprite entry in ``spriteTypes`` source text.

    Entries are matched by their ``name`` value because the container holds
    repeated ``SpriteType`` keys. Every other byte of ``text`` is preserved, and
    an equivalent existing entry returns ``text`` unchanged. With
    ``overwrite=False`` a different existing entry raises ``FileExistsError``.
    Text without a ``spriteTypes`` block gets one.

    Returns:
        The new text.

    Raises:
        FileExistsError: A different entry of that name exists and
            ``overwrite`` is false.
        ValueError: ``entry`` is not one block assignment, or does not
            declare ``sprite_name``.
    """

    newline = "\r\n" if "\r\n" in text else "\n"
    entry_spans = top_level_assignments(entry)
    if len(entry_spans) != 1 or not entry_spans[0].is_block:
        raise ValueError("A sprite entry must be exactly one block assignment")
    entry_span = entry_spans[0]
    entry_body = entry[entry_span.body_start : entry_span.body_end]
    if _sprite_entry_name(entry_body) != sprite_name:
        raise ValueError(f"Sprite entry does not declare name {sprite_name!r}")
    lines = entry.strip().splitlines()

    containers = _sprite_containers(text)
    for container in containers:
        body = text[container.body_start : container.body_end]
        for span in top_level_assignments(body):
            if not span.is_block or not span.key.lower().endswith("spritetype"):
                continue
            current_body = body[span.body_start : span.body_end]
            if _sprite_entry_name(current_body) != sprite_name:
                continue
            if span.key.lower() == entry_span.key.lower() and block_bodies_equivalent(
                current_body, entry_body
            ):
                return text
            if not overwrite:
                raise FileExistsError(
                    f"Refusing to replace existing sprite {sprite_name!r}"
                )
            line_start = body.rfind("\n", 0, span.start) + 1
            prefix = body[line_start : span.start]
            indent = prefix if not prefix.strip() else ""
            rendered = (newline + indent).join(_retab(lines, indent))
            return replace_assignment_body(
                text, container, replace_assignment(body, span, rendered)
            )

    if containers:
        container = containers[-1]
        body = text[container.body_start : container.body_end]
        existing = top_level_assignments(body)
        if existing:
            line_start = body.rfind("\n", 0, existing[0].start) + 1
            prefix = body[line_start : existing[0].start]
            indent = prefix if not prefix.strip() else ""
            updated_body = append_assignment(
                body, newline.join(_retab(lines, indent))
            )
        else:
            updated_body = (
                newline + newline.join("\t" + line for line in lines) + newline
            )
        return replace_assignment_body(text, container, updated_body)

    block = newline.join(["spriteTypes = {", *("\t" + line for line in lines), "}"])
    updated = append_assignment(text, block)
    if not updated.endswith("\n"):
        updated += newline
    return updated


def default_icon_gfx_path(mod_root: str | Path, kind: str) -> str:
    """Return the mod-scoped ``interface/<mod>_<group>.gfx`` path for an icon kind."""

    spec = _icon_kind(kind)
    return _default_mod_gfx_path(mod_root, spec.gfx_suffix)


def default_ui_gfx_path(mod_root: str | Path) -> str:
    """Return the mod-scoped ``interface/<mod>_ui.gfx`` path for general UI sprites."""

    return _default_mod_gfx_path(mod_root, "ui")


def _default_mod_gfx_path(mod_root: str | Path, suffix: str) -> str:
    folder = Path(mod_root).expanduser().resolve(strict=False).name.lower()
    slug = re.sub(r"[^a-z0-9_]+", "_", folder).strip("_") or "mod"
    return f"interface/{slug}_{suffix}.gfx"


def _resolve_gfx_file(root: Path, gfx_file: str | Path | None, default_path: str) -> Path:
    gfx_relative = Path(gfx_file if gfx_file is not None else default_path)
    if gfx_relative.suffix.lower() != ".gfx":
        raise ValueError("Sprite declaration files must use the .gfx extension")
    gfx = resolve_mod_output_path(root, gfx_relative)
    if not gfx.is_relative_to(root / "interface"):
        raise ValueError("Sprite declaration files must live under interface/")
    return gfx


def _plan_gfx_declarations(
    root: Path,
    declarations: list[tuple[Path, str, str]],
    *,
    read: Callable[[Path], bytes | None],
    overwrite: bool,
    declared_gfx: Iterable[Path],
) -> dict[Path, bytes]:
    if isinstance(declared_gfx, (bytes, bytearray)):
        raise TypeError("declared_gfx must be a path or iterable of paths, not bytes")
    raw_declared: Iterable[str | Path] = (
        (declared_gfx,) if isinstance(declared_gfx, (str, Path)) else declared_gfx
    )
    cached_reads: dict[Path, bytes | None] = {}

    def read_cached(path: Path) -> bytes | None:
        if path not in cached_reads:
            cached_reads[path] = read(path)
        return cached_reads[path]

    candidate_gfx = sorted(
        {Path(other).resolve(strict=False) for other in raw_declared}
        | {target for target, _, _ in declarations}
    )
    for other_path in candidate_gfx:
        raw = read_cached(other_path)
        if raw is None:
            continue
        names = _declared_sprite_names(decode_text(raw))
        for target, declared_name, _ in declarations:
            if other_path == target:
                continue
            if declared_name in names:
                location = (
                    other_path.relative_to(root).as_posix()
                    if other_path.is_relative_to(root)
                    else str(other_path)
                )
                raise ValueError(
                    f"Sprite {declared_name!r} is already declared in {location}; "
                    "pass gfx_file= to update that file instead of duplicating it"
                )
    files: dict[Path, bytes] = {}
    for target, declared_name, entry in declarations:
        raw = read_cached(target)
        try:
            current = "" if raw is None else raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Sprite file is not valid UTF-8: {target}") from exc
        updated = upsert_sprite_type(current, declared_name, entry, overwrite=overwrite)
        if updated != current:
            files[target] = updated.encode("utf-8")
    return files


def plan_sprite_registration(
    mod_root: str | Path,
    sprite_name: str,
    texturefile: str | Path,
    *,
    read: Callable[[Path], bytes | None],
    gfx_file: str | Path | None = None,
    no_of_frames: int | None = None,
    overwrite: bool = False,
    declared_gfx: Iterable[Path] = (),
) -> tuple[str, Path, dict[Path, bytes]]:
    """Plan one ``SpriteType`` declaration in ``interface/*.gfx`` without writing."""

    root = Path(mod_root).expanduser().resolve(strict=False)
    resolved_sprite = require_script_id(sprite_name, label="sprite name")
    normalized_texture = relative_content_path(texturefile).as_posix()
    gfx = _resolve_gfx_file(root, gfx_file, default_ui_gfx_path(root))
    entry = render_sprite_type(
        resolved_sprite, normalized_texture, no_of_frames=no_of_frames
    )
    files = _plan_gfx_declarations(
        root,
        [(gfx, resolved_sprite, entry)],
        read=read,
        overwrite=overwrite,
        declared_gfx=declared_gfx,
    )
    return resolved_sprite, gfx, files


def plan_ui_sprite_asset(
    mod_root: str | Path,
    sprite_name: str,
    src_image: str | Path,
    *,
    read: Callable[[Path], bytes | None],
    texture_path: str | Path | None = None,
    gfx_file: str | Path | None = None,
    size: tuple[int, int] | None = None,
    resize_mode: Literal["stretch", "cover", "contain"] = "contain",
    dds_compression: Literal["DXT1", "DXT3", "DXT5"] = "DXT5",
    no_of_frames: int | None = None,
    overwrite: bool = False,
    declared_gfx: Iterable[Path] = (),
) -> tuple[str, Path, Path, dict[Path, bytes]]:
    """Plan one custom UI sprite texture import and ``.gfx`` declaration without writing."""

    root = Path(mod_root).expanduser().resolve(strict=False)
    resolved_sprite = require_script_id(sprite_name, label="sprite name")
    resolved_size: tuple[int, int] | None = None
    if size is not None:
        width, height = int(size[0]), int(size[1])
        if width <= 0 or height <= 0:
            raise ValueError("UI sprite dimensions must be positive")
        resolved_size = (width, height)

    if texture_path is None:
        raw_stem = resolved_sprite.removeprefix("GFX_") or resolved_sprite
        stem = _require_asset_stem(raw_stem, label="UI sprite name")
        texture = resolve_mod_output_path(root, f"gfx/interface/{stem}.dds")
    else:
        texture = resolve_mod_output_path(root, texture_path)
        if not texture.is_relative_to(root / "gfx"):
            raise ValueError("UI sprite texture must live under gfx/")
    suffix = texture.suffix.lower()
    if suffix not in {".dds", ".tga", ".png"}:
        raise UnsupportedImageFormatError(
            f"Unsupported UI sprite texture extension {texture.suffix!r}; "
            "expected .dds, .tga, or .png"
        )
    relative_texture = texture.relative_to(root).as_posix()
    gfx = _resolve_gfx_file(root, gfx_file, default_ui_gfx_path(root))
    entry = render_sprite_type(
        resolved_sprite, relative_texture, no_of_frames=no_of_frames
    )

    source = _open_raster(src_image)
    image = (
        _resize_image(source, resolved_size, resize_mode)
        if resolved_size is not None
        else source
    )
    output_format = suffix.removeprefix(".").upper()
    options: dict[str, object] = (
        {"pixel_format": dds_compression} if output_format == "DDS" else {}
    )
    content = _encode_image(_prepare_for_format(image, output_format), output_format, options)

    files: dict[Path, bytes] = {}
    current_texture = read(texture)
    if current_texture != content:
        if current_texture is not None and not overwrite:
            raise FileExistsError(f"Refusing to overwrite asset: {texture}")
        files[texture] = content

    gfx_files = _plan_gfx_declarations(
        root,
        [(gfx, resolved_sprite, entry)],
        read=read,
        overwrite=overwrite,
        declared_gfx=declared_gfx,
    )
    files.update(gfx_files)
    return resolved_sprite, texture, gfx, files


def plan_icon_asset(
    mod_root: str | Path,
    kind: str,
    name: str,
    src_image: str | Path,
    *,
    read: Callable[[Path], bytes | None],
    size: tuple[int, int] | None = None,
    resize_mode: Literal["stretch", "cover", "contain"] | None = None,
    shine: bool = False,
    gfx_file: str | Path | None = None,
    dds_compression: Literal["DXT1", "DXT3", "DXT5"] = "DXT5",
    overwrite: bool = False,
    declared_gfx: Iterable[Path] = (),
) -> tuple[IconAsset, dict[Path, bytes]]:
    """Plan one icon import without writing; return the asset and changed files.

    ``read`` returns the current bytes of a resolved mod path, or ``None`` when
    it is absent, so callers can overlay staged writes. ``declared_gfx`` lists
    other ``.gfx`` files whose sprite names must not be duplicated. Unchanged
    files are omitted from the returned mapping, so re-imports are no-ops.
    """

    spec = _icon_kind(kind)
    root = Path(mod_root).expanduser().resolve(strict=False)
    stem = _require_asset_stem(
        _strip_sprite_prefix(str(name), spec.sprite_prefix),
        label=f"{spec.label} name",
    )
    resolved_size = spec.size if size is None else (int(size[0]), int(size[1]))
    if resolved_size[0] <= 0 or resolved_size[1] <= 0:
        raise ValueError(f"{spec.label.capitalize()} dimensions must be positive")
    if shine and kind != "focus":
        raise ValueError("Only focus icons have shine sprites")
    sprite_name = require_script_id(f"{spec.sprite_prefix}{stem}", label="sprite name")

    texture = resolve_mod_output_path(root, f"{spec.texture_dir}/{stem}.dds")
    texture_path = texture.relative_to(root).as_posix()
    gfx_relative = Path(
        gfx_file if gfx_file is not None else default_icon_gfx_path(root, kind)
    )
    if gfx_relative.suffix.lower() != ".gfx":
        raise ValueError("Sprite declaration files must use the .gfx extension")
    gfx = resolve_mod_output_path(root, gfx_relative)
    if not gfx.is_relative_to(root / "interface"):
        raise ValueError("Sprite declaration files must live under interface/")
    declarations = [(gfx, sprite_name, render_sprite_type(sprite_name, texture_path))]
    shine_gfx: Path | None = None
    shine_sprite: str | None = None
    if shine:
        shine_gfx = gfx.with_name(f"{gfx.stem}_shine.gfx")
        shine_sprite = f"{sprite_name}_shine"
        declarations.append(
            (shine_gfx, shine_sprite, render_focus_shine_sprite(shine_sprite, texture_path))
        )

    image = _resize_image(
        _open_raster(src_image), resolved_size, resize_mode or spec.resize_mode
    )
    content = _encode_image(
        _prepare_for_format(image, "DDS"), "DDS", {"pixel_format": dds_compression}
    )

    files: dict[Path, bytes] = {}
    current_texture = read(texture)
    if current_texture != content:
        if current_texture is not None and not overwrite:
            raise FileExistsError(f"Refusing to overwrite asset: {texture}")
        files[texture] = content

    if isinstance(declared_gfx, (bytes, bytearray)):
        raise TypeError("declared_gfx must be a path or iterable of paths, not bytes")
    raw_declared: Iterable[str | Path] = (
        (declared_gfx,) if isinstance(declared_gfx, (str, Path)) else declared_gfx
    )
    cached_reads: dict[Path, bytes | None] = {}

    def read_cached(path: Path) -> bytes | None:
        if path not in cached_reads:
            cached_reads[path] = read(path)
        return cached_reads[path]

    candidate_gfx = sorted(
        {Path(other).resolve(strict=False) for other in raw_declared}
        | {target for target, _, _ in declarations}
    )
    for other_path in candidate_gfx:
        raw = read_cached(other_path)
        if raw is None:
            continue
        names = _declared_sprite_names(decode_text(raw))
        for target, declared_name, _ in declarations:
            if other_path == target:
                continue
            if declared_name in names:
                location = (
                    other_path.relative_to(root).as_posix()
                    if other_path.is_relative_to(root)
                    else str(other_path)
                )
                raise ValueError(
                    f"Sprite {declared_name!r} is already declared in {location}; "
                    "pass gfx_file= to update that file instead of duplicating it"
                )
    for target, declared_name, entry in declarations:
        raw = read_cached(target)
        try:
            current = "" if raw is None else raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Sprite file is not valid UTF-8: {target}") from exc
        updated = upsert_sprite_type(current, declared_name, entry, overwrite=overwrite)
        if updated != current:
            files[target] = updated.encode("utf-8")

    asset = IconAsset(
        kind=kind,
        name=stem,
        sprite_name=sprite_name,
        texture=texture,
        gfx=gfx,
        shine_sprite_name=shine_sprite,
        shine_gfx=shine_gfx,
    )
    return asset, files


def import_icon_to_mod(
    mod_root: str | Path,
    kind: str,
    name: str,
    src_image: str | Path,
    *,
    size: tuple[int, int] | None = None,
    resize_mode: Literal["stretch", "cover", "contain"] | None = None,
    shine: bool | None = None,
    gfx_file: str | Path | None = None,
    dds_compression: Literal["DXT1", "DXT3", "DXT5"] = "DXT5",
    overwrite: bool = False,
) -> IconAsset:
    """Immediately write a custom icon texture and merge its sprite declaration.

    ``kind`` is one of :data:`ICON_KINDS`. Default canvases match the most
    common vanilla textures: 100x88 focus icons, 65x67 idea icons, 33x32
    decision icons, 52x40 decision-category icons, 114x101 decision-category
    pictures, 210x176 report-event pictures, and 397x153 news-event pictures.
    Icons default to ``contain`` (transparent letterboxing); pictures to
    ``cover``.
    Focus icons also receive a ``GFX_<name>_shine`` sprite unless
    ``shine=False``. Existing ``.gfx`` files keep every other byte. The texture
    and declarations are committed as one rollback-capable batch.
    """

    root = _require_mod_root(mod_root)

    def read(path: Path) -> bytes | None:
        return path.read_bytes() if path.is_file() else None

    interface_dir = root / "interface"
    declared = (
        sorted(path for path in interface_dir.rglob("*.gfx") if path.is_file())
        if interface_dir.is_dir()
        else []
    )
    asset, files = plan_icon_asset(
        root,
        kind,
        name,
        src_image,
        read=read,
        size=size,
        resize_mode=resize_mode,
        shine=kind == "focus" if shine is None else shine,
        gfx_file=gfx_file,
        dds_compression=dds_compression,
        overwrite=overwrite,
        declared_gfx=declared,
    )
    if files:
        _write_asset_batch_atomically([], list(files.items()), overwrite=True)
    return asset


def _icon_kind(kind: str) -> _IconKindSpec:
    try:
        return _ICON_KINDS[kind]
    except KeyError as exc:
        raise ValueError(
            f"Unknown icon kind {kind!r}; expected one of {ICON_KINDS}"
        ) from exc


def _strip_sprite_prefix(name: str, prefix: str) -> str:
    stripped = name.strip()
    if stripped.startswith(prefix):
        return stripped.removeprefix(prefix)
    return stripped


def _sprite_containers(text: str) -> list[AssignmentSpan]:
    return [
        span
        for span in top_level_assignments(text)
        if span.is_block
        and span.key.lower() == "spritetypes"
        and span.body_start is not None
        and span.body_end is not None
    ]


def _retab(lines: list[str], indent: str) -> list[str]:
    """Re-express rendered tab indentation in a file's space-based style."""

    if not indent or "\t" in indent:
        return lines
    result: list[str] = []
    for line in lines:
        stripped = line.lstrip("\t")
        result.append(indent * (len(line) - len(stripped)) + stripped)
    return result


def _sprite_entry_name(body: str) -> str | None:
    for span in top_level_assignments(body):
        if span.key.lower() == "name" and not span.is_block:
            return body[span.value_start : span.value_end].strip().strip('"')
    return None


def _declared_sprite_names(text: str) -> set[str]:
    names: set[str] = set()
    try:
        for container in _sprite_containers(text):
            body = text[container.body_start : container.body_end]
            for span in top_level_assignments(body):
                if span.is_block and span.key.lower().endswith("spritetype"):
                    name = _sprite_entry_name(body[span.body_start : span.body_end])
                    if name:
                        names.add(name)
    except ValueError:
        return names
    return names


def _encode_image(image: Any, output_format: str, options: dict[str, object]) -> bytes:
    buffer = io.BytesIO()
    try:
        image.save(buffer, format=output_format, **options)
    except (KeyError, OSError, ValueError) as exc:
        if output_format == "DDS":
            raise DDSExportUnsupportedError(f"DDS export failed. {DDS_LIMITATION}") from exc
        raise UnsupportedImageFormatError(
            f"Pillow cannot encode {output_format} output"
        ) from exc
    content = buffer.getvalue()
    if output_format == "DDS":
        if content[:4] != b"DDS ":
            raise DDSExportUnsupportedError(
                f"Pillow did not produce a valid DDS file. {DDS_LIMITATION}"
            )
        requested = options.get("pixel_format")
        if isinstance(requested, str) and content[84:88] != requested.encode("ascii"):
            raise DDSExportUnsupportedError(
                f"Pillow did not produce the requested {requested} DDS. {DDS_LIMITATION}"
            )
    return content


def _require_pillow() -> tuple[Any, Any, type[Exception]]:
    try:
        Image = import_module("PIL.Image")
        ImageOps = import_module("PIL.ImageOps")
        UnidentifiedImageError = import_module("PIL").UnidentifiedImageError
    except (ImportError, AttributeError) as exc:
        raise ImageBackendUnavailableError(
            "Image operations require the optional Pillow dependency. Install Pillow and retry."
        ) from exc
    return Image, ImageOps, UnidentifiedImageError


def _open_raster(source: str | Path) -> Any:
    path = Path(source).expanduser().resolve(strict=False)
    if not path.is_file():
        raise FileNotFoundError(f"Image does not exist: {path}")
    if path.suffix.lower() == ".svg":
        raise UnsupportedImageFormatError(
            "SVG input needs an explicit rasterizer; convert it to PNG/TGA before importing. "
            "The SDK does not invoke ImageMagick implicitly."
        )
    Image, ImageOps, unidentified_error = _require_pillow()
    try:
        with Image.open(path) as opened:
            opened.load()
            return ImageOps.exif_transpose(opened).convert("RGBA").copy()
    except unidentified_error as exc:
        raise UnsupportedImageFormatError(f"Pillow cannot decode image: {path}") from exc
    except OSError as exc:
        if path.suffix.lower() == ".dds":
            raise UnsupportedImageFormatError(
                f"Pillow cannot decode this DDS variant: {path}. {DDS_LIMITATION}"
            ) from exc
        raise


def _resize_image(
    image: Any,
    size: tuple[int, int],
    mode: Literal["stretch", "cover", "contain"],
) -> Any:
    Image, ImageOps, _ = _require_pillow()
    resampling = getattr(Image, "Resampling", Image)
    lanczos = resampling.LANCZOS
    if mode == "stretch":
        return image.resize(size, lanczos)
    if mode == "cover":
        return ImageOps.fit(image, size, method=lanczos)
    if mode == "contain":
        contained = ImageOps.contain(image, size, method=lanczos)
        canvas = Image.new("RGBA", size, (0, 0, 0, 0))
        offset = ((size[0] - contained.width) // 2, (size[1] - contained.height) // 2)
        # Copy RGBA pixels directly; using their alpha as a mask applies it twice.
        canvas.paste(contained, offset)
        return canvas
    raise ValueError("resize_mode must be 'stretch', 'cover', or 'contain'")


def _prepare_for_format(image: Any, output_format: str) -> Any:
    if output_format in {"JPEG", "BMP"}:
        return image.convert("RGB")
    return image.convert("RGBA")


def _write_images_atomically(
    writes: list[tuple[Path, Any, str, dict[str, object]]],
    *,
    overwrite: bool,
) -> None:
    _write_asset_batch_atomically(writes, [], overwrite=overwrite)


def _write_asset_batch_atomically(
    image_writes: list[tuple[Path, Any, str, dict[str, object]]],
    byte_writes: list[tuple[Path, bytes]],
    *,
    overwrite: bool,
) -> None:
    """Commit related image and metadata files as one rollback-capable batch."""

    targets = [target for target, _, _, _ in image_writes]
    targets.extend(target for target, _ in byte_writes)
    if len(set(targets)) != len(targets):
        raise ValueError("An atomic asset batch may write each target only once")
    if not overwrite:
        existing = next(
            (
                target
                for target in targets
                if target.exists() or target.is_symlink()
            ),
            None,
        )
        if existing is not None:
            raise FileExistsError(f"Refusing to overwrite asset: {existing}")

    temporary_paths: dict[Path, Path] = {}
    backup_paths: dict[Path, Path] = {}
    committed: list[Path] = []
    commit_succeeded = False
    try:
        for target, image, output_format, options in image_writes:
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "wb", suffix=target.suffix, dir=target.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
            try:
                image.save(temporary, format=output_format, **options)
            except (KeyError, OSError, ValueError) as exc:
                temporary.unlink(missing_ok=True)
                if output_format == "DDS":
                    raise DDSExportUnsupportedError(f"DDS export failed. {DDS_LIMITATION}") from exc
                raise UnsupportedImageFormatError(
                    f"Pillow cannot encode {output_format} output: {target}"
                ) from exc
            if output_format == "DDS" and not _is_dds(temporary):
                temporary.unlink(missing_ok=True)
                raise DDSExportUnsupportedError(
                    f"Pillow did not produce a valid DDS file. {DDS_LIMITATION}"
                )
            if output_format == "DDS":
                requested = options.get("pixel_format")
                if isinstance(requested, str) and not _dds_uses_compression(
                    temporary, requested
                ):
                    temporary.unlink(missing_ok=True)
                    raise DDSExportUnsupportedError(
                        f"Pillow did not produce the requested {requested} DDS. "
                        f"{DDS_LIMITATION}"
                    )
            temporary_paths[target] = temporary
        for target, content in byte_writes:
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "wb", suffix=target.suffix, dir=target.parent, delete=False
            ) as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
                temporary_paths[target] = Path(handle.name)
        for target in temporary_paths:
            if target.is_dir() and not target.is_symlink():
                raise IsADirectoryError(f"Asset target is a directory: {target}")
            if not target.exists() and not target.is_symlink():
                continue
            with tempfile.NamedTemporaryFile(
                "wb", prefix=".hoi4-image-backup-", dir=target.parent, delete=False
            ) as handle:
                backup = Path(handle.name)
            try:
                os.replace(target, backup)
            except Exception:
                backup.unlink(missing_ok=True)
                raise
            backup_paths[target] = backup
        for target, temporary in temporary_paths.items():
            os.replace(temporary, target)
            committed.append(target)
        commit_succeeded = True
    except Exception as error:
        rollback_errors: list[OSError] = []
        for target in reversed(committed):
            if target in backup_paths:
                continue
            try:
                target.unlink(missing_ok=True)
            except OSError as rollback_error:
                rollback_errors.append(rollback_error)
        for target, backup in reversed(tuple(backup_paths.items())):
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(backup, target)
            except OSError as rollback_error:
                rollback_errors.append(rollback_error)
        if rollback_errors:
            retained = [str(path) for path in backup_paths.values() if path.exists()]
            detail = f"; retained backups: {', '.join(retained)}" if retained else ""
            raise RuntimeError(f"Asset batch rollback was incomplete{detail}") from error
        raise
    finally:
        for temporary in temporary_paths.values():
            temporary.unlink(missing_ok=True)
        if commit_succeeded:
            for backup in backup_paths.values():
                backup.unlink(missing_ok=True)


def _copy_file_atomically(source: Path, target: Path, *, overwrite: bool) -> None:
    if source.resolve(strict=False) == target.resolve(strict=False):
        return
    _write_bytes_atomically(target, source.read_bytes(), overwrite=overwrite)


def _write_bytes_atomically(target: Path, content: bytes, *, overwrite: bool) -> None:
    if target.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite file: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=target.parent, delete=False) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
            temporary = Path(handle.name)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _require_mod_root(mod_root: str | Path, *, create: bool = True) -> Path:
    root = Path(mod_root).expanduser().resolve(strict=False)
    if root.exists() and not root.is_dir():
        raise NotADirectoryError(f"Mod root is not a directory: {root}")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _require_asset_stem(value: str, *, label: str) -> str:
    text = str(value)
    if not _ASSET_STEM_RE.fullmatch(text) or text in {".", ".."}:
        raise ValueError(
            f"Invalid {label} {value!r}; expected a filename-safe alphanumeric identifier"
        )
    return text


def _require_ideology(value: str | None) -> str | None:
    if value is None:
        return None
    return _require_asset_stem(value, label="flag ideology")


def _output_format(path: Path, *, allow_dds: bool) -> str:
    try:
        output_format = _EXPORT_FORMATS[path.suffix.lower()]
    except KeyError as exc:
        supported = ", ".join(
            extension for extension in _EXPORT_FORMATS if allow_dds or extension != ".dds"
        )
        raise UnsupportedImageFormatError(
            f"Unsupported output extension {path.suffix!r}; expected one of: {supported}"
        ) from exc
    if output_format == "DDS" and not allow_dds:
        raise UnsupportedImageFormatError("HOI4 flags use TGA, not DDS")
    return output_format


def _is_dds(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == b"DDS "
    except OSError:
        return False


def _dds_uses_compression(path: Path, compression: str) -> bool:
    try:
        with path.open("rb") as handle:
            header = handle.read(88)
    except OSError:
        return False
    return len(header) >= 88 and header[84:88] == compression.encode("ascii")
