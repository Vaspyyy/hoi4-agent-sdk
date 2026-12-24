"""Pure-Python export of generated territory and province data to HOI4 files."""

from __future__ import annotations

import csv
import io
import json
import math
import os
import struct
import tempfile
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeAlias, runtime_checkable

import numpy as np  # type: ignore[import-not-found]
from PIL import Image  # type: ignore[import-not-found]
from scipy.ndimage import sobel  # type: ignore[import-untyped]

from ..progress import ProgressCallback as EventProgressCallback
from ..progress import report_progress
from .progress import CancelCallback, Progress, ProgressCallback, check_cancelled

DEFAULT_MAP = """\
definitions = "definition.csv"
provinces = "provinces.bmp"
positions = "positions.txt"
terrain = "terrain.bmp"
rivers = "rivers.bmp"
heightmap = "heightmap.bmp"
tree_definition = "trees.bmp"
continent = "continent.txt"
adjacency_rules = "adjacency_rules.txt"
adjacencies = "adjacencies.csv"
ambient_object = "ambient_object.txt"
seasons = "seasons.txt"
tree = { 3 4 7 10 }
"""

SEASONS = """\
winter = { start_date=00.12.01 end_date=00.02.10 }
spring = { start_date=00.03.10 end_date=00.04.22 }
summer = { start_date=00.05.20 end_date=00.09.10 }
autumn = { start_date=00.10.10 end_date=00.10.31 }
"""

_WEATHER_PERIODS = (
    ("0.0", "30.0", -6, 12),
    ("0.1", "27.1", -7, 12),
    ("0.2", "30.2", -2, 15),
    ("0.3", "29.3", 1, 16),
    ("0.4", "30.4", 4, 19),
    ("0.5", "29.5", 8, 22),
    ("0.6", "30.6", 9, 24),
    ("0.7", "30.7", 9, 25),
    ("0.8", "29.8", 6, 22),
    ("0.9", "30.9", 3, 18),
    ("0.10", "29.10", -1, 15),
    ("0.11", "30.11", -5, 13),
)

_GENERATED_MANIFEST = Path("map/.hoi4-agent-sdk-generated.json")

_VALID_ADJACENCY_KINDS = frozenset({"", "sea", "canal", "impassable", "lake", "river"})
_WORLD_NORMAL_SLOPE_SCALE = 0.055
_MAX_RAILWAY_LEVEL = 5
_WATER_TYPES = frozenset({"ocean", "sea", "lake"})
_OCEAN_TYPES = frozenset({"ocean", "sea"})
_DEFAULT_RESOURCES = ("aluminium", "chromium", "oil", "rubber", "steel", "tungsten")


@runtime_checkable
class _RailwayLike(Protocol):
    @property
    def level(self) -> int: ...

    @property
    def provinces(self) -> Sequence[int]: ...


@dataclass(frozen=True, slots=True)
class MapAdjacency:
    """An explicit crossing, canal, or impassable border for ``map/adjacencies.csv``."""

    from_province: int
    to_province: int
    kind: str = "sea"
    through_province: int = -1
    start_x: int = -1
    start_y: int = -1
    stop_x: int = -1
    stop_y: int = -1
    rule_name: str = ""
    comment: str = ""

    def __post_init__(self) -> None:
        if self.from_province <= 0 or self.to_province <= 0:
            raise ValueError(
                "MapAdjacency from_province and to_province must be positive integers"
            )
        if self.from_province == self.to_province:
            raise ValueError(
                f"MapAdjacency cannot connect province {self.from_province} to itself"
            )
        normalised_kind = self.kind.strip().lower()
        if normalised_kind not in _VALID_ADJACENCY_KINDS:
            allowed = ", ".join(repr(item) for item in sorted(_VALID_ADJACENCY_KINDS))
            raise ValueError(
                f"Unsupported MapAdjacency kind {self.kind!r}; expected one of {allowed}"
            )
        object.__setattr__(self, "kind", normalised_kind)


@dataclass(frozen=True, slots=True)
class MapRailway:
    """An authored railway line for ``map/railways.txt``."""

    level: int
    provinces: tuple[int, ...]

    def __post_init__(self) -> None:
        normalised = tuple(int(province) for province in self.provinces)
        object.__setattr__(self, "provinces", normalised)
        if not 1 <= self.level <= _MAX_RAILWAY_LEVEL:
            raise ValueError(
                f"MapRailway level must be between 1 and {_MAX_RAILWAY_LEVEL}, got {self.level}"
            )
        if len(normalised) < 2:
            raise ValueError("MapRailway must include at least two provinces")
        if any(province <= 0 for province in normalised):
            raise ValueError("MapRailway province IDs must be positive integers")


RailwaySpec: TypeAlias = (
    MapRailway | _RailwayLike | tuple[int, Sequence[int]] | Sequence[int] | Mapping[str, Any]
)
WaterColormapInput: TypeAlias = Image.Image | Sequence[Image.Image] | Mapping[int, Image.Image]


@dataclass(slots=True)
class _ProvinceRaster:
    """Decoded province-ID raster shared across adjacency, coast, and centroid passes."""

    width: int
    height: int
    ids: np.ndarray
    dense: np.ndarray
    sorted_ids: np.ndarray
    unmatched_count: int


@dataclass(frozen=True, slots=True)
class TotalConversionProfile:
    """Explicit resources needed when generated maps replace vanilla content."""

    scaffold_root: str | Path | None = None
    blank_vanilla_country_tags: bool = True


def _stage_total_conversion_profile(
    staged_root: Path,
    profile: TotalConversionProfile,
    hoi4_install: str | Path | None,
) -> int:
    copied = 0
    if profile.scaffold_root is not None:
        scaffold = Path(profile.scaffold_root).expanduser().resolve(strict=False)
        if not scaffold.is_dir():
            raise NotADirectoryError(f"Total-conversion scaffold is not a directory: {scaffold}")
        for source in sorted(scaffold.rglob("*")):
            if source.is_symlink():
                raise ValueError(f"Total-conversion scaffold contains a symlink: {source}")
            if not source.is_file():
                continue
            if (
                source.name == ".gitkeep"
                or source.suffix.lower() == ".md"
                or (source.name.startswith("descriptor") and source.suffix == ".mod")
                or source.name.startswith("colourMappings")
            ):
                continue
            relative = source.relative_to(scaffold)
            target = staged_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            copied += 1

    if profile.blank_vanilla_country_tags:
        tag_names: list[str] = []
        if hoi4_install is not None:
            tag_dir = Path(hoi4_install) / "common" / "country_tags"
            if tag_dir.is_dir():
                tag_names = sorted(path.name for path in tag_dir.glob("*.txt") if path.is_file())
        if not tag_names:
            tag_names = ["00_countries.txt", "zz_dynamic_countries.txt"]
        destination = staged_root / "common" / "country_tags"
        destination.mkdir(parents=True, exist_ok=True)
        for name in tag_names:
            _write(destination / name, "# HOI4 Agent SDK total-conversion override\n")
    return copied


def _write(path: str | Path, content: str, *, bom: bool = False) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(("\ufeff" if bom else "") + content, encoding="utf-8")


def _integer_id(value: object) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    digits = "".join(
        character for character in str(value) if character.isascii() and character.isdigit()
    )
    if not digits:
        raise ValueError(f"ID has no numeric component: {value!r}")
    return int(digits)


def _normalise_records(
    province_data: list[dict[str, Any]], territory_data: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    provinces = [dict(item) for item in province_data]
    territories = [dict(item) for item in territory_data]
    for item in provinces:
        item["province_id"] = _integer_id(item["province_id"])
        if item.get("territory_id") not in (None, ""):
            item["territory_id"] = _integer_id(item["territory_id"])
    for item in territories:
        item["territory_id"] = _integer_id(item["territory_id"])
        item["province_ids"] = [_integer_id(value) for value in item.get("province_ids", [])]
    return provinces, territories


def _packed_pixels(image: Image.Image) -> np.ndarray:
    array = np.asarray(image.convert("RGB"), dtype=np.uint32)
    return (array[..., 0] << 16) | (array[..., 1] << 8) | array[..., 2]


def _packed_color(item: Mapping[str, Any]) -> int:
    if "R" in item and "G" in item and "B" in item:
        return int(item["R"]) << 16 | int(item["G"]) << 8 | int(item["B"])
    raw = item.get("rgb", item.get("color"))
    if raw is not None and len(raw) == 3:
        return int(raw[0]) << 16 | int(raw[1]) << 8 | int(raw[2])
    raise KeyError("Province metadata entry must provide R/G/B, rgb, or color")


def _decode_province_raster(
    province_data: Sequence[Mapping[str, Any]], province_image: Image.Image
) -> _ProvinceRaster:
    pixels = _packed_pixels(province_image)
    height, width = int(pixels.shape[0]), int(pixels.shape[1])
    color_to_id = {
        _packed_color(item): _integer_id(item["province_id"]) for item in province_data
    }
    if not color_to_id:
        empty = np.full((height, width), -1, dtype=np.int32)
        return _ProvinceRaster(
            width=width,
            height=height,
            ids=empty,
            dense=empty,
            sorted_ids=np.empty(0, dtype=np.int64),
            unmatched_count=int(pixels.size),
        )
    colors_arr = np.fromiter(color_to_id.keys(), dtype=np.uint32, count=len(color_to_id))
    ids_arr = np.fromiter(color_to_id.values(), dtype=np.int64, count=len(color_to_id))
    order = np.argsort(colors_arr)
    sorted_colors = colors_arr[order]
    sorted_ids = ids_arr[order]

    flat = pixels.ravel()
    positions = np.searchsorted(sorted_colors, flat)
    clipped = np.minimum(positions, len(sorted_colors) - 1)
    matched = sorted_colors[clipped] == flat
    unmatched_count = int(flat.size - int(np.count_nonzero(matched)))
    dense = np.where(matched, clipped.astype(np.int32), -1).reshape(height, width)
    ids = np.where(matched, sorted_ids[clipped], -1).reshape(height, width)
    return _ProvinceRaster(
        width=width,
        height=height,
        ids=ids,
        dense=dense,
        sorted_ids=sorted_ids,
        unmatched_count=unmatched_count,
    )


def _province_id_array(
    province_data: Sequence[Mapping[str, Any]], province_image: Image.Image
) -> tuple[np.ndarray, np.ndarray]:
    raster = _decode_province_raster(province_data, province_image)
    water_ids = {
        _integer_id(item["province_id"])
        for item in province_data
        if item.get("province_type") in _WATER_TYPES
    }
    return raster.ids, np.isin(raster.ids, list(water_ids))


def _is_x_crossing_2x2(tl: int, tr: int, bl: int, br: int) -> bool:
    if tl in (tr, bl) or br in (tr, bl):
        return False
    # Either all 4 corners are distinct, or it is a diagonal checkerboard (tl == br and tr == bl).
    return (tl != br and tr != bl) or (tl == br and tr == bl)


def _find_x_crossing_coords(packed: np.ndarray, *, wrap_east_west: bool = False) -> list[tuple[int, int]]:
    height, width = int(packed.shape[0]), int(packed.shape[1])
    if height < 2 or width < 2:
        return []
    tl = packed[:-1, :-1]
    tr = packed[:-1, 1:]
    bl = packed[1:, :-1]
    br = packed[1:, 1:]
    four_distinct = (
        (tl != tr) & (tl != bl) & (tl != br) & (tr != bl) & (tr != br) & (bl != br)
    )
    checker = (tl == br) & (tr == bl) & (tl != tr)
    ys, xs = np.where(four_distinct | checker)
    coords: list[tuple[int, int]] = [
        (int(x), int(y)) for y, x in zip(ys.tolist(), xs.tolist(), strict=True)
    ]
    if wrap_east_west and width >= 2:
        wtl = packed[:-1, width - 1]
        wtr = packed[:-1, 0]
        wbl = packed[1:, width - 1]
        wbr = packed[1:, 0]
        w_four = (
            (wtl != wtr) & (wtl != wbl) & (wtl != wbr) & (wtr != wbl) & (wtr != wbr) & (wbl != wbr)
        )
        w_check = (wtl == wbr) & (wtr == wbl) & (wtl != wtr)
        for y in np.where(w_four | w_check)[0].tolist():
            coords.append((width - 1, int(y)))
    coords.sort(key=lambda item: (item[1], item[0]))
    return coords


def find_x_crossings(
    provinces_image: Image.Image,
    *,
    wrap_east_west: bool = False,
) -> list[tuple[int, int]]:
    """Return sorted ``(x, y)`` top-left coordinates of every invalid 2x2 X-crossing.

    Flags both 4-distinct-province corners and diagonal checkerboards, which HOI4
    rejects with ``Map invalid X crossing``.
    """

    packed = _packed_pixels(provinces_image)
    return _find_x_crossing_coords(packed, wrap_east_west=wrap_east_west)


def _incident_x_crossings(
    packed: np.ndarray,
    py: int,
    px: int,
    *,
    wrap_east_west: bool,
) -> int:
    height, width = int(packed.shape[0]), int(packed.shape[1])
    count = 0
    for dy in (-1, 0):
        wy = py + dy
        if wy < 0 or wy + 1 >= height:
            continue
        for dx in (-1, 0):
            wx = px + dx
            if wrap_east_west:
                wx0 = wx % width
                wx1 = (wx + 1) % width
            else:
                if wx < 0 or wx + 1 >= width:
                    continue
                wx0 = wx
                wx1 = wx + 1
            if _is_x_crossing_2x2(
                int(packed[wy, wx0]),
                int(packed[wy, wx1]),
                int(packed[wy + 1, wx0]),
                int(packed[wy + 1, wx1]),
            ):
                count += 1
    return count


def _is_local_simple_point(
    packed: np.ndarray,
    py: int,
    px: int,
    color: int,
    *,
    wrap_east_west: bool,
) -> bool:
    """Return True if removing ``(py, px)`` preserves local 4-connectivity of ``color``."""

    height, width = int(packed.shape[0]), int(packed.shape[1])

    def has_color(ny: int, nx: int) -> bool:
        if ny < 0 or ny >= height:
            return False
        if wrap_east_west:
            nx %= width
        elif nx < 0 or nx >= width:
            return False
        return int(packed[ny, nx]) == color

    ring: set[tuple[int, int]] = set()
    ortho_neighbors: list[tuple[int, int]] = []
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            if has_color(py + dy, px + dx):
                ring.add((dy, dx))
                if abs(dy) + abs(dx) == 1:
                    ortho_neighbors.append((dy, dx))
    if len(ortho_neighbors) <= 1:
        return True
    visited: set[tuple[int, int]] = {ortho_neighbors[0]}
    queue: deque[tuple[int, int]] = deque([ortho_neighbors[0]])
    while queue:
        cy, cx = queue.popleft()
        for step_y, step_x in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nxt = (cy + step_y, cx + step_x)
            if nxt in ring and nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return all(nb in visited for nb in ortho_neighbors)


def repair_x_crossings(
    provinces_image: Image.Image,
    *,
    province_data: Sequence[Mapping[str, Any]] | None = None,
    wrap_east_west: bool = False,
    max_passes: int = 32,
) -> tuple[Image.Image, int]:
    """Deterministically eliminate 2x2 X-crossings while preserving province connectivity.

    Replaces one corner pixel per invalid 2x2 window with an orthogonal neighbor
    from the same window, requiring a local simple point (preserving 4-connectivity),
    avoiding new crossings, never erasing a 1-pixel province, and (when
    ``province_data`` is provided) preserving ``province_type`` (land vs sea) and
    ``territory_id`` boundaries. Crossings where every candidate would disconnect
    its province are left untouched rather than splitting a province.

    Returns:
        ``(repaired_rgb_image, pixels_changed)``.

    Raises:
        ValueError: ``max_passes`` is less than 1.
    """

    if max_passes < 1:
        raise ValueError(f"max_passes must be >= 1, got {max_passes}")
    packed = _packed_pixels(provinces_image).copy()
    height, width = int(packed.shape[0]), int(packed.shape[1])
    if height < 2 or width < 2:
        return provinces_image.convert("RGB").copy(), 0

    color_type: dict[int, str] = {}
    color_territory: dict[int, int] = {}
    if province_data is not None:
        for item in province_data:
            try:
                packed_rgb = _packed_color(item)
            except KeyError:
                continue
            ptype = str(item.get("province_type", item.get("type", "land"))).strip().lower()
            color_type[packed_rgb] = "water" if ptype in _WATER_TYPES else "land"
            raw_tid = item.get("territory_id")
            if raw_tid in (None, ""):
                raw_tid = item.get("state_id")
            if raw_tid not in (None, ""):
                color_territory[packed_rgb] = _integer_id(raw_tid)

    unique_colors, unique_counts = np.unique(packed, return_counts=True)
    counts: dict[int, int] = {
        int(color): int(count)
        for color, count in zip(unique_colors.tolist(), unique_counts.tolist(), strict=True)
    }

    repairs = 0
    for _ in range(max_passes):
        coords = _find_x_crossing_coords(packed, wrap_east_west=wrap_east_west)
        if not coords:
            break
        changed_in_pass = 0
        for wx, wy in coords:
            wx1 = (wx + 1) % width if wrap_east_west else wx + 1
            tl = int(packed[wy, wx])
            tr = int(packed[wy, wx1])
            bl = int(packed[wy + 1, wx])
            br = int(packed[wy + 1, wx1])
            if not _is_x_crossing_2x2(tl, tr, bl, br):
                continue

            # 8 orthogonal single-pixel replacement candidates inside this 2x2 window.
            options = (
                (wy, wx, tl, tr),
                (wy, wx, tl, bl),
                (wy, wx1, tr, tl),
                (wy, wx1, tr, br),
                (wy + 1, wx, bl, tl),
                (wy + 1, wx, bl, br),
                (wy + 1, wx1, br, tr),
                (wy + 1, wx1, br, bl),
            )
            best_score: tuple[int, int, int, int, int, int, int, int] | None = None
            best_move: tuple[int, int, int, int] | None = None
            for py, px, old_color, new_color in options:
                if old_color == new_color or counts.get(old_color, 0) <= 1:
                    continue
                if not _is_local_simple_point(
                    packed, py, px, old_color, wrap_east_west=wrap_east_west
                ):
                    continue
                before = _incident_x_crossings(packed, py, px, wrap_east_west=wrap_east_west)
                packed[py, px] = new_color
                after = _incident_x_crossings(packed, py, px, wrap_east_west=wrap_east_west)
                packed[py, px] = old_color
                if after >= before:
                    continue
                same_type = (
                    color_type.get(old_color) == color_type.get(new_color)
                    if old_color in color_type and new_color in color_type
                    else True
                )
                same_territory = (
                    color_territory.get(old_color) == color_territory.get(new_color)
                    if old_color in color_territory and new_color in color_territory
                    else True
                )
                score = (
                    0 if after == 0 else 1,
                    0 if same_type else 1,
                    0 if same_territory else 1,
                    after - before,
                    -counts.get(old_color, 0),
                    -counts.get(new_color, 0),
                    py,
                    px,
                )
                if best_score is None or score < best_score:
                    best_score = score
                    best_move = (py, px, old_color, new_color)

            if best_move is not None:
                py, px, old_color, new_color = best_move
                packed[py, px] = new_color
                counts[old_color] = counts.get(old_color, 1) - 1
                counts[new_color] = counts.get(new_color, 0) + 1
                repairs += 1
                changed_in_pass += 1
        if changed_in_pass == 0:
            break

    rgb = np.empty((height, width, 3), dtype=np.uint8)
    rgb[..., 0] = ((packed >> 16) & 0xFF).astype(np.uint8)
    rgb[..., 1] = ((packed >> 8) & 0xFF).astype(np.uint8)
    rgb[..., 2] = (packed & 0xFF).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB"), repairs


def _oversized_boxes_from_raster(
    raster: _ProvinceRaster,
    *,
    max_width: int | None = None,
    max_height: int | None = None,
) -> list[dict[str, int]]:
    limit_w = max_width if max_width is not None else max(1, raster.width // 8 - 2)
    limit_h = max_height if max_height is not None else max(1, raster.height // 8 - 2)
    if limit_w < 1 or limit_h < 1:
        raise ValueError(f"max_width and max_height must be >= 1, got ({limit_w}, {limit_h})")
    num_provinces = int(raster.sorted_ids.size)
    if num_provinces == 0:
        return []
    flat = raster.dense.ravel()
    valid = flat >= 0
    if not np.any(valid):
        return []
    indices = flat[valid]
    flat_pos = np.flatnonzero(valid)
    ys, xs = np.divmod(flat_pos, raster.width)

    min_x = np.full(num_provinces, raster.width, dtype=np.int64)
    max_x = np.full(num_provinces, -1, dtype=np.int64)
    min_y = np.full(num_provinces, raster.height, dtype=np.int64)
    max_y = np.full(num_provinces, -1, dtype=np.int64)
    np.minimum.at(min_x, indices, xs)
    np.maximum.at(max_x, indices, xs)
    np.minimum.at(min_y, indices, ys)
    np.maximum.at(max_y, indices, ys)

    present = max_x >= 0
    box_w = max_x - min_x + 1
    box_h = max_y - min_y + 1
    oversized = np.flatnonzero(present & ((box_w > limit_w) | (box_h > limit_h)))
    rows: list[dict[str, int]] = []
    for idx in oversized.tolist():
        rows.append(
            {
                "province_id": int(raster.sorted_ids[idx]),
                "width": int(box_w[idx]),
                "height": int(box_h[idx]),
                "max_width": int(limit_w),
                "max_height": int(limit_h),
                "min_x": int(min_x[idx]),
                "max_x": int(max_x[idx]),
                "min_y": int(min_y[idx]),
                "max_y": int(max_y[idx]),
            }
        )
    rows.sort(key=lambda item: item["province_id"])
    return rows


def find_oversized_province_boxes(
    province_data: Sequence[Mapping[str, Any]],
    province_image: Image.Image,
    *,
    max_width: int | None = None,
    max_height: int | None = None,
) -> list[dict[str, int]]:
    """Return provinces whose bounding box exceeds HOI4's ``TOO LARGE BOX`` limit.

    By default uses HOI4's engine thresholds (``width > W // 8 - 2`` or
    ``height > H // 8 - 2``, i.e. ``>= W // 8 - 1`` / ``>= H // 8 - 1``).
    """

    raster = _decode_province_raster(province_data, province_image)
    return _oversized_boxes_from_raster(raster, max_width=max_width, max_height=max_height)


def _sea_adjacency_graph(
    sea_ids: set[int],
    adjacencies: set[tuple[int, int]],
) -> dict[int, set[int]]:
    graph: dict[int, set[int]] = {pid: set() for pid in sea_ids}
    for first, second in adjacencies:
        if first in sea_ids and second in sea_ids:
            graph[first].add(second)
            graph[second].add(first)
    return graph


def _connected_components_in_set(
    members: Sequence[int],
    graph: Mapping[int, set[int]],
) -> list[list[int]]:
    member_set = set(members)
    visited: set[int] = set()
    components: list[list[int]] = []
    for start in sorted(member_set):
        if start in visited:
            continue
        comp: list[int] = []
        queue: deque[int] = deque([start])
        visited.add(start)
        while queue:
            node = queue.popleft()
            comp.append(node)
            for nb in sorted(graph.get(node, ())):
                if nb in member_set and nb not in visited:
                    visited.add(nb)
                    queue.append(nb)
        comp.sort()
        components.append(comp)
    # Main component first: largest province count, tie-break smallest min province ID.
    components.sort(key=lambda item: (-len(item), item[0]))
    return components


def find_fractioned_naval_regions(
    territory_data: Sequence[Mapping[str, Any]],
    province_data: Sequence[Mapping[str, Any]],
    adjacencies: set[tuple[int, int]],
) -> list[dict[str, Any]]:
    """Return naval strategic regions whose sea provinces are not 4-connected.

    HOI4 rejects disconnected naval strategic regions with
    ``MAP_ERROR: Naval strategic region ... is fractioned!``.
    """

    sea_ids = {
        _integer_id(item["province_id"])
        for item in province_data
        if str(item.get("province_type", "land")).strip().lower() in _OCEAN_TYPES
    }
    if not sea_ids:
        return []
    graph = _sea_adjacency_graph(sea_ids, adjacencies)

    by_territory: dict[int, list[int]] = {}
    for province in province_data:
        tid = province.get("territory_id")
        if tid not in (None, ""):
            by_territory.setdefault(_integer_id(tid), []).append(
                _integer_id(province["province_id"])
            )

    findings: list[dict[str, Any]] = []
    for territory in sorted(territory_data, key=lambda item: _integer_id(item["territory_id"])):
        tid = _integer_id(territory["territory_id"])
        members = by_territory.get(tid) or [
            _integer_id(value) for value in territory.get("province_ids", [])
        ]
        sea_members = sorted({pid for pid in members if pid in sea_ids})
        if len(sea_members) <= 1:
            continue
        if len(sea_members) != len(set(members)) and (
            str(territory.get("territory_type", "land")).strip().lower() not in _OCEAN_TYPES
        ):
            continue
        components = _connected_components_in_set(sea_members, graph)
        if len(components) > 1:
            detached = sorted(pid for comp in components[1:] for pid in comp)
            findings.append(
                {
                    "territory_id": tid,
                    "components": components,
                    "detached_provinces": detached,
                }
            )
    return findings


def repair_fractioned_naval_regions(
    territory_data: Sequence[Mapping[str, Any]],
    province_data: Sequence[Mapping[str, Any]],
    adjacencies: set[tuple[int, int]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Repair fractioned naval strategic regions so every naval region is 4-connected.

    Detached sea province components are reassigned to the adjacent naval strategic
    region sharing the most sea borders (tie-breaking on smallest region ID), or split
    into a new naval region if isolated from all other sea regions.

    Returns:
        ``(repaired_territories, repaired_provinces, provinces_moved)``.
    """

    territories = [dict(item) for item in territory_data]
    provinces = [dict(item) for item in province_data]
    for item in provinces:
        item["province_id"] = _integer_id(item["province_id"])
        if item.get("territory_id") not in (None, ""):
            item["territory_id"] = _integer_id(item["territory_id"])
    for item in territories:
        item["territory_id"] = _integer_id(item["territory_id"])
        item["province_ids"] = [_integer_id(value) for value in item.get("province_ids", [])]

    sea_ids = {
        int(item["province_id"])
        for item in provinces
        if str(item.get("province_type", "land")).strip().lower() in _OCEAN_TYPES
    }
    if not sea_ids:
        return territories, provinces, 0

    graph = _sea_adjacency_graph(sea_ids, adjacencies)
    prov_by_id = {int(item["province_id"]): item for item in provinces}
    terr_by_id = {int(item["territory_id"]): item for item in territories}

    # Synchronise territory_id on provinces and province_ids on naval territories.
    naval_tids: set[int] = set()
    prov_to_tid: dict[int, int] = {}
    for territory in territories:
        tid = int(territory["territory_id"])
        members = [
            int(p["province_id"])
            for p in provinces
            if p.get("territory_id") not in (None, "") and int(p["territory_id"]) == tid
        ]
        if not members:
            members = list(territory["province_ids"])
        if members and all(pid in sea_ids for pid in members):
            naval_tids.add(tid)
            territory["province_ids"] = sorted(set(members))
            for pid in territory["province_ids"]:
                prov_to_tid[pid] = tid
                if pid in prov_by_id:
                    prov_by_id[pid]["territory_id"] = tid

    next_tid = max(terr_by_id, default=0) + 1
    moved = 0
    for _ in range(max(1, len(sea_ids) + 1)):
        changed = False
        for tid in sorted(naval_tids):
            territory = terr_by_id[tid]
            members = territory["province_ids"]
            if len(members) <= 1:
                continue
            components = _connected_components_in_set(members, graph)
            if len(components) <= 1:
                continue
            # Keep main component in this region; reassign every detached component.
            main_component = components[0]
            territory["province_ids"] = list(main_component)
            for detached in components[1:]:
                neighbor_scores: dict[int, int] = {}
                for pid in detached:
                    for nb in graph.get(pid, ()):
                        nb_tid = prov_to_tid.get(nb)
                        if nb_tid is not None and nb_tid != tid and nb_tid in naval_tids:
                            neighbor_scores[nb_tid] = neighbor_scores.get(nb_tid, 0) + 1
                if neighbor_scores:
                    target_tid = min(
                        neighbor_scores,
                        key=lambda cand: (-neighbor_scores[cand], cand),
                    )
                    target = terr_by_id[target_tid]
                    target["province_ids"] = sorted(set(target["province_ids"]) | set(detached))
                else:
                    target_tid = next_tid
                    next_tid += 1
                    new_territory: dict[str, Any] = {
                        "territory_id": target_tid,
                        "territory_type": territory.get("territory_type", "ocean"),
                        "province_ids": sorted(detached),
                    }
                    territories.append(new_territory)
                    terr_by_id[target_tid] = new_territory
                    naval_tids.add(target_tid)
                for pid in detached:
                    prov_to_tid[pid] = target_tid
                    if pid in prov_by_id:
                        prov_by_id[pid]["territory_id"] = target_tid
                moved += len(detached)
                changed = True
        if not changed:
            break

    return territories, provinces, moved


def _edges_from_ids(ids: np.ndarray, *, wrap_east_west: bool = True) -> set[tuple[int, int]]:
    pairs: list[tuple[np.ndarray, np.ndarray]] = [
        (ids[:, :-1], ids[:, 1:]),
        (ids[:-1, :], ids[1:, :]),
    ]
    if wrap_east_west and ids.shape[1] >= 2:
        pairs.append((ids[:, :1], ids[:, -1:]))

    max_id = int(ids.max()) if ids.size else -1
    use_packed_keys = max_id < (1 << 31)
    packed_parts: list[np.ndarray] = []
    fallback_edges: set[tuple[int, int]] = set()
    for left, right in pairs:
        mask = (left != right) & (left >= 0) & (right >= 0)
        if not bool(np.any(mask)):
            continue
        a = left[mask]
        b = right[mask]
        lo = np.minimum(a, b)
        hi = np.maximum(a, b)
        if use_packed_keys:
            packed_parts.append((lo.astype(np.int64) << 32) | hi.astype(np.int64))
        else:
            stacked = np.stack((lo, hi), axis=1)
            for first, second in np.unique(stacked, axis=0):
                fallback_edges.add((int(first), int(second)))
    if not use_packed_keys:
        return fallback_edges
    if not packed_parts:
        return set()
    unique_keys = np.unique(np.concatenate(packed_parts))
    lo_values = (unique_keys >> 32).tolist()
    hi_values = (unique_keys & 0xFFFFFFFF).tolist()
    return set(zip(lo_values, hi_values, strict=True))


def _wrap_seam_edges_from_ids(ids: np.ndarray) -> set[tuple[int, int]]:
    """Find province pairs touching across HOI4's East-West cylindrical seam."""
    if ids.shape[1] < 2:
        return set()
    left = ids[:, 0]
    right = ids[:, -1]
    mask = (left != right) & (left >= 0) & (right >= 0)
    if not bool(np.any(mask)):
        return set()
    a = left[mask]
    b = right[mask]
    lo = np.minimum(a, b)
    hi = np.maximum(a, b)
    return {
        (int(first), int(second))
        for first, second in zip(lo.tolist(), hi.tolist(), strict=True)
    }


def compute_adjacencies(
    province_data: list[dict[str, Any]],
    province_image: Image.Image,
    *,
    wrap_east_west: bool = True,
) -> set[tuple[int, int]]:
    """Find orthogonal province neighbors, including optional HOI4 east-west wrap."""
    raster = _decode_province_raster(province_data, province_image)
    return _edges_from_ids(raster.ids, wrap_east_west=wrap_east_west)


def _coastal_from_edges(
    province_data: Sequence[Mapping[str, Any]],
    edges: set[tuple[int, int]],
) -> set[int]:
    water_ids = {
        _integer_id(item["province_id"])
        for item in province_data
        if item.get("province_type") in _WATER_TYPES
    }
    ocean_ids = {
        _integer_id(item["province_id"])
        for item in province_data
        if item.get("province_type") in _OCEAN_TYPES
    }
    coastal: set[int] = set()
    for first, second in edges:
        if first in ocean_ids and second not in water_ids:
            coastal.add(second)
        elif second in ocean_ids and first not in water_ids:
            coastal.add(first)
    return coastal


def compute_coastal_provinces(
    province_data: list[dict[str, Any]],
    province_image: Image.Image,
    *,
    wrap_east_west: bool = True,
) -> set[int]:
    """Find land touching ocean orthogonally, with optional east-west wrapping."""
    raster = _decode_province_raster(province_data, province_image)
    edges = _edges_from_ids(raster.ids, wrap_east_west=wrap_east_west)
    return _coastal_from_edges(province_data, edges)


def _coords_match_provinces(
    raster: _ProvinceRaster,
    x_vals: np.ndarray,
    y_vals: np.ndarray,
    present: np.ndarray,
    *,
    hoi4_coords: bool,
) -> np.ndarray:
    cols = np.floor(x_vals).astype(np.int64)
    rows = (
        raster.height - 1 - np.floor(y_vals).astype(np.int64)
        if hoi4_coords
        else np.floor(y_vals).astype(np.int64)
    )
    in_bounds = (
        (cols >= 0) & (cols < raster.width) & (rows >= 0) & (rows < raster.height)
    )
    safe_cols = np.clip(cols, 0, raster.width - 1)
    safe_rows = np.clip(rows, 0, raster.height - 1)
    return in_bounds & (raster.dense[safe_rows, safe_cols] == present)


def _formatted_coord_in_province(
    raster: _ProvinceRaster,
    x: float,
    y: float,
    province_id: int,
    *,
    hoi4_coords: bool,
    decimals: int,
) -> bool:
    if not (math.isfinite(x) and math.isfinite(y)):
        return False
    rx = float(f"{x:.{decimals}f}")
    ry = float(f"{y:.{decimals}f}")
    col = math.floor(rx)
    row = raster.height - 1 - math.floor(ry) if hoi4_coords else math.floor(ry)
    if not (0 <= col < raster.width and 0 <= row < raster.height):
        return False
    return int(raster.ids[row, col]) == province_id


def _centroids_from_raster(
    raster: _ProvinceRaster, *, hoi4_coords: bool = True
) -> dict[int, tuple[float, float]]:
    num_provinces = len(raster.sorted_ids)
    if num_provinces == 0 or raster.height == 0 or raster.width == 0:
        return {}

    dense_flat = raster.dense.ravel()
    valid_mask = dense_flat >= 0
    if not bool(np.any(valid_mask)):
        return {}

    valid_dense = dense_flat[valid_mask]
    valid_indices = np.flatnonzero(valid_mask)
    rows = (valid_indices // raster.width).astype(np.float64)
    cols = (valid_indices % raster.width).astype(np.float64)

    counts = np.bincount(valid_dense, minlength=num_provinces)
    sum_row = np.bincount(valid_dense, weights=rows, minlength=num_provinces)
    sum_col = np.bincount(valid_dense, weights=cols, minlength=num_provinces)

    present = np.flatnonzero(counts > 0)
    mean_row = np.zeros(num_provinces, dtype=np.float64)
    mean_col = np.zeros(num_provinces, dtype=np.float64)
    mean_row[present] = sum_row[present] / counts[present]
    mean_col[present] = sum_col[present] / counts[present]

    # Pixel (row, col) spans [col, col + 1) x [row, row + 1); HOI4 measures z
    # from the southern edge so ProvinceGrid.province_at(x, z) maps back to
    # row = height - 1 - floor(z), col = floor(x). Validate raw coordinates AND
    # 3-decimal/2-decimal rounded coordinates (positions.txt / buildings.txt)
    # so rounding near a pixel edge never steps into a neighbor province or out
    # of bounds.
    cand_x = mean_col[present] + 0.5
    cand_row_center = mean_row[present] + 0.5
    cand_y = float(raster.height) - cand_row_center if hoi4_coords else cand_row_center
    inside = (
        _coords_match_provinces(raster, cand_x, cand_y, present, hoi4_coords=hoi4_coords)
        & _coords_match_provinces(
            raster, np.round(cand_x, 3), np.round(cand_y, 3), present, hoi4_coords=hoi4_coords
        )
        & _coords_match_provinces(
            raster, np.round(cand_x, 2), np.round(cand_y, 2), present, hoi4_coords=hoi4_coords
        )
    )
    # Double-check any near-boundary candidates against exact decimal formatting
    # in case binary float tie-breaking differs from np.round.
    near_edge = inside & (
        ((cand_x - np.floor(cand_x)) >= 0.99) | ((cand_y - np.floor(cand_y)) >= 0.99)
    )
    if bool(np.any(near_edge)):
        for slot in np.flatnonzero(near_edge).tolist():
            province_id = int(raster.sorted_ids[int(present[slot])])
            x_val = float(cand_x[slot])
            y_val = float(cand_y[slot])
            if not (
                _formatted_coord_in_province(
                    raster, x_val, y_val, province_id, hoi4_coords=hoi4_coords, decimals=3
                )
                and _formatted_coord_in_province(
                    raster, x_val, y_val, province_id, hoi4_coords=hoi4_coords, decimals=2
                )
            ):
                inside[slot] = False

    out_x = cand_x.copy()
    out_row_center = cand_row_center.copy()

    # Snap concave or multi-part provinces whose mean fell outside their mask
    # to the interior pixel closest to the arithmetic centroid.
    if not bool(np.all(inside)):
        outside_positions = np.flatnonzero(~inside)
        bad_dense_ids = present[outside_positions]
        bad_lookup = np.zeros(num_provinces, dtype=bool)
        bad_lookup[bad_dense_ids] = True
        bad_pixel_mask = bad_lookup[valid_dense]
        bad_pixel_dense = valid_dense[bad_pixel_mask]
        bad_pixel_rows = rows[bad_pixel_mask]
        bad_pixel_cols = cols[bad_pixel_mask]

        order = np.argsort(bad_pixel_dense, kind="mergesort")
        sorted_bad_dense = bad_pixel_dense[order]
        sorted_bad_rows = bad_pixel_rows[order]
        sorted_bad_cols = bad_pixel_cols[order]
        unique_bad, start_offsets = np.unique(sorted_bad_dense, return_index=True)
        end_offsets = np.append(start_offsets[1:], len(sorted_bad_dense))
        pos_by_dense = {int(k): int(pos) for pos, k in zip(outside_positions, bad_dense_ids, strict=True)}

        for dense_id, start, end in zip(unique_bad, start_offsets, end_offsets, strict=True):
            dense_int = int(dense_id)
            p_rows = sorted_bad_rows[start:end]
            p_cols = sorted_bad_cols[start:end]
            dist_sq = (p_cols - mean_col[dense_int]) ** 2 + (p_rows - mean_row[dense_int]) ** 2
            best = int(np.argmin(dist_sq))
            slot = pos_by_dense[dense_int]
            out_x[slot] = float(p_cols[best]) + 0.5
            out_row_center[slot] = float(p_rows[best]) + 0.5

    result: dict[int, tuple[float, float]] = {}
    for slot, dense_id in enumerate(present.tolist()):
        province_id = int(raster.sorted_ids[dense_id])
        x_val = float(out_x[slot])
        y_val = (
            float(raster.height) - float(out_row_center[slot])
            if hoi4_coords
            else float(out_row_center[slot])
        )
        result[province_id] = (x_val, y_val)
    return result


def compute_province_centroids(
    province_data: Sequence[Mapping[str, Any]],
    province_image: Image.Image,
    *,
    hoi4_coords: bool = True,
) -> dict[int, tuple[float, float]]:
    """Compute guaranteed-interior pixel centroids for every province on ``province_image``.

    When ``hoi4_coords`` is ``True`` (the default), coordinates use HOI4's
    bottom-left origin ``(x, z)`` matching :class:`hoi4.map_topology.ProvinceGrid`.
    When ``False``, coordinates use top-left image pixel centers ``(x, y)``.
    """
    raster = _decode_province_raster(province_data, province_image)
    return _centroids_from_raster(raster, hoi4_coords=hoi4_coords)


def _reconcile_rounded_positions(
    resolved: dict[int, tuple[float, float]],
    province_data: Sequence[Mapping[str, Any]],
    province_image: Image.Image,
) -> dict[int, tuple[float, float]]:
    """Snap any centroid whose 3-decimal rounded coordinates cross outside its province."""
    width, height = province_image.size
    if width <= 0 or height <= 0 or not resolved:
        return resolved

    risky: list[int] = []
    for province_id, (x, z) in resolved.items():
        if not (math.isfinite(x) and math.isfinite(z)):
            risky.append(province_id)
            continue
        rx = float(f"{x:.3f}")
        rz = float(f"{z:.3f}")
        if (
            math.floor(rx) != math.floor(x)
            or math.floor(rz) != math.floor(z)
            or rx < 0
            or rx >= width
            or rz < 0
            or rz >= height
        ):
            risky.append(province_id)
    if not risky:
        return resolved

    raster = _decode_province_raster(province_data, province_image)
    updated = dict(resolved)
    for province_id in risky:
        x, z = updated[province_id]
        if _formatted_coord_in_province(
            raster, x, z, province_id, hoi4_coords=True, decimals=3
        ):
            continue
        p_rows, p_cols = np.nonzero(raster.ids == province_id)
        if p_rows.size == 0:
            continue
        if math.isfinite(x) and math.isfinite(z):
            target_col = x - 0.5
            target_row = float(raster.height) - 0.5 - z
        else:
            target_col = float(np.mean(p_cols))
            target_row = float(np.mean(p_rows))
        dist_sq = (p_cols.astype(np.float64) - target_col) ** 2 + (
            p_rows.astype(np.float64) - target_row
        ) ** 2
        best = int(np.argmin(dist_sq))
        updated[province_id] = (
            float(p_cols[best]) + 0.5,
            float(raster.height) - (float(p_rows[best]) + 0.5),
        )
    return updated


def export_positions_txt(
    province_data: Sequence[Mapping[str, Any]],
    province_image: Image.Image,
    path: str | Path,
    *,
    centroids: Mapping[int, tuple[float, float]] | None = None,
) -> dict[int, tuple[float, float]]:
    """Write HOI4 ``map/positions.txt`` entries from valid province centroids.

    Returns the ``{province_id: (x, z)}`` centroid mapping written to ``path``.
    """
    if centroids is not None:
        resolved = _reconcile_rounded_positions(
            {int(pid): (float(xy[0]), float(xy[1])) for pid, xy in centroids.items()},
            province_data,
            province_image,
        )
    else:
        resolved = compute_province_centroids(
            province_data, province_image, hoi4_coords=True
        )
    blocks: list[str] = []
    for province_id in sorted(resolved):
        x, z = resolved[province_id]
        pair = f"{x:.3f} {z:.3f}"
        coords = " ".join(pair for _ in range(7))
        blocks.append(
            f"{province_id} = {{\n"
            "\tposition = {\n"
            f"\t\t{coords}\n"
            "\t}\n"
            "\trotation = {\n"
            "\t\t0.000 0.000 0.000 0.000 0.000 0.000 0.000\n"
            "\t}\n"
            "\theight = {\n"
            "\t\t0.000 0.000 0.000 0.000 0.000 0.000 0.000\n"
            "\t}\n"
            "}\n"
        )
    _write(path, "".join(blocks))
    return resolved


def _normalise_continents(continents: Sequence[str] | None) -> tuple[str, ...]:
    if continents is None:
        return ("continent_1",)
    names = tuple(str(name).strip() for name in continents)
    if not names:
        raise ValueError("continents must contain at least one continent name")
    seen: set[str] = set()
    for name in names:
        if not name or any(ch.isspace() or ch in '{}"=;' for ch in name):
            raise ValueError(f"Invalid HOI4 continent identifier: {name!r}")
        if name in seen:
            raise ValueError(f"Duplicate continent name: {name!r}")
        seen.add(name)
    return names


def export_continent_txt(continents: Sequence[str], path: str | Path) -> None:
    """Write ``map/continent.txt`` for the supplied ordered continent names.

    Raises:
        ValueError: If ``continents`` is empty or contains invalid/duplicate names.
    """
    names = _normalise_continents(continents)
    if len(names) == 1:
        content = f"continents = {{ {names[0]} }}\n"
    else:
        body = "".join(f"\t{name}\n" for name in names)
        content = f"continents = {{\n{body}}}\n"
    _write(path, content)


def _resolve_continent_index(
    province_id: int,
    province_type: str,
    item: Mapping[str, Any],
    continent_lookup: Mapping[str, int] | None,
    continent_count: int | None,
    province_continents: Mapping[int, int | str] | None,
) -> int:
    raw: object = None
    if province_continents is not None and province_id in province_continents:
        raw = province_continents[province_id]
    elif item.get("continent") is not None:
        raw = item["continent"]

    if raw is None:
        return 0 if province_type in _WATER_TYPES else 1
    if isinstance(raw, bool):
        raise ValueError(f"Continent for province {province_id} cannot be a boolean: {raw!r}")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError(
                f"Continent index for province {province_id} must be non-negative, got {raw}"
            )
        if continent_count is not None and raw > continent_count:
            raise ValueError(
                f"Continent index {raw} for province {province_id} exceeds "
                f"defined continent count ({continent_count})"
            )
        return raw
    if isinstance(raw, str):
        key = raw.strip()
        if continent_lookup is None or key not in continent_lookup:
            raise ValueError(
                f"Unknown continent name {raw!r} for province {province_id}"
            )
        return continent_lookup[key]
    raise ValueError(f"Unsupported continent value for province {province_id}: {raw!r}")


def export_definition_csv(
    province_data: list[dict[str, Any]],
    path: str | Path,
    coastal: set[int] | None = None,
    *,
    continents: Sequence[str] | None = None,
    province_continents: Mapping[int, int | str] | None = None,
) -> None:
    """Write ``map/definition.csv`` with optional custom continent indices.

    Raises:
        ValueError: If a province references an invalid or unknown continent.
    """
    continent_lookup: dict[str, int] | None = None
    continent_count: int | None = None
    if continents is not None:
        names = _normalise_continents(continents)
        continent_lookup = {name: index + 1 for index, name in enumerate(names)}
        continent_count = len(names)

    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    writer.writerow([0, 0, 0, 0, "land", "false", "unknown", 0])
    coastal = coastal or set()
    for item in province_data:
        province_type = str(item.get("province_type", "land"))
        hoi4_type = "sea" if province_type == "ocean" else province_type
        default_terrain = {"land": "plains", "ocean": "ocean", "sea": "ocean", "lake": "lakes"}
        terrain = item.get("province_terrain", default_terrain.get(province_type, "plains"))
        province_id = int(item["province_id"])
        continent_index = _resolve_continent_index(
            province_id,
            province_type,
            item,
            continent_lookup,
            continent_count,
            province_continents,
        )
        writer.writerow(
            [
                province_id,
                item["R"],
                item["G"],
                item["B"],
                hoi4_type,
                "true" if province_id in coastal else "false",
                terrain,
                continent_index,
            ]
        )
    _write(path, output.getvalue())


def export_adjacencies_csv(
    custom_adjacencies: Sequence[MapAdjacency],
    path: str | Path,
    *,
    include_terminator: bool | None = None,
) -> None:
    """Write ``map/adjacencies.csv`` with optional custom strait/canal/impassable rows."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    writer.writerow(
        [
            "From",
            "To",
            "Type",
            "Through",
            "start_x",
            "start_y",
            "stop_x",
            "stop_y",
            "adjacency_rule_name",
            "Comment",
        ]
    )
    for adj in custom_adjacencies:
        writer.writerow(
            [
                adj.from_province,
                adj.to_province,
                adj.kind,
                adj.through_province,
                adj.start_x,
                adj.start_y,
                adj.stop_x,
                adj.stop_y,
                adj.rule_name,
                adj.comment,
            ]
        )
    emit_terminator = bool(custom_adjacencies) if include_terminator is None else include_terminator
    if emit_terminator:
        writer.writerow([-1, -1, "", -1, -1, -1, -1, -1, -1, ""])
    _write(path, output.getvalue())


def export_provinces_bmp(province_image: Image.Image, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    province_image.convert("RGB").save(target, format="BMP")


def export_provinces_png(province_image: Image.Image, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    province_image.convert("RGB").save(target, format="PNG")


def _default_palette() -> list[int]:
    return [component for value in range(256) for component in (value, value, value)]


def _palette_from_install(hoi4_install: str | Path | None, filename: str) -> list[int]:
    if hoi4_install is None:
        return _default_palette()
    source = Path(hoi4_install) / "map" / filename
    if not source.is_file():
        return _default_palette()
    with Image.open(source) as image:
        return list(image.getpalette() or _default_palette())[:768]


def _pad_palette(palette: Sequence[int] | None, fallback: list[int]) -> list[int]:
    if not palette:
        return list(fallback[:768])
    values = list(palette[:768])
    if len(values) < 768:
        values.extend(fallback[len(values) : 768])
    return values


def _save_indexed_image_bmp(
    path: Path,
    image: Image.Image,
    fallback_palette: list[int],
    *,
    grayscale: bool = False,
) -> None:
    """Write an 8-bit indexed or grayscale BMP compliant with HOI4's loader."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if grayscale:
        if image.mode in {"I;16", "I;16L", "I;16B"}:
            arr8 = np.clip(
                np.rint(np.asarray(image, dtype=np.float32) / 256.0), 0.0, 255.0
            ).astype(np.uint8)
        elif image.mode == "F":
            arr8 = np.clip(np.rint(np.asarray(image, dtype=np.float32)), 0.0, 255.0).astype(
                np.uint8
            )
        else:
            arr8 = np.asarray(image.convert("L"), dtype=np.uint8)
        indexed = Image.fromarray(arr8, mode="P")
        indexed.putpalette(_pad_palette(fallback_palette, _default_palette()))
    elif image.mode == "P":
        indexed = image.copy()
        indexed.putpalette(_pad_palette(image.getpalette(), fallback_palette))
    elif image.mode == "L":
        indexed = Image.fromarray(np.asarray(image, dtype=np.uint8), mode="P")
        indexed.putpalette(_pad_palette(fallback_palette, _default_palette()))
    else:
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        palette = _pad_palette(fallback_palette, _default_palette())
        pal_rgb = np.asarray(palette, dtype=np.float32).reshape(256, 3)
        packed = (
            (rgb[..., 0].astype(np.uint32) << 16)
            | (rgb[..., 1].astype(np.uint32) << 8)
            | rgb[..., 2].astype(np.uint32)
        )
        unique_colors, inverse = np.unique(packed.ravel(), return_inverse=True)
        unique_rgb = np.stack(
            (
                (unique_colors >> 16) & 0xFF,
                (unique_colors >> 8) & 0xFF,
                unique_colors & 0xFF,
            ),
            axis=1,
        ).astype(np.float32)
        diffs = unique_rgb[:, None, :] - pal_rgb[None, :, :]
        nearest = np.argmin(np.sum(diffs * diffs, axis=2), axis=1).astype(np.uint8)
        indices = nearest[inverse].reshape(rgb.shape[:2])
        indexed = Image.fromarray(indices, mode="P")
        indexed.putpalette(palette)

    indexed.save(path, format="BMP")
    with path.open("r+b") as handle:
        handle.seek(46)
        handle.write(struct.pack("<I", 0))
        handle.seek(50)
        handle.write(struct.pack("<I", 0))


def _save_indexed_bmp(
    path: Path, size: tuple[int, int], fill_index: int, palette: list[int]
) -> None:
    image = Image.new("P", size, fill_index)
    image.putpalette(palette)
    _save_indexed_image_bmp(path, image, palette)


def compute_world_normal(
    heightmap_image: Image.Image,
    *,
    strength: float = 1.0,
    target_size: tuple[int, int] | None = None,
) -> Image.Image:
    """Compute a HOI4 RGB normal map from a heightmap using Sobel gradients.

    HOI4's ``world_normal.bmp`` is half the width and height of ``heightmap.bmp``
    and encodes unit surface normals ``(nx, ny, nz)`` where flat terrain is
    ``(128, 128, 255)``, east-rising terrain tilts R below 128, and south-rising
    terrain tilts G above 128.

    Raises:
        ValueError: If ``strength`` is negative or ``target_size`` is non-positive.
    """
    if strength < 0:
        raise ValueError(f"normal strength must be non-negative, got {strength}")
    if target_size is None:
        size = (max(1, heightmap_image.width // 2), max(1, heightmap_image.height // 2))
    else:
        size = (int(target_size[0]), int(target_size[1]))
        if size[0] <= 0 or size[1] <= 0:
            raise ValueError(f"target_size dimensions must be positive, got {size}")

    if heightmap_image.mode in {"I;16", "I;16L", "I;16B"}:
        height_arr = np.asarray(heightmap_image, dtype=np.float32) / 256.0
        gray = Image.fromarray(np.clip(height_arr, 0.0, 255.0), mode="F")
    elif heightmap_image.mode == "F":
        gray = heightmap_image
    else:
        gray = heightmap_image.convert("L")

    if gray.size != size:
        gray = gray.resize(size, Image.Resampling.BILINEAR)

    elevation = np.asarray(gray, dtype=np.float32)
    gx = sobel(elevation, axis=1, mode="nearest") / 8.0
    gy = sobel(elevation, axis=0, mode="nearest") / 8.0

    scale = float(_WORLD_NORMAL_SLOPE_SCALE * strength)
    dx = -gx * scale
    dy = gy * scale
    dz = np.ones_like(elevation, dtype=np.float32)
    inv_norm = 1.0 / np.sqrt(dx * dx + dy * dy + dz * dz)

    nx = dx * inv_norm
    ny = dy * inv_norm
    nz = dz * inv_norm

    red = np.clip(np.rint(128.0 + 127.0 * nx), 0.0, 255.0).astype(np.uint8)
    green = np.clip(np.rint(128.0 + 127.0 * ny), 0.0, 255.0).astype(np.uint8)
    blue = np.clip(np.rint(128.0 + 127.0 * nz), 0.0, 255.0).astype(np.uint8)
    rgb = np.stack((red, green, blue), axis=2)
    return Image.fromarray(rgb, mode="RGB")


def export_map_bitmaps(
    size: tuple[int, int],
    map_dir: str | Path,
    hoi4_install: str | Path | None = None,
    *,
    heightmap_image: Image.Image | None = None,
    rivers_image: Image.Image | None = None,
    terrain_bmp_image: Image.Image | None = None,
    cities_image: Image.Image | None = None,
    trees_image: Image.Image | None = None,
    world_normal_image: Image.Image | None = None,
    normal_strength: float = 1.0,
) -> None:
    """Export HOI4 map BMP layers, falling back to flat placeholders where omitted.

    When ``heightmap_image`` is supplied and ``world_normal_image`` is omitted,
    ``world_normal.bmp`` is automatically derived via :func:`compute_world_normal`.

    Raises:
        ValueError: If a full-resolution bitmap does not match ``size``.
    """
    for image, label in (
        (heightmap_image, "heightmap_image"),
        (rivers_image, "rivers_image"),
        (terrain_bmp_image, "terrain_bmp_image"),
        (cities_image, "cities_image"),
    ):
        if image is not None and image.size != size:
            raise ValueError(
                f"{label} dimensions {image.size} must match province map size {size}"
            )

    target = Path(map_dir)
    target.mkdir(parents=True, exist_ok=True)
    terrain_palette = _palette_from_install(hoi4_install, "terrain.bmp")
    rivers_palette = _palette_from_install(hoi4_install, "rivers.bmp")
    height_palette = _palette_from_install(hoi4_install, "heightmap.bmp")
    trees_palette = _palette_from_install(hoi4_install, "trees.bmp")
    cities_palette = (
        _palette_from_install(hoi4_install, "cities.bmp")
        if hoi4_install is not None and (Path(hoi4_install) / "map" / "cities.bmp").is_file()
        else terrain_palette
    )

    if terrain_bmp_image is not None:
        _save_indexed_image_bmp(target / "terrain.bmp", terrain_bmp_image, terrain_palette)
    else:
        _save_indexed_bmp(target / "terrain.bmp", size, 0, terrain_palette)

    if rivers_image is not None:
        _save_indexed_image_bmp(target / "rivers.bmp", rivers_image, rivers_palette)
    else:
        _save_indexed_bmp(target / "rivers.bmp", size, 255, rivers_palette)

    if heightmap_image is not None:
        _save_indexed_image_bmp(
            target / "heightmap.bmp", heightmap_image, height_palette, grayscale=True
        )
    else:
        _save_indexed_bmp(target / "heightmap.bmp", size, 128, height_palette)

    if trees_image is not None:
        _save_indexed_image_bmp(target / "trees.bmp", trees_image, trees_palette)
    else:
        tree_size = (max(1, round(size[0] * 0.3)), max(1, round(size[1] * 0.3)))
        _save_indexed_bmp(target / "trees.bmp", tree_size, 0, trees_palette)

    if cities_image is not None:
        _save_indexed_image_bmp(target / "cities.bmp", cities_image, cities_palette)
    else:
        _save_indexed_bmp(target / "cities.bmp", size, 0, cities_palette)

    normal_size = (max(1, size[0] // 2), max(1, size[1] // 2))
    if world_normal_image is not None:
        world_normal_image.convert("RGB").save(target / "world_normal.bmp", format="BMP")
    elif heightmap_image is not None:
        compute_world_normal(
            heightmap_image, strength=normal_strength, target_size=normal_size
        ).save(target / "world_normal.bmp", format="BMP")
    else:
        Image.new("RGB", normal_size, (128, 128, 255)).save(
            target / "world_normal.bmp", format="BMP"
        )


def export_flat_map_bitmaps(
    size: tuple[int, int], map_dir: str | Path, hoi4_install: str | Path | None = None
) -> None:
    """Export flat placeholder BMP layers for all HOI4 map rasters."""
    export_map_bitmaps(size, map_dir, hoi4_install)


def _dds_rgba_header(width: int, height: int) -> bytes:
    return struct.pack(
        "<4s I I I I I I I 44x I I I I I I I I I I I I I",
        b"DDS ",
        124,
        0x81007,
        height,
        width,
        width * 4,
        0,
        0,
        32,
        0x41,
        0,
        32,
        0x000000FF,
        0x0000FF00,
        0x00FF0000,
        0xFF000000,
        0x1000,
        0,
        0,
        0,
        0,
    )


def _write_flat_dds(
    path: Path,
    width: int,
    height: int,
    color: tuple[int, int, int, int],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_dds_rgba_header(width, height) + bytes(color) * width * height)


def _write_image_dds(path: Path, image: Image.Image) -> None:
    rgba = image.convert("RGBA")
    width, height = rgba.size
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_dds_rgba_header(width, height) + rgba.tobytes())


def _resolve_water_colormaps(
    colormap_water_images: WaterColormapInput | None,
) -> dict[int, Image.Image]:
    if colormap_water_images is None:
        return {}
    if isinstance(colormap_water_images, Image.Image):
        base = colormap_water_images
        return {
            0: base,
            1: base.resize(
                (max(1, base.width // 2), max(1, base.height // 2)), Image.Resampling.BILINEAR
            ),
            2: base.resize(
                (max(1, base.width // 4), max(1, base.height // 4)), Image.Resampling.BILINEAR
            ),
        }
    if isinstance(colormap_water_images, Mapping):
        invalid = [key for key in colormap_water_images if key not in {0, 1, 2}]
        if invalid:
            raise ValueError(
                f"colormap_water_images mapping keys must be in {{0, 1, 2}}, got {invalid}"
            )
        resolved = {int(key): value for key, value in colormap_water_images.items()}
        if 0 in resolved:
            base = resolved[0]
            for level, factor in ((1, 2), (2, 4)):
                if level not in resolved:
                    resolved[level] = base.resize(
                        (max(1, base.width // factor), max(1, base.height // factor)),
                        Image.Resampling.BILINEAR,
                    )
        return resolved

    items = list(colormap_water_images)
    if not items:
        return {}
    if len(items) > 3:
        raise ValueError(
            f"colormap_water_images accepts at most 3 mip levels (0, 1, 2), got {len(items)}"
        )
    resolved = dict(enumerate(items))
    if 1 not in resolved:
        base = resolved[0]
        resolved[1] = base.resize(
            (max(1, base.width // 2), max(1, base.height // 2)), Image.Resampling.BILINEAR
        )
    if 2 not in resolved:
        prev = resolved[1]
        resolved[2] = prev.resize(
            (max(1, prev.width // 2), max(1, prev.height // 2)), Image.Resampling.BILINEAR
        )
    return resolved


def _export_terrain_colormaps(
    terrain_dir: Path,
    size: tuple[int, int],
    *,
    colormap_rgb_image: Image.Image | None = None,
    colormap_water_images: WaterColormapInput | None = None,
) -> None:
    width, height = size
    rgb_target = terrain_dir / "colormap_rgb_cityemissivemask_a.dds"
    if colormap_rgb_image is not None:
        _write_image_dds(rgb_target, colormap_rgb_image)
    else:
        _write_flat_dds(rgb_target, width, height, (127, 140, 80, 255))

    water_by_level = _resolve_water_colormaps(colormap_water_images)
    for level, factor in enumerate((1, 2, 4)):
        target = terrain_dir / f"colormap_water_{level}.dds"
        if level in water_by_level:
            _write_image_dds(target, water_by_level[level])
        else:
            _write_flat_dds(
                target,
                max(1, width // factor),
                max(1, height // factor),
                (30, 50, 120, 255),
            )


def export_strategic_regions(
    territory_data: list[dict[str, Any]],
    province_data: list[dict[str, Any]],
    out_dir: str | Path,
) -> list[tuple[int, str]]:
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    by_territory: dict[int, list[int]] = {}
    for province in province_data:
        if province.get("territory_id") not in (None, ""):
            by_territory.setdefault(int(province["territory_id"]), []).append(
                int(province["province_id"])
            )
    periods = "\n".join(
        "\t\tperiod={\n"
        f"\t\t\tbetween={{ {start} {end} }}\n"
        f"\t\t\ttemperature={{ {low}.0 {high}.0 }}\n"
        "\t\t\tno_phenomenon=0.500\n"
        "\t\t\train_light=0.300\n"
        "\t\t\train_heavy=0.100\n"
        "\t\t}\n"
        for start, end, low, high in _WEATHER_PERIODS
    )
    result: list[tuple[int, str]] = []
    for territory in territory_data:
        territory_id = int(territory["territory_id"])
        provinces = by_territory.get(territory_id) or [
            int(value) for value in territory.get("province_ids", [])
        ]
        if not provinces:
            continue
        province_list = " ".join(str(value) for value in sorted(provinces))
        content = (
            "strategic_region={\n"
            f"\tid={territory_id}\n"
            f'\tname="STRATEGICREGION_{territory_id}"\n'
            f"\tprovinces={{ {province_list} }}\n"
            "\tweather={\n"
            f"{periods}"
            "\t}\n"
            "}\n"
        )
        _write(target / f"{territory_id}-Territory_{territory_id}.txt", content)
        result.append((territory_id, f"STRATEGICREGION_{territory_id}"))
    return result


def _water_province_ids(province_data: list[dict[str, Any]] | None) -> set[int]:
    if not province_data:
        return set()
    return {
        _integer_id(item["province_id"])
        for item in province_data
        if item.get("province_type") in {"ocean", "sea", "lake"}
    }


def _territory_center_province(
    territory: dict[str, Any], water_ids: set[int]
) -> int | None:
    for value in territory.get("province_ids", []):
        province_id = _integer_id(value)
        if province_id not in water_ids:
            return province_id
    return None


def _coastal_sea_neighbors(
    province_data: list[dict[str, Any]],
    adjacencies: set[tuple[int, int]],
) -> dict[int, int]:
    sea_ids = {
        _integer_id(item["province_id"])
        for item in province_data
        if item.get("province_type") in {"ocean", "sea"}
    }
    land_ids = {
        _integer_id(item["province_id"])
        for item in province_data
        if item.get("province_type", "land") == "land"
    }
    neighbors: dict[int, int] = {}
    for first, second in sorted(adjacencies):
        if first in land_ids and second in sea_ids:
            neighbors.setdefault(first, second)
        elif second in land_ids and first in sea_ids:
            neighbors.setdefault(second, first)
    return neighbors


def export_states(
    territory_data: list[dict[str, Any]],
    mod_root: str | Path,
    coastal: set[int] | None = None,
    province_data: list[dict[str, Any]] | None = None,
) -> list[Path]:
    """Write a valid state for every generated land territory."""
    state_dir = Path(mod_root) / "history" / "states"
    state_dir.mkdir(parents=True, exist_ok=True)
    coastal = coastal or set()
    water_ids = _water_province_ids(province_data)
    written: list[Path] = []
    categories = (
        (300, "megalopolis"),
        (150, "metropolis"),
        (80, "large_city"),
        (40, "city"),
        (20, "large_town"),
        (10, "town"),
        (5, "rural"),
        (3, "pastoral"),
        (2, "small_island"),
        (0, "wasteland"),
    )
    for territory in territory_data:
        if territory.get("territory_type", "land") in _WATER_TYPES:
            continue
        territory_id = int(territory["territory_id"])
        provinces = [int(value) for value in territory.get("province_ids", [])]
        raw_category = territory.get("state_category") or territory.get("category")
        category = (
            str(raw_category)
            if raw_category
            else next(name for threshold, name in categories if len(provinces) >= threshold)
        )
        raw_manpower = territory.get("manpower")
        manpower = int(raw_manpower) if raw_manpower is not None else len(provinces) * 25000
        province_list = " ".join(str(value) for value in sorted(provinces))
        history: list[str] = []
        owner = territory.get("owner")
        if owner:
            history.append(f"\t\towner = {owner}")
        raw_cores = territory.get("cores", territory.get("add_core_of"))
        if raw_cores:
            for core_tag in raw_cores:
                history.append(f"\t\tadd_core_of = {core_tag}")
        raw_vps = territory.get("victory_points")
        if raw_vps is not None:
            vp_pairs = (
                raw_vps.items() if isinstance(raw_vps, Mapping) else raw_vps
            )
            for vp_province, vp_value in vp_pairs:
                history.append(
                    f"\t\tvictory_points = {{ {_integer_id(vp_province)} {int(vp_value)} }}"
                )
        else:
            center = _territory_center_province(territory, water_ids)
            if center is not None:
                history.append(f"\t\tvictory_points = {{ {center} 1 }}")
        raw_infra = territory.get("infrastructure")
        infra = int(raw_infra) if raw_infra is not None else min(5, len(provinces) // 8)
        history.append("\t\tbuildings = {")
        history.append(f"\t\t\tinfrastructure = {infra}")
        for province_id in provinces:
            if province_id in coastal:
                history.extend(
                    (
                        f"\t\t\t{province_id} = {{",
                        "\t\t\t\tnaval_base = 1",
                        "\t\t\t}",
                    )
                )
        history.append("\t\t}")

        raw_resources = territory.get("resources")
        if isinstance(raw_resources, Mapping):
            res_map: dict[str, int | float] = dict.fromkeys(_DEFAULT_RESOURCES, 0)
            for key, value in raw_resources.items():
                res_map[str(key)] = value
            resources_body = " ".join(f"{key}={value}" for key, value in res_map.items())
        else:
            resources_body = " ".join(f"{key}=0" for key in _DEFAULT_RESOURCES)

        impassable_line = "\timpassable = yes\n" if territory.get("impassable") else ""
        content = (
            "state={\n"
            f"\tid={territory_id}\n"
            f'\tname="STATE_{territory_id}"\n'
            f"\tmanpower = {manpower}\n"
            f"\tstate_category = {category}\n"
            f"{impassable_line}"
            f"\tresources={{ {resources_body} }}\n"
            "\thistory={\n" + "\n".join(history) + "\n\t}\n"
            f"\tprovinces={{ {province_list} }}\n"
            "\tlocal_supplies=0.0\n"
            "}\n"
        )
        path = state_dir / f"{territory_id}.txt"
        _write(path, content)
        written.append(path)
    return written


def export_buildings_txt(
    province_data: list[dict[str, Any]],
    territory_data: list[dict[str, Any]],
    path: str | Path,
    coastal: set[int] | None = None,
    adjacent_sea: dict[int, int] | None = None,
) -> None:
    coastal = coastal or set()
    adjacent_sea = adjacent_sea or {}
    water_ids = _water_province_ids(province_data)
    province_to_state: dict[int, int] = {}
    capitals: set[int] = set()
    for territory in territory_data:
        if territory.get("territory_type", "land") in {"ocean", "sea", "lake"}:
            continue
        province_ids = [int(value) for value in territory.get("province_ids", [])]
        center = _territory_center_province(territory, water_ids)
        if center is not None:
            capitals.add(center)
        for province_id in province_ids:
            province_to_state[province_id] = int(territory["territory_id"])
    lines: list[str] = []
    for province in province_data:
        if province.get("province_type") in {"ocean", "sea", "lake"}:
            continue
        province_id = int(province["province_id"])
        state_id = province_to_state.get(province_id, 0)
        if state_id <= 0:
            continue
        x, y = float(province.get("x", 0)), float(province.get("y", 0))
        if province_id in capitals:
            lines.append(f"{state_id};arms_factory;{x:.2f};10.00;{y:.2f};0.00;0")
            lines.append(f"{state_id};industrial_complex;{x:.2f};10.00;{y:.2f};0.00;0")
            lines.append(f"{state_id};air_base;{x:.2f};10.00;{y:.2f};0.00;0")
            lines.append(f"{state_id};rocket_site_spawn;{x:.2f};10.00;{y:.2f};0.00;0")
        if province_id in coastal:
            sea_province = adjacent_sea.get(province_id, 0)
            lines.append(f"{state_id};naval_base_spawn;{x:.2f};10.00;{y:.2f};0.00;{sea_province}")
            lines.append(f"{state_id};coastal_bunker;{x:.2f};10.00;{y:.2f};0.00;0")
    # HOI4 treats a trailing newline in map/buildings.txt as an empty final row
    # ("invalid arguments count"); match vanilla map/buildings.txt with no EOF newline.
    _write(path, "\n".join(lines))


def _normalise_supply_nodes(
    custom_supply_nodes: Sequence[int | tuple[int, int]],
) -> list[tuple[int, int]]:
    rows: list[tuple[int, int]] = []
    seen: set[int] = set()
    for entry in custom_supply_nodes:
        if isinstance(entry, tuple):
            if len(entry) != 2:
                raise ValueError(
                    f"Supply node tuple must be (level, province_id), got {entry!r}"
                )
            level, province_id = int(entry[0]), int(entry[1])
        else:
            level, province_id = 1, int(entry)
        if level < 1:
            raise ValueError(f"Supply node level must be >= 1, got {level}")
        if province_id <= 0:
            raise ValueError(f"Supply node province ID must be positive, got {province_id}")
        if province_id in seen:
            continue
        seen.add(province_id)
        rows.append((level, province_id))
    return rows


def export_supply_nodes(
    province_data: list[dict[str, Any]],
    territory_data: list[dict[str, Any]],
    path: str | Path,
    *,
    custom_supply_nodes: Sequence[int | tuple[int, int]] | None = None,
) -> None:
    """Write ``map/supply_nodes.txt``, using ``custom_supply_nodes`` when provided.

    Raises:
        ValueError: If ``custom_supply_nodes`` contains invalid levels or province IDs.
    """
    if custom_supply_nodes is not None:
        rows = _normalise_supply_nodes(custom_supply_nodes)
        _write(path, "".join(f"{level} {province_id}\n" for level, province_id in rows))
        return
    water_ids = _water_province_ids(province_data)
    centers = sorted(
        center
        for territory in territory_data
        if territory.get("territory_type", "land") not in _WATER_TYPES
        and (center := _territory_center_province(territory, water_ids)) is not None
    )
    _write(path, "".join(f"1 {province_id}\n" for province_id in centers))


def _normalise_railway(spec: RailwaySpec) -> MapRailway:
    if isinstance(spec, MapRailway):
        return spec
    if isinstance(spec, _RailwayLike):
        return MapRailway(
            level=int(spec.level),
            provinces=tuple(int(value) for value in spec.provinces),
        )
    if isinstance(spec, Mapping):
        if "provinces" not in spec:
            raise ValueError(f"Railway mapping must include 'provinces': {spec!r}")
        return MapRailway(
            level=int(spec.get("level", 1)),
            provinces=tuple(int(value) for value in spec["provinces"]),
        )
    if isinstance(spec, tuple) and len(spec) == 2:
        first, second = spec
        if (
            isinstance(first, int)
            and not isinstance(first, bool)
            and isinstance(second, Sequence)
            and not isinstance(second, (str, bytes))
        ):
            return MapRailway(
                level=int(first),
                provinces=tuple(int(value) for value in second),
            )
    if isinstance(spec, Sequence) and not isinstance(spec, (str, bytes)):
        provinces: list[int] = []
        for value in spec:
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"Unsupported railway specification: {spec!r}")
            provinces.append(int(value))
        return MapRailway(level=1, provinces=tuple(provinces))
    raise ValueError(f"Unsupported railway specification: {spec!r}")


def _shortest_path(
    graph: dict[int, set[int]], start: int, end: int, max_depth: int = 50
) -> list[int] | None:
    queue = deque([(start, 0)])
    parent = {start: start}
    while queue:
        current, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for neighbour in graph.get(current, set()):
            if neighbour in parent:
                continue
            parent[neighbour] = current
            if neighbour == end:
                path = [end]
                while path[-1] != start:
                    path.append(parent[path[-1]])
                return list(reversed(path))
            queue.append((neighbour, depth + 1))
    return None


def export_railways_txt(
    path: str | Path,
    province_data: list[dict[str, Any]] | None = None,
    territory_data: list[dict[str, Any]] | None = None,
    adjacencies: set[tuple[int, int]] | None = None,
    *,
    custom_railways: Sequence[RailwaySpec] | None = None,
) -> None:
    """Write ``map/railways.txt``, using ``custom_railways`` when provided.

    Raises:
        ValueError: If a custom railway entry has an invalid level or province list.
    """
    if custom_railways is not None:
        custom_lines: list[str] = []
        for spec in custom_railways:
            railway = _normalise_railway(spec)
            custom_lines.append(
                f"{railway.level} {len(railway.provinces)} "
                + " ".join(str(value) for value in railway.provinces)
            )
        _write(path, "\n".join(custom_lines) + ("\n" if custom_lines else ""))
        return
    if not province_data or not territory_data or not adjacencies:
        _write(path, "")
        return
    water = {
        int(item["province_id"])
        for item in province_data
        if item.get("province_type") in _WATER_TYPES
    }
    graph: dict[int, set[int]] = {}
    for a, b in adjacencies:
        if a in water or b in water:
            continue
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
    province_to_territory: dict[int, int] = {}
    centers: dict[int, int] = {}
    for territory in territory_data:
        if territory.get("territory_type") in _WATER_TYPES:
            continue
        territory_id = int(territory["territory_id"])
        province_ids = [int(value) for value in territory.get("province_ids", [])]
        center = _territory_center_province(territory, water)
        if center is not None:
            centers[territory_id] = center
        for province_id in province_ids:
            if province_id not in water:
                province_to_territory[province_id] = territory_id
    territory_pairs = {
        tuple(sorted((province_to_territory[a], province_to_territory[b])))
        for a, b in adjacencies
        if a in province_to_territory
        and b in province_to_territory
        and province_to_territory[a] != province_to_territory[b]
    }
    lines: list[str] = []
    for territory_a, territory_b in sorted(territory_pairs):
        start, end = centers.get(territory_a), centers.get(territory_b)
        if start is None or end is None:
            continue
        province_path = _shortest_path(graph, start, end)
        if province_path and len(province_path) >= 2:
            lines.append(
                f"1 {len(province_path)} " + " ".join(str(value) for value in province_path)
            )
    _write(path, "\n".join(lines) + ("\n" if lines else ""))


def export_territory_definitions(
    metadata: list[dict[str, Any]], path: str | Path, fmt: str = "json"
) -> None:
    rows = {
        str(item["territory_id"]): {
            key: item[key] for key in ("territory_type", "R", "G", "B", "x", "y")
        }
        for item in metadata
    }
    _export_records(rows, path, fmt, "id")


def export_province_definitions(
    metadata: list[dict[str, Any]], path: str | Path, fmt: str = "json"
) -> None:
    fields = ["province_type", "R", "G", "B", "x", "y"]
    if any("province_terrain" in item for item in metadata):
        fields.append("province_terrain")
    rows = {
        str(item["province_id"]): {field: item.get(field, "unknown") for field in fields}
        for item in metadata
    }
    _export_records(rows, path, fmt, "id")


def _export_records(
    records: dict[str, dict[str, Any]], path: str | Path, fmt: str, id_label: str
) -> None:
    if fmt == "json":
        _write(path, json.dumps(records, indent=2) + "\n")
        return
    if fmt != "csv":
        raise ValueError("format must be 'json' or 'csv'")
    fields = list(next(iter(records.values()), {}).keys())
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    writer.writerow([id_label, *fields])
    for record_id, record in records.items():
        writer.writerow([record_id, *(record[field] for field in fields)])
    _write(path, output.getvalue())


def export_territory_history(
    metadata: list[dict[str, Any]], path: str | Path, fmt: str = "json"
) -> None:
    if fmt == "json":
        data = {
            str(item["territory_id"]): {"provinces": item.get("province_ids", [])}
            for item in metadata
        }
        _write(path, json.dumps(data, indent=2) + "\n")
        return
    if fmt != "csv":
        raise ValueError("format must be 'json' or 'csv'")
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    writer.writerow(["id", "provinces"])
    for item in metadata:
        writer.writerow(
            [item["territory_id"], ",".join(str(value) for value in item.get("province_ids", []))]
        )
    _write(path, output.getvalue())


def _loc_label(item: Mapping[str, Any], id_key: str, default_prefix: str) -> str:
    raw = item.get("name")
    text = str(raw) if raw else f"{default_prefix} {item[id_key]}"
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _export_localisation(
    province_data: list[dict[str, Any]],
    territory_data: list[dict[str, Any]],
    localisation_dir: Path,
) -> None:
    province_lines = ["l_english:"] + [
        f' PROV{item["province_id"]}:0 "{_loc_label(item, "province_id", "Province")}"'
        for item in province_data
    ]
    region_lines = ["l_english:"] + [
        f' STRATEGICREGION_{item["territory_id"]}:0 "{_loc_label(item, "territory_id", "Region")}"'
        for item in territory_data
    ]
    land_territories = [
        item
        for item in territory_data
        if item.get("territory_type", "land") not in _WATER_TYPES
    ]
    _write(
        localisation_dir / "generated_provinces_l_english.yml",
        "\n".join(province_lines) + "\n",
        bom=True,
    )
    _write(
        localisation_dir / "generated_strategic_regions_l_english.yml",
        "\n".join(region_lines) + "\n",
        bom=True,
    )
    if land_territories:
        state_lines = ["l_english:"] + [
            f' STATE_{item["territory_id"]}:0 "{_loc_label(item, "territory_id", "State")}"'
            for item in land_territories
        ]
        _write(
            localisation_dir / "generated_states_l_english.yml",
            "\n".join(state_lines) + "\n",
            bom=True,
        )
        _write(
            localisation_dir / "generated_supply_areas_l_english.yml",
            'l_english:\n SUPPLYAREA_1:0 "Supply Area 1"\n',
            bom=True,
        )


def _write_map_text_files(
    map_dir: Path,
    province_data: list[dict[str, Any]],
    territory_data: list[dict[str, Any]],
    adjacencies: set[tuple[int, int]],
    coastal: set[int],
    *,
    coastal_adjacencies: set[tuple[int, int]] | None = None,
    province_image: Image.Image | None = None,
    continents: Sequence[str] | None = None,
    custom_adjacencies: Sequence[MapAdjacency] | None = None,
    adjacency_rules_text: str | None = None,
    generate_positions: bool = False,
    centroids: Mapping[int, tuple[float, float]] | None = None,
    custom_railways: Sequence[RailwaySpec] | None = None,
    custom_supply_nodes: Sequence[int | tuple[int, int]] | None = None,
) -> int:
    _write(map_dir / "default.map", DEFAULT_MAP)
    export_continent_txt(_normalise_continents(continents), map_dir / "continent.txt")
    positions_count = 0
    if generate_positions:
        if province_image is None and centroids is None:
            raise ValueError("province_image or centroids is required when generate_positions=True")
        assert province_image is not None or centroids is not None
        exported_positions = export_positions_txt(
            province_data,
            province_image if province_image is not None else Image.new("RGB", (1, 1)),
            map_dir / "positions.txt",
            centroids=centroids,
        )
        positions_count = len(exported_positions)
    else:
        _write(map_dir / "positions.txt", "")
    _write(
        map_dir / "adjacency_rules.txt",
        adjacency_rules_text
        if adjacency_rules_text is not None
        else "# No custom adjacency rules.\n",
    )
    export_adjacencies_csv(custom_adjacencies or (), map_dir / "adjacencies.csv")
    _write(map_dir / "seasons.txt", SEASONS)
    _write(map_dir / "ambient_object.txt", "# Generated map: no ambient objects.\n")
    weather = "".join(
        f"{item['territory_id']};{float(item.get('x', 0)):.2f};9.90;"
        f"{float(item.get('y', 0)):.2f};small\n"
        for item in territory_data
    )
    _write(map_dir / "weatherpositions.txt", weather)

    railway_adjacencies = adjacencies
    if custom_adjacencies and custom_railways is None:
        blocked = {
            (min(adj.from_province, adj.to_province), max(adj.from_province, adj.to_province))
            for adj in custom_adjacencies
            if adj.kind == "impassable"
        }
        if blocked:
            railway_adjacencies = adjacencies - blocked

    export_railways_txt(
        map_dir / "railways.txt",
        province_data,
        territory_data,
        railway_adjacencies,
        custom_railways=custom_railways,
    )
    export_supply_nodes(
        province_data,
        territory_data,
        map_dir / "supply_nodes.txt",
        custom_supply_nodes=custom_supply_nodes,
    )
    adjacent_sea = _coastal_sea_neighbors(
        province_data,
        coastal_adjacencies if coastal_adjacencies is not None else adjacencies,
    )
    export_buildings_txt(
        province_data, territory_data, map_dir / "buildings.txt", coastal, adjacent_sea
    )
    _write(map_dir / "unitstacks.txt", "")
    _write(map_dir / "colors.txt", "color = { 86 124 27 }\n")
    _write(map_dir / "cities.txt", 'types_source = "map/cities.bmp"\n')
    return positions_count


def _write_supply_area(territory_data: list[dict[str, Any]], directory: Path) -> None:
    land_ids = sorted(
        int(item["territory_id"])
        for item in territory_data
        if item.get("territory_type", "land") not in {"ocean", "sea", "lake"}
    )
    if land_ids:
        ids = " ".join(str(value) for value in land_ids)
        _write(
            directory / "1-SupplyArea.txt",
            f'supply_area={{ id=1 name="SUPPLYAREA_1" value=12 states={{ {ids} }} }}\n',
        )


def _commit_staged_tree(staged_root: Path, destination: Path) -> None:
    """Replace staged files as one rollback-capable filesystem transaction."""

    destination_resolved = destination.resolve(strict=False)
    staged_files = sorted(path for path in staged_root.rglob("*") if path.is_file())
    targets: list[tuple[Path, Path]] = []
    for staged in staged_files:
        target = destination / staged.relative_to(staged_root)
        resolved = target.resolve(strict=False)
        if not resolved.is_relative_to(destination_resolved):
            raise ValueError(f"Generated map target escapes mod root: {target}")
        targets.append((staged, target))

    stale_targets: list[Path] = []
    old_manifest = destination / _GENERATED_MANIFEST
    new_manifest = staged_root / _GENERATED_MANIFEST
    if old_manifest.is_file() and new_manifest.is_file():
        try:
            old_files = set(json.loads(old_manifest.read_text(encoding="utf-8"))["files"])
            new_files = set(json.loads(new_manifest.read_text(encoding="utf-8"))["files"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError(f"Invalid generated-map manifest: {old_manifest}") from error
        for relative_text in sorted(old_files - new_files):
            relative = Path(relative_text)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Unsafe generated-map manifest path: {relative_text}")
            target = destination / relative
            resolved = target.resolve(strict=False)
            if not resolved.is_relative_to(destination_resolved):
                raise ValueError(f"Generated map target escapes mod root: {target}")
            if target.exists() or target.is_symlink():
                stale_targets.append(target)

    with tempfile.TemporaryDirectory(prefix=".hoi4-map-backup-", dir=destination.parent) as temp:
        backup_root = Path(temp)
        backups: list[tuple[Path, Path]] = []
        committed: list[Path] = []
        try:
            for target in [target for _, target in targets] + stale_targets:
                if not target.exists() and not target.is_symlink():
                    continue
                backup = backup_root / target.relative_to(destination)
                backup.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, backup)
                backups.append((backup, target))
            for staged, target in targets:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged, target)
                committed.append(target)
        except Exception:
            for target in reversed(committed):
                target.unlink(missing_ok=True)
            for backup, target in reversed(backups):
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(backup, target)
            raise


def _export_all_map_files_impl(
    provinces: list[dict[str, Any]],
    province_image: Image.Image,
    territories: list[dict[str, Any]],
    mod_root: str | Path,
    *,
    coastal: set[int] | None = None,
    adjacencies: set[tuple[int, int]] | None = None,
    hoi4_install: str | Path | None = None,
    total_conversion: TotalConversionProfile | None = None,
    progress_fn: ProgressCallback | None = None,
    cancel_fn: CancelCallback | None = None,
    heightmap_image: Image.Image | None = None,
    rivers_image: Image.Image | None = None,
    terrain_bmp_image: Image.Image | None = None,
    cities_image: Image.Image | None = None,
    trees_image: Image.Image | None = None,
    world_normal_image: Image.Image | None = None,
    normal_strength: float = 1.0,
    colormap_rgb_image: Image.Image | None = None,
    colormap_water_images: WaterColormapInput | None = None,
    custom_adjacencies: Sequence[MapAdjacency] | None = None,
    adjacency_rules_text: str | None = None,
    continents: Sequence[str] | None = None,
    province_continents: Mapping[int, int | str] | None = None,
    generate_positions: bool = False,
    custom_railways: Sequence[RailwaySpec] | None = None,
    custom_supply_nodes: Sequence[int | tuple[int, int]] | None = None,
    wrap_east_west: bool = True,
    repair_crossings: bool = False,
    repair_naval_regions: bool = True,
    validate_province_boxes: bool = False,
    precomputed_raster: _ProvinceRaster | None = None,
    precomputed_centroids: Mapping[int, tuple[float, float]] | None = None,
) -> dict[str, str]:
    destination = Path(mod_root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    resolved_continents = _normalise_continents(continents)
    progress = Progress(10, progress_fn)
    progress.report(0)
    check_cancelled(cancel_fn)
    with tempfile.TemporaryDirectory(prefix=".hoi4-map-", dir=destination.parent) as temp:
        root = Path(temp)
        map_dir = root / "map"
        localisation_dir = root / "localisation" / "english"
        map_dir.mkdir(parents=True, exist_ok=True)
        localisation_dir.mkdir(parents=True, exist_ok=True)

        scaffold_files = 0
        if total_conversion is not None:
            scaffold_files = _stage_total_conversion_profile(
                root, total_conversion, hoi4_install
            )

        repaired_crossings_count = 0
        if repair_crossings:
            province_image, repaired_crossings_count = repair_x_crossings(
                province_image,
                province_data=provinces,
                wrap_east_west=wrap_east_west,
            )
            if repaired_crossings_count > 0:
                precomputed_raster = None
                precomputed_centroids = None

        need_raster = (
            adjacencies is None
            or coastal is None
            or (not wrap_east_west and bool(coastal))
            or validate_province_boxes
            or (generate_positions and precomputed_centroids is None)
        )
        raster = (
            precomputed_raster
            if precomputed_raster is not None
            else (_decode_province_raster(provinces, province_image) if need_raster else None)
        )
        if validate_province_boxes:
            assert raster is not None
            oversized = _oversized_boxes_from_raster(raster)
            if oversized:
                summary = ", ".join(
                    f"province {item['province_id']} ({item['width']}x{item['height']} "
                    f"> {item['max_width']}x{item['max_height']})"
                    for item in oversized[:10]
                )
                extra = f" (+{len(oversized) - 10} more)" if len(oversized) > 10 else ""
                raise ValueError(
                    f"Province bounding box exceeds HOI4 engine limits: {summary}{extra}"
                )
        # HOI4 always wraps provinces.bmp cylindrically East-West (x=W-1 <-> x=0)
        # when checking coastal flags and port spawns, even on regional maps
        # where land railways/topology use wrap_east_west=False.
        if adjacencies is None:
            assert raster is not None
            adjacencies = _edges_from_ids(raster.ids, wrap_east_west=wrap_east_west)
            coastal_adjacencies = (
                adjacencies
                if wrap_east_west
                else adjacencies | _wrap_seam_edges_from_ids(raster.ids)
            )
        elif coastal is None:
            assert raster is not None
            coastal_adjacencies = adjacencies | _edges_from_ids(
                raster.ids, wrap_east_west=True
            )
        elif not wrap_east_west and raster is not None:
            coastal_adjacencies = adjacencies | _wrap_seam_edges_from_ids(raster.ids)
        else:
            coastal_adjacencies = adjacencies
        if coastal is None:
            coastal = _coastal_from_edges(provinces, coastal_adjacencies)
        repaired_naval_count = 0
        if repair_naval_regions:
            territories, provinces, repaired_naval_count = repair_fractioned_naval_regions(
                territories, provinces, adjacencies
            )
        centroids = precomputed_centroids
        if generate_positions and centroids is None:
            assert raster is not None
            centroids = _centroids_from_raster(raster, hoi4_coords=True)
        progress.advance()
        check_cancelled(cancel_fn)

        export_definition_csv(
            provinces,
            map_dir / "definition.csv",
            coastal,
            continents=resolved_continents,
            province_continents=province_continents,
        )
        export_provinces_bmp(province_image, map_dir / "provinces.bmp")
        progress.advance()
        check_cancelled(cancel_fn)

        export_map_bitmaps(
            province_image.size,
            map_dir,
            hoi4_install,
            heightmap_image=heightmap_image,
            rivers_image=rivers_image,
            terrain_bmp_image=terrain_bmp_image,
            cities_image=cities_image,
            trees_image=trees_image,
            world_normal_image=world_normal_image,
            normal_strength=normal_strength,
        )
        progress.advance()
        check_cancelled(cancel_fn)

        _export_terrain_colormaps(
            map_dir / "terrain",
            province_image.size,
            colormap_rgb_image=colormap_rgb_image,
            colormap_water_images=colormap_water_images,
        )
        progress.advance()
        check_cancelled(cancel_fn)

        positions_count = _write_map_text_files(
            map_dir,
            provinces,
            territories,
            adjacencies,
            coastal,
            coastal_adjacencies=coastal_adjacencies,
            province_image=province_image,
            continents=resolved_continents,
            custom_adjacencies=custom_adjacencies,
            adjacency_rules_text=adjacency_rules_text,
            generate_positions=generate_positions,
            centroids=centroids,
            custom_railways=custom_railways,
            custom_supply_nodes=custom_supply_nodes,
        )
        progress.advance()
        check_cancelled(cancel_fn)

        regions = export_strategic_regions(territories, provinces, map_dir / "strategicregions")
        _write_supply_area(territories, map_dir / "supplyareas")
        progress.advance()
        check_cancelled(cancel_fn)

        states = export_states(territories, root, coastal, provinces)
        progress.advance()
        check_cancelled(cancel_fn)

        _export_localisation(provinces, territories, localisation_dir)
        progress.advance()
        check_cancelled(cancel_fn)

        _write(root / "tutorial" / "tutorial.txt", "tutorial = { }\n")
        progress.advance()
        check_cancelled(cancel_fn)

        generated_files = sorted(
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file() and path.relative_to(root) != _GENERATED_MANIFEST
        )
        _write(
            root / _GENERATED_MANIFEST,
            json.dumps({"version": 1, "files": generated_files}, indent=2) + "\n",
        )

        _commit_staged_tree(root, destination)
        progress.advance()
    progress.finish()
    return {
        "definition.csv": "ok",
        "provinces.bmp": "ok",
        "map_bitmaps": "ok",
        "strategicregions": f"{len(regions)} files",
        "states": f"{len(states)} files",
        "localisation": "ok",
        **(
            {"positions.txt": f"{positions_count} entries"}
            if generate_positions
            else {}
        ),
        **(
            {"adjacencies.csv": f"{len(custom_adjacencies)} custom"}
            if custom_adjacencies
            else {}
        ),
        **(
            {"repaired_x_crossings": str(repaired_crossings_count)}
            if repair_crossings
            else {}
        ),
        **(
            {"repaired_naval_provinces": str(repaired_naval_count)}
            if repaired_naval_count > 0
            else {}
        ),
        **(
            {"total_conversion": f"enabled ({scaffold_files} scaffold files)"}
            if total_conversion is not None
            else {}
        ),
    }


def export_all_map_files(
    province_data: list[dict[str, Any]],
    province_image: Image.Image,
    territory_data: list[dict[str, Any]],
    mod_root: str | Path,
    *,
    coastal: set[int] | None = None,
    adjacencies: set[tuple[int, int]] | None = None,
    hoi4_install: str | Path | None = None,
    total_conversion: TotalConversionProfile | None = None,
    progress_fn: ProgressCallback | None = None,
    cancel_fn: CancelCallback | None = None,
    heightmap_image: Image.Image | None = None,
    rivers_image: Image.Image | None = None,
    terrain_bmp_image: Image.Image | None = None,
    cities_image: Image.Image | None = None,
    trees_image: Image.Image | None = None,
    world_normal_image: Image.Image | None = None,
    normal_strength: float = 1.0,
    colormap_rgb_image: Image.Image | None = None,
    colormap_water_images: WaterColormapInput | None = None,
    custom_adjacencies: Sequence[MapAdjacency] | None = None,
    adjacency_rules_text: str | None = None,
    continents: Sequence[str] | None = None,
    province_continents: Mapping[int, int | str] | None = None,
    generate_positions: bool = False,
    custom_railways: Sequence[RailwaySpec] | None = None,
    custom_supply_nodes: Sequence[int | tuple[int, int]] | None = None,
    wrap_east_west: bool = True,
    repair_crossings: bool = False,
    repair_naval_regions: bool = True,
    validate_province_boxes: bool = False,
) -> dict[str, str]:
    """Export a generated or authored map, checking cancellation between phases.

    Files are built in a sibling staging directory. Cancellation or a failed
    generation phase therefore leaves an existing mod untouched; completed
    files are moved into place only after every phase succeeds.

    Raises:
        ValueError: If supplied bitmaps, continents, railways, or supply nodes
            are invalid.
        GenerationCancelled: If ``cancel_fn`` signals cancellation.
    """
    provinces, territories = _normalise_records(province_data, territory_data)
    return _export_all_map_files_impl(
        provinces,
        province_image,
        territories,
        mod_root,
        coastal=coastal,
        adjacencies=adjacencies,
        hoi4_install=hoi4_install,
        total_conversion=total_conversion,
        progress_fn=progress_fn,
        cancel_fn=cancel_fn,
        heightmap_image=heightmap_image,
        rivers_image=rivers_image,
        terrain_bmp_image=terrain_bmp_image,
        cities_image=cities_image,
        trees_image=trees_image,
        world_normal_image=world_normal_image,
        normal_strength=normal_strength,
        colormap_rgb_image=colormap_rgb_image,
        colormap_water_images=colormap_water_images,
        custom_adjacencies=custom_adjacencies,
        adjacency_rules_text=adjacency_rules_text,
        continents=continents,
        province_continents=province_continents,
        generate_positions=generate_positions,
        custom_railways=custom_railways,
        custom_supply_nodes=custom_supply_nodes,
        wrap_east_west=wrap_east_west,
        repair_crossings=repair_crossings,
        repair_naval_regions=repair_naval_regions,
        validate_province_boxes=validate_province_boxes,
    )


def _extract_rgb(record: Mapping[str, Any], province_id: int) -> tuple[int, int, int]:
    if all(channel in record for channel in ("R", "G", "B")):
        rgb = (int(record["R"]), int(record["G"]), int(record["B"]))
    elif "rgb" in record:
        raw = record["rgb"]
        if len(raw) != 3:
            raise ValueError(f"Province {province_id} rgb must have 3 channels, got {raw!r}")
        rgb = (int(raw[0]), int(raw[1]), int(raw[2]))
    elif "color" in record:
        raw = record["color"]
        if len(raw) != 3:
            raise ValueError(f"Province {province_id} color must have 3 channels, got {raw!r}")
        rgb = (int(raw[0]), int(raw[1]), int(raw[2]))
    else:
        raise ValueError(
            f"Province {province_id} metadata must provide R/G/B, rgb, or color"
        )
    if any(not 0 <= channel <= 255 for channel in rgb):
        raise ValueError(f"Province {province_id} RGB out of range 0..255: {rgb}")
    if rgb == (0, 0, 0):
        raise ValueError(f"Province {province_id} cannot use reserved black color (0, 0, 0)")
    return rgb


def _normalise_mask_metadata(
    province_metadata: Sequence[Mapping[str, Any]],
    state_metadata: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not province_metadata:
        raise ValueError("province_metadata must contain at least one province")

    provinces: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    seen_colors: dict[tuple[int, int, int], int] = {}
    province_by_id: dict[int, dict[str, Any]] = {}

    for raw in province_metadata:
        if "province_id" not in raw:
            raise ValueError(f"Province metadata entry missing 'province_id': {raw!r}")
        province_id = _integer_id(raw["province_id"])
        if province_id <= 0:
            raise ValueError(f"province_id must be positive, got {province_id}")
        if province_id in seen_ids:
            raise ValueError(f"Duplicate province_id in province_metadata: {province_id}")
        seen_ids.add(province_id)

        red, green, blue = _extract_rgb(raw, province_id)
        rgb = (red, green, blue)
        if rgb in seen_colors:
            raise ValueError(
                f"Duplicate RGB color {rgb} shared by provinces "
                f"{seen_colors[rgb]} and {province_id}"
            )
        seen_colors[rgb] = province_id

        entry = dict(raw)
        entry["province_id"] = province_id
        entry["R"] = red
        entry["G"] = green
        entry["B"] = blue
        province_type = str(entry.get("province_type", entry.get("type", "land"))).strip().lower()
        entry["province_type"] = province_type
        if "province_terrain" not in entry and "terrain" in entry:
            entry["province_terrain"] = entry["terrain"]
        raw_tid = entry.get("territory_id")
        if raw_tid in (None, ""):
            raw_tid = entry.get("state_id")
        if raw_tid not in (None, ""):
            entry["territory_id"] = _integer_id(raw_tid)
        provinces.append(entry)
        province_by_id[province_id] = entry

    territories_by_id: dict[int, dict[str, Any]] = {}
    territory_pid_sets: dict[int, set[int]] = {}
    territory_order: list[int] = []
    if state_metadata is not None:
        for raw_state in state_metadata:
            raw_tid = raw_state.get("territory_id")
            if raw_tid in (None, ""):
                raw_tid = raw_state.get("state_id")
            if raw_tid in (None, ""):
                raise ValueError(
                    f"State metadata entry missing 'state_id'/'territory_id': {raw_state!r}"
                )
            territory_id = _integer_id(raw_tid)
            if territory_id <= 0:
                raise ValueError(f"state_id/territory_id must be positive, got {territory_id}")
            if territory_id in territories_by_id:
                raise ValueError(
                    f"Duplicate state_id/territory_id in state_metadata: {territory_id}"
                )
            item = dict(raw_state)
            item["territory_id"] = territory_id
            raw_pids = item.get("province_ids")
            if raw_pids is None:
                raw_pids = item.get("provinces", [])
            pids = [_integer_id(value) for value in raw_pids]
            for pid in pids:
                if pid not in province_by_id:
                    raise ValueError(
                        f"State/territory {territory_id} references unknown province {pid}"
                    )
                existing_tid = province_by_id[pid].get("territory_id")
                if existing_tid not in (None, "") and int(existing_tid) != territory_id:
                    raise ValueError(
                        f"Province {pid} assigned to conflicting territories "
                        f"{existing_tid} and {territory_id}"
                    )
                province_by_id[pid]["territory_id"] = territory_id
            deduped_pids = list(dict.fromkeys(pids))
            item["province_ids"] = deduped_pids
            territories_by_id[territory_id] = item
            territory_pid_sets[territory_id] = set(deduped_pids)
            territory_order.append(territory_id)

    unassigned_land: list[int] = []
    unassigned_sea: list[int] = []
    unassigned_lakes: list[int] = []
    for province in provinces:
        pid = int(province["province_id"])
        tid = province.get("territory_id")
        if tid in (None, ""):
            if province["province_type"] in _OCEAN_TYPES:
                unassigned_sea.append(pid)
            elif province["province_type"] == "lake":
                unassigned_lakes.append(pid)
            else:
                unassigned_land.append(pid)
            continue
        tid_int = int(tid)
        if tid_int not in territories_by_id:
            territories_by_id[tid_int] = {
                "territory_id": tid_int,
                "province_ids": [],
            }
            territory_pid_sets[tid_int] = set()
            territory_order.append(tid_int)
        if pid not in territory_pid_sets[tid_int]:
            territory_pid_sets[tid_int].add(pid)
            territories_by_id[tid_int]["province_ids"].append(pid)

    next_tid = max(territories_by_id, default=0) + 1
    for unassigned_ids, fallback_type in (
        (unassigned_land, "land"),
        (unassigned_sea, "ocean"),
        (unassigned_lakes, "lake"),
    ):
        if not unassigned_ids:
            continue
        territories_by_id[next_tid] = {
            "territory_id": next_tid,
            "territory_type": fallback_type,
            "province_ids": unassigned_ids,
        }
        territory_order.append(next_tid)
        for pid in unassigned_ids:
            province_by_id[pid]["territory_id"] = next_tid
        next_tid += 1

    territories: list[dict[str, Any]] = []
    for tid in territory_order:
        territory = territories_by_id[tid]
        if not territory["province_ids"]:
            raise ValueError(f"State/territory {tid} has no provinces")
        member_types = {
            province_by_id[pid]["province_type"] for pid in territory["province_ids"]
        }
        has_ocean = bool(member_types & _OCEAN_TYPES)
        has_non_ocean = bool(member_types - _OCEAN_TYPES)
        if has_ocean and has_non_ocean:
            raise ValueError(
                f"State/territory {tid} cannot mix land/lake and sea/ocean provinces"
            )
        explicit_type = territory.get("territory_type") or territory.get("type")
        if explicit_type:
            territory["territory_type"] = str(explicit_type).strip().lower()
        elif member_types and member_types <= _OCEAN_TYPES:
            territory["territory_type"] = "ocean"
        elif member_types == {"lake"}:
            territory["territory_type"] = "lake"
        else:
            territory["territory_type"] = "land"
        territories.append(territory)

    return provinces, territories


def export_from_province_mask(
    provinces_image: Image.Image,
    province_metadata: Sequence[Mapping[str, Any]],
    mod_root: str | Path,
    *,
    state_metadata: Sequence[Mapping[str, Any]] | None = None,
    territory_metadata: Sequence[Mapping[str, Any]] | None = None,
    coastal: set[int] | None = None,
    adjacencies: set[tuple[int, int]] | None = None,
    hoi4_install: str | Path | None = None,
    total_conversion: TotalConversionProfile | None = None,
    heightmap_image: Image.Image | None = None,
    rivers_image: Image.Image | None = None,
    terrain_bmp_image: Image.Image | None = None,
    cities_image: Image.Image | None = None,
    trees_image: Image.Image | None = None,
    world_normal_image: Image.Image | None = None,
    normal_strength: float = 1.0,
    colormap_rgb_image: Image.Image | None = None,
    colormap_water_images: WaterColormapInput | None = None,
    custom_adjacencies: Sequence[MapAdjacency] | None = None,
    adjacency_rules_text: str | None = None,
    continents: Sequence[str] | None = None,
    province_continents: Mapping[int, int | str] | None = None,
    generate_positions: bool = False,
    custom_railways: Sequence[RailwaySpec] | None = None,
    custom_supply_nodes: Sequence[int | tuple[int, int]] | None = None,
    wrap_east_west: bool = True,
    strict_colors: bool = False,
    repair_crossings: bool = False,
    repair_naval_regions: bool = True,
    validate_province_boxes: bool = False,
    progress_fn: ProgressCallback | None = None,
    event_progress: EventProgressCallback | None = None,
    cancel_fn: CancelCallback | None = None,
) -> dict[str, str]:
    """Export a complete HOI4 map directly from an authored RGB province mask.

    Skips Voronoi generation and decodes ``provinces_image`` once with NumPy
    to derive province centroids, pixel adjacencies, coastal flags, and
    optional ``positions.txt`` entries, scaling cleanly to 12,000+ provinces.

    Raises:
        ValueError: If metadata is empty, contains duplicate IDs/colors, has
            conflicting state assignments, or ``strict_colors=True`` encounters
            unmapped pixels.
        GenerationCancelled: If ``cancel_fn`` signals cancellation.
    """
    if state_metadata is not None and territory_metadata is not None:
        raise ValueError("Pass only one of state_metadata or territory_metadata")
    check_cancelled(cancel_fn)
    if progress_fn is not None:
        progress_fn(0)
    report_progress(
        event_progress,
        operation="map_export",
        phase="mask_decode",
        current=0,
        total=100,
        message="Decoding pre-baked province mask",
    )

    states_input = state_metadata if state_metadata is not None else territory_metadata
    provinces, territories = _normalise_mask_metadata(province_metadata, states_input)
    if repair_crossings:
        provinces_image, _ = repair_x_crossings(
            provinces_image,
            province_data=provinces,
            wrap_east_west=wrap_east_west,
        )
    raster = _decode_province_raster(provinces, provinces_image)
    if strict_colors and raster.unmatched_count > 0:
        raise ValueError(
            f"provinces_image contains {raster.unmatched_count} pixel(s) "
            "whose RGB color is missing from province_metadata"
        )
    check_cancelled(cancel_fn)

    centroids = _centroids_from_raster(raster, hoi4_coords=True)
    for province in provinces:
        pid = int(province["province_id"])
        if ("x" not in province or "y" not in province) and pid in centroids:
            cx, cz = centroids[pid]
            province.setdefault("x", cx)
            province.setdefault("y", cz)
    for territory in territories:
        if "x" not in territory or "y" not in territory:
            member_coords = [
                centroids[pid] for pid in territory.get("province_ids", []) if pid in centroids
            ]
            if member_coords:
                territory.setdefault(
                    "x", sum(coord[0] for coord in member_coords) / len(member_coords)
                )
                territory.setdefault(
                    "y", sum(coord[1] for coord in member_coords) / len(member_coords)
                )

    def wrapped_progress(percent: int) -> None:
        overall = 10 + round(percent * 90 / 100)
        if progress_fn is not None:
            progress_fn(overall)
        report_progress(
            event_progress,
            operation="map_export",
            phase="export",
            current=overall,
            total=100,
            message=f"Export: {percent}%",
        )

    report = _export_all_map_files_impl(
        provinces,
        provinces_image,
        territories,
        mod_root,
        coastal=coastal,
        adjacencies=adjacencies,
        hoi4_install=hoi4_install,
        total_conversion=total_conversion,
        progress_fn=wrapped_progress if (progress_fn is not None or event_progress is not None) else None,
        cancel_fn=cancel_fn,
        heightmap_image=heightmap_image,
        rivers_image=rivers_image,
        terrain_bmp_image=terrain_bmp_image,
        cities_image=cities_image,
        trees_image=trees_image,
        world_normal_image=world_normal_image,
        normal_strength=normal_strength,
        colormap_rgb_image=colormap_rgb_image,
        colormap_water_images=colormap_water_images,
        custom_adjacencies=custom_adjacencies,
        adjacency_rules_text=adjacency_rules_text,
        continents=continents,
        province_continents=province_continents,
        generate_positions=generate_positions,
        custom_railways=custom_railways,
        custom_supply_nodes=custom_supply_nodes,
        wrap_east_west=wrap_east_west,
        repair_crossings=False,
        repair_naval_regions=repair_naval_regions,
        validate_province_boxes=validate_province_boxes,
        precomputed_raster=raster,
        precomputed_centroids=centroids,
    )
    if progress_fn is not None:
        progress_fn(100)
    report_progress(
        event_progress,
        operation="map_export",
        phase="done",
        current=100,
        total=100,
        message="Province mask export complete",
    )
    return report
