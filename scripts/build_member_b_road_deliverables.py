"""Build Member B final-v01 road-impact table and maps.

The script deliberately avoids optional GDAL/Shapely dependencies.  It reads
the GeoPackage with SQLite, decodes its GeoPackageBinary/WKB line geometries,
projects WGS84 coordinates to UTM zone 49N, and samples every road at no more
than 5 m spacing against the 10 m filtered flood raster.

The reported ``cut_segments`` are model-inferred contiguous road/flood
intersections.  They are potential interruptions, not field-confirmed closures.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sqlite3
import struct
from collections import defaultdict
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from build_member_b_final_deliverables import (
    CLASS_COLORS,
    CLASSES,
    FILTERED_FLOOD_AREA_KM2,
    FILTERED_FLOOD_PIXELS,
    GRID_PATH,
    MAP_DIR,
    MASK_PATH,
    STUDY_MASK_PATH,
    TABLE_DIR,
    VERSION,
    filter_connected_components,
    font,
    write_csv,
    write_json,
)


ROOT = Path(__file__).resolve().parents[1]
GPKG_PATH = (
    ROOT
    / "data"
    / "external"
    / "planet_108.794_22.651_99d54e26_geopackage"
    / "planet_108.794_22.651_99d54e26-geopackage"
    / "planet_108.794_22.651_99d54e26.gpkg"
)
ASSESSMENT_GRID_PATH = TABLE_DIR / "assessment_grid_final_v01.csv"

RASTER_ORIGIN_X = 273_290.0
RASTER_ORIGIN_Y = 2_559_770.0
PIXEL_SIZE_M = 10.0
ROAD_SAMPLE_STEP_M = 5.0

ROAD_CLASS_ORDER = ("高速", "国道", "省道", "县乡及其他")
ROAD_CLASS_BY_HIGHWAY = {
    "motorway": "高速",
    "motorway_link": "高速",
    "trunk": "高速",
    "trunk_link": "高速",
    "primary": "国道",
    "primary_link": "国道",
    "secondary": "省道",
    "secondary_link": "省道",
    "tertiary": "县乡及其他",
    "tertiary_link": "县乡及其他",
    "unclassified": "县乡及其他",
    "residential": "县乡及其他",
    "service": "县乡及其他",
    "living_street": "县乡及其他",
    "track": "县乡及其他",
}
INTENSITY_RANK = {name: index for index, name in enumerate(CLASSES)}
REF_PATTERN = re.compile(r'"ref"=>"([^"]+)"')


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_gpkg_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def parse_ref(other_tags: str) -> str:
    match = REF_PATTERN.search(other_tags)
    return "" if match is None else match.group(1)


def gpkg_wkb_offset(blob: bytes) -> int:
    if len(blob) < 8 or blob[:2] != b"GP":
        raise ValueError("invalid GeoPackageBinary header")
    flags = blob[3]
    little_endian = bool(flags & 0b00000001)
    envelope_code = (flags >> 1) & 0b00000111
    if envelope_code not in {0, 1, 2, 3, 4}:
        raise ValueError(f"unsupported GeoPackage envelope code: {envelope_code}")
    endian = "<" if little_endian else ">"
    struct.unpack_from(endian + "i", blob, 4)
    envelope_doubles = {0: 0, 1: 4, 2: 6, 3: 6, 4: 8}[envelope_code]
    return 8 + 8 * envelope_doubles


def parse_wkb_linestring(blob: bytes, offset: int) -> list[tuple[float, float]]:
    byte_order = blob[offset]
    if byte_order not in (0, 1):
        raise ValueError(f"invalid WKB byte order: {byte_order}")
    endian = "<" if byte_order == 1 else ">"
    geometry_type = struct.unpack_from(endian + "I", blob, offset + 1)[0]
    base_type = geometry_type & 0x0FFFFFFF
    if base_type >= 1000:
        base_type %= 1000
    if base_type != 2:
        raise ValueError(f"expected WKB LineString, got type {geometry_type}")
    point_count = struct.unpack_from(endian + "I", blob, offset + 5)[0]
    coordinate_offset = offset + 9
    expected_size = coordinate_offset + point_count * 16
    if expected_size > len(blob):
        raise ValueError("truncated WKB LineString")
    values = struct.unpack_from(
        endian + "d" * (point_count * 2),
        blob,
        coordinate_offset,
    )
    return [
        (float(values[index]), float(values[index + 1]))
        for index in range(0, len(values), 2)
    ]


def parse_gpkg_linestring(blob: bytes) -> list[tuple[float, float]]:
    return parse_wkb_linestring(blob, gpkg_wkb_offset(blob))


def wgs84_to_utm49(lon: float, lat: float) -> tuple[float, float]:
    """Project WGS84 longitude/latitude to EPSG:32649."""
    semi_major = 6_378_137.0
    eccentricity_squared = 0.00669438
    scale_factor = 0.9996
    longitude_origin = 111.0

    latitude_radians = math.radians(lat)
    longitude_radians = math.radians(lon)
    origin_radians = math.radians(longitude_origin)
    eccentricity_prime_squared = eccentricity_squared / (1.0 - eccentricity_squared)

    n_value = semi_major / math.sqrt(
        1.0 - eccentricity_squared * math.sin(latitude_radians) ** 2
    )
    t_value = math.tan(latitude_radians) ** 2
    c_value = eccentricity_prime_squared * math.cos(latitude_radians) ** 2
    a_value = math.cos(latitude_radians) * (longitude_radians - origin_radians)
    meridional_arc = semi_major * (
        (1.0
         - eccentricity_squared / 4.0
         - 3.0 * eccentricity_squared**2 / 64.0
         - 5.0 * eccentricity_squared**3 / 256.0)
        * latitude_radians
        - (
            3.0 * eccentricity_squared / 8.0
            + 3.0 * eccentricity_squared**2 / 32.0
            + 45.0 * eccentricity_squared**3 / 1024.0
        )
        * math.sin(2.0 * latitude_radians)
        + (
            15.0 * eccentricity_squared**2 / 256.0
            + 45.0 * eccentricity_squared**3 / 1024.0
        )
        * math.sin(4.0 * latitude_radians)
        - (35.0 * eccentricity_squared**3 / 3072.0)
        * math.sin(6.0 * latitude_radians)
    )

    easting = scale_factor * n_value * (
        a_value
        + (1.0 - t_value + c_value) * a_value**3 / 6.0
        + (
            5.0
            - 18.0 * t_value
            + t_value**2
            + 72.0 * c_value
            - 58.0 * eccentricity_prime_squared
        )
        * a_value**5
        / 120.0
    ) + 500_000.0
    northing = scale_factor * (
        meridional_arc
        + n_value
        * math.tan(latitude_radians)
        * (
            a_value**2 / 2.0
            + (
                5.0
                - t_value
                + 9.0 * c_value
                + 4.0 * c_value**2
            )
            * a_value**4
            / 24.0
            + (
                61.0
                - 58.0 * t_value
                + t_value**2
                + 600.0 * c_value
                - 330.0 * eccentricity_prime_squared
            )
            * a_value**6
            / 720.0
        )
    )
    return easting, northing


def load_intensity_raster(shape: tuple[int, int]) -> np.ndarray:
    grid_payload = json.loads(GRID_PATH.read_text(encoding="utf-8"))
    with ASSESSMENT_GRID_PATH.open("r", encoding="utf-8-sig", newline="") as stream:
        assessment = {
            row["grid_id"]: row["intensity_class"] for row in csv.DictReader(stream)
        }
    class_code = {name: index + 1 for index, name in enumerate(CLASSES)}
    class_raster = np.zeros(shape, dtype=np.uint8)
    for cell in grid_payload["cells"]:
        class_name = assessment[str(cell["grid_id"])]
        class_raster[
            int(cell["row_start"]):int(cell["row_stop"]),
            int(cell["column_start"]):int(cell["column_stop"]),
        ] = class_code[class_name]
    return class_raster


def finalize_run(
    current: dict[str, object] | None,
    runs: list[dict[str, object]],
) -> None:
    if current is None:
        return
    if float(current["length_m"]) <= 0:
        return
    current["intensity_class"] = CLASSES[int(current.pop("max_rank"))]
    runs.append(current)


def sample_road(
    projected: list[tuple[float, float]],
    road_properties: dict[str, str],
    filtered_mask: np.ndarray,
    class_raster: np.ndarray,
) -> list[dict[str, object]]:
    height, width = filtered_mask.shape
    runs: list[dict[str, object]] = []
    current: dict[str, object] | None = None

    for start, stop in zip(projected, projected[1:], strict=False):
        dx = stop[0] - start[0]
        dy = stop[1] - start[1]
        segment_length = math.hypot(dx, dy)
        if segment_length == 0:
            continue
        sample_count = max(1, int(math.ceil(segment_length / ROAD_SAMPLE_STEP_M)))
        interval_length = segment_length / sample_count
        for index in range(sample_count):
            start_fraction = index / sample_count
            stop_fraction = (index + 1) / sample_count
            midpoint_fraction = (start_fraction + stop_fraction) / 2.0
            midpoint_x = start[0] + midpoint_fraction * dx
            midpoint_y = start[1] + midpoint_fraction * dy
            column = int(math.floor((midpoint_x - RASTER_ORIGIN_X) / PIXEL_SIZE_M))
            row = int(math.floor((RASTER_ORIGIN_Y - midpoint_y) / PIXEL_SIZE_M))
            flooded = (
                0 <= row < height
                and 0 <= column < width
                and bool(filtered_mask[row, column])
            )
            if not flooded:
                finalize_run(current, runs)
                current = None
                continue

            class_code = int(class_raster[row, column])
            if class_code == 0:
                raise RuntimeError("flooded road sample has no intensity class")
            interval_start = (
                start[0] + start_fraction * dx,
                start[1] + start_fraction * dy,
            )
            interval_stop = (
                start[0] + stop_fraction * dx,
                start[1] + stop_fraction * dy,
            )
            if current is None:
                current = {
                    **road_properties,
                    "length_m": 0.0,
                    "max_rank": class_code - 1,
                    "points": [interval_start],
                }
            current["length_m"] = float(current["length_m"]) + interval_length
            current["max_rank"] = max(int(current["max_rank"]), class_code - 1)
            points = current["points"]
            assert isinstance(points, list)
            points.append(interval_stop)

    finalize_run(current, runs)
    return runs


def read_and_analyze_roads(
    filtered_mask: np.ndarray,
    class_raster: np.ndarray,
) -> tuple[list[list[tuple[float, float]]], list[dict[str, object]], dict[str, int]]:
    connection = sqlite3.connect(GPKG_PATH)
    connection.text_factory = bytes
    all_road_lines: list[list[tuple[float, float]]] = []
    affected_runs: list[dict[str, object]] = []
    diagnostics = {
        "line_features_total": 0,
        "line_features_included": 0,
        "line_features_with_flood_intersection": 0,
        "geometry_parse_failures": 0,
    }
    try:
        query = """
            SELECT id, osm_id, name, highway, other_tags, geom
            FROM lines
            WHERE highway IS NOT NULL
        """
        for row in connection.execute(query):
            diagnostics["line_features_total"] += 1
            feature_id, osm_id_raw, name_raw, highway_raw, tags_raw, geometry = row
            highway = decode_gpkg_text(highway_raw)
            road_class = ROAD_CLASS_BY_HIGHWAY.get(highway)
            if road_class is None:
                continue
            diagnostics["line_features_included"] += 1
            try:
                lon_lat = parse_gpkg_linestring(bytes(geometry))
            except (ValueError, struct.error):
                diagnostics["geometry_parse_failures"] += 1
                continue
            projected = [wgs84_to_utm49(lon, lat) for lon, lat in lon_lat]
            if len(projected) < 2:
                continue
            all_road_lines.append(projected)
            other_tags = decode_gpkg_text(tags_raw)
            properties = {
                "feature_id": str(feature_id),
                "osm_id": decode_gpkg_text(osm_id_raw),
                "road_name": decode_gpkg_text(name_raw),
                "road_ref": parse_ref(other_tags),
                "highway": highway,
                "road_class": road_class,
            }
            feature_runs = sample_road(
                projected,
                properties,
                filtered_mask,
                class_raster,
            )
            if feature_runs:
                diagnostics["line_features_with_flood_intersection"] += 1
                affected_runs.extend(feature_runs)
    finally:
        connection.close()
    return all_road_lines, affected_runs, diagnostics


def road_summary_rows(
    runs: list[dict[str, object]],
) -> list[dict[str, object]]:
    grouped_length: defaultdict[tuple[str, str], float] = defaultdict(float)
    grouped_count: defaultdict[tuple[str, str], int] = defaultdict(int)
    for run in runs:
        key = (str(run["road_class"]), str(run["intensity_class"]))
        grouped_length[key] += float(run["length_m"])
        grouped_count[key] += 1

    rows: list[dict[str, object]] = []
    for road_class in ROAD_CLASS_ORDER:
        for intensity_class in CLASSES:
            key = (road_class, intensity_class)
            rows.append(
                {
                    "road_class": road_class,
                    "intensity_class": intensity_class,
                    "length_km": f"{grouped_length[key] / 1000.0:.4f}",
                    "cut_segments": grouped_count[key],
                }
            )
    return rows


def aggregate_named_roads(
    runs: Iterable[dict[str, object]],
) -> list[dict[str, object]]:
    totals: defaultdict[tuple[str, str, str], float] = defaultdict(float)
    segments: defaultdict[tuple[str, str, str], int] = defaultdict(int)
    max_rank: defaultdict[tuple[str, str, str], int] = defaultdict(int)
    for run in runs:
        name = str(run["road_name"]).strip()
        reference = str(run["road_ref"]).strip()
        if not name and not reference:
            continue
        key = (name, reference, str(run["road_class"]))
        totals[key] += float(run["length_m"])
        segments[key] += 1
        max_rank[key] = max(
            max_rank[key],
            INTENSITY_RANK[str(run["intensity_class"])],
        )
    ordered = sorted(totals, key=lambda key: totals[key], reverse=True)
    return [
        {
            "road_name": key[0],
            "road_ref": key[1],
            "road_class": key[2],
            "affected_length_km": round(totals[key] / 1000.0, 4),
            "potential_cut_segments": segments[key],
            "maximum_intensity": CLASSES[max_rank[key]],
        }
        for key in ordered[:20]
    ]


def build_road_map(
    study_mask: np.ndarray,
    filtered_mask: np.ndarray,
    class_raster: np.ndarray,
    all_road_lines: list[list[tuple[float, float]]],
    runs: list[dict[str, object]],
    png_path: Path,
    pdf_path: Path,
) -> None:
    study_rows, study_columns = np.where(study_mask == 1)
    row_min, row_max = int(study_rows.min()), int(study_rows.max()) + 1
    column_min, column_max = int(study_columns.min()), int(study_columns.max()) + 1
    cropped_study = study_mask[row_min:row_max, column_min:column_max] == 1
    cropped_flood = filtered_mask[row_min:row_max, column_min:column_max]
    cropped_classes = class_raster[row_min:row_max, column_min:column_max]

    map_width = 2050
    map_height = int(round(map_width * cropped_study.shape[0] / cropped_study.shape[1]))
    scale_x = map_width / cropped_study.shape[1]
    scale_y = map_height / cropped_study.shape[0]

    base_array = np.full((*cropped_study.shape, 3), 255, dtype=np.uint8)
    base_array[cropped_study] = (246, 247, 248)
    base_array[cropped_flood] = (189, 215, 231)
    map_image = Image.fromarray(base_array, mode="RGB").resize(
        (map_width, map_height),
        Image.Resampling.NEAREST,
    )

    canvas_width = 2550
    canvas_height = max(2100, map_height + 320)
    result = Image.new("RGB", (canvas_width, canvas_height), "white")
    map_x, map_y = 100, 175
    result.paste(map_image, (map_x, map_y))
    draw = ImageDraw.Draw(result)

    def map_point(point: tuple[float, float]) -> tuple[int, int]:
        column = (point[0] - RASTER_ORIGIN_X) / PIXEL_SIZE_M
        row = (RASTER_ORIGIN_Y - point[1]) / PIXEL_SIZE_M
        return (
            int(round(map_x + (column - column_min) * scale_x)),
            int(round(map_y + (row - row_min) * scale_y)),
        )

    study_image = Image.fromarray(
        (cropped_study * 255).astype(np.uint8),
        mode="L",
    ).resize(
        (map_width, map_height),
        Image.Resampling.NEAREST,
    )
    road_layer = Image.new("RGBA", result.size, (255, 255, 255, 0))
    road_draw = ImageDraw.Draw(road_layer)
    for line in all_road_lines:
        if len(line) >= 2:
            road_draw.line(
                [map_point(point) for point in line],
                fill=(135, 142, 150, 100),
                width=2,
                joint="curve",
            )
    road_alpha = np.asarray(road_layer.getchannel("A"))
    study_clip = np.zeros((canvas_height, canvas_width), dtype=np.uint8)
    study_clip[
        map_y:map_y + map_height,
        map_x:map_x + map_width,
    ] = np.asarray(study_image)
    road_layer.putalpha(
        Image.fromarray(np.minimum(road_alpha, study_clip).astype(np.uint8), mode="L")
    )
    result.paste(road_layer, (0, 0), road_layer)

    for run in runs:
        points = run["points"]
        assert isinstance(points, list)
        if len(points) < 2:
            continue
        class_name = str(run["intensity_class"])
        mapped_points = [map_point(point) for point in points]
        draw.line(
            mapped_points,
            fill=(255, 255, 255),
            width=14,
            joint="curve",
        )
        draw.line(
            mapped_points,
            fill=CLASS_COLORS[class_name],
            width=9,
            joint="curve",
        )

    study_binary = np.asarray(study_image) > 0
    edge = study_binary & (
        ~np.roll(study_binary, 1, axis=0)
        | ~np.roll(study_binary, -1, axis=0)
        | ~np.roll(study_binary, 1, axis=1)
        | ~np.roll(study_binary, -1, axis=1)
    )
    edge_layer = Image.new("RGBA", (map_width, map_height), (0, 0, 0, 0))
    edge_pixels = np.asarray(edge_layer).copy()
    edge_pixels[edge] = (35, 35, 35, 255)
    edge_layer = Image.fromarray(edge_pixels, mode="RGBA")
    result.paste(edge_layer, (map_x, map_y), edge_layer)

    draw.text(
        (100, 45),
        "横州市道路潜在中断分布（final v01）",
        fill=(20, 20, 20),
        font=font(52, True),
    )
    draw.text(
        (100, 112),
        "道路与 CC≥10 px 新增淹没斑块相交；颜色为相交网格最高强度，不代表实测封路",
        fill=(70, 70, 70),
        font=font(27),
    )

    legend_x = map_x + map_width + 65
    legend_y = map_y + 90
    draw.text(
        (legend_x, legend_y - 55),
        "潜在中断强度",
        fill=(30, 30, 30),
        font=font(30, True),
    )
    for index, class_name in enumerate(CLASSES):
        y = legend_y + index * 88
        draw.line(
            (legend_x, y + 25, legend_x + 58, y + 25),
            fill=CLASS_COLORS[class_name],
            width=9,
        )
        draw.text(
            (legend_x + 75, y + 6),
            class_name,
            fill=(30, 30, 30),
            font=font(28),
        )
    draw.line(
        (legend_x, legend_y + 390, legend_x + 58, legend_y + 390),
        fill=(135, 142, 150),
        width=3,
    )
    draw.text(
        (legend_x + 75, legend_y + 371),
        "其他道路",
        fill=(60, 60, 60),
        font=font(25),
    )
    draw.rectangle(
        (
            legend_x,
            legend_y + 432,
            legend_x + 58,
            legend_y + 460,
        ),
        fill=(189, 215, 231),
        outline=(110, 135, 150),
        width=1,
    )
    draw.text(
        (legend_x + 75, legend_y + 426),
        "过滤后淹没",
        fill=(60, 60, 60),
        font=font(25),
    )
    draw.text(
        (legend_x, legend_y + 510),
        "道路来源：OSM/BBBike",
        fill=(65, 65, 65),
        font=font(21),
    )
    draw.text(
        (legend_x, legend_y + 555),
        "投影：EPSG:32649",
        fill=(65, 65, 65),
        font=font(21),
    )
    draw.text(
        (legend_x, legend_y + 600),
        "采样步长：≤5 m",
        fill=(65, 65, 65),
        font=font(21),
    )

    bar_km = 10
    bar_pixels = int(round((bar_km * 1000.0 / PIXEL_SIZE_M) * scale_x))
    bar_x = map_x + 80
    bar_y = map_y + map_height - 70
    draw.line(
        (bar_x, bar_y, bar_x + bar_pixels, bar_y),
        fill=(20, 20, 20),
        width=8,
    )
    draw.line((bar_x, bar_y - 12, bar_x, bar_y + 12), fill=(20, 20, 20), width=4)
    draw.line(
        (bar_x + bar_pixels, bar_y - 12, bar_x + bar_pixels, bar_y + 12),
        fill=(20, 20, 20),
        width=4,
    )
    draw.text(
        (bar_x + bar_pixels // 2 - 45, bar_y - 50),
        f"{bar_km} km",
        fill=(20, 20, 20),
        font=font(22, True),
    )

    north_x = map_x + map_width - 95
    north_y = map_y + 95
    draw.text((north_x - 12, north_y - 62), "N", fill=(20, 20, 20), font=font(28, True))
    draw.polygon(
        [
            (north_x, north_y - 25),
            (north_x - 18, north_y + 28),
            (north_x, north_y + 18),
            (north_x + 18, north_y + 28),
        ],
        fill=(20, 20, 20),
    )

    png_path.parent.mkdir(parents=True, exist_ok=True)
    result.save(png_path, format="PNG", dpi=(300, 300), optimize=True)

    page_width, page_height = landscape(A4)
    pdf = canvas.Canvas(str(pdf_path), pagesize=(page_width, page_height))
    pdf.drawImage(
        ImageReader(result),
        0,
        0,
        width=page_width,
        height=page_height,
        preserveAspectRatio=True,
        anchor="c",
    )
    pdf.showPage()
    pdf.save()


def main() -> None:
    for path in (GPKG_PATH, MASK_PATH, STUDY_MASK_PATH, GRID_PATH, ASSESSMENT_GRID_PATH):
        if not path.exists():
            raise FileNotFoundError(path)

    mask = np.asarray(Image.open(MASK_PATH), dtype=np.uint8)
    study_mask = np.asarray(Image.open(STUDY_MASK_PATH), dtype=np.uint8)
    if mask.shape != study_mask.shape:
        raise RuntimeError("flood mask and study mask dimensions differ")
    filtered_mask, component_diagnostics = filter_connected_components(mask)
    if int(filtered_mask.sum()) != FILTERED_FLOOD_PIXELS:
        raise RuntimeError("filtered flood pixel total differs from final-v01 contract")
    class_raster = load_intensity_raster(mask.shape)

    all_road_lines, affected_runs, road_diagnostics = read_and_analyze_roads(
        filtered_mask,
        class_raster,
    )
    if road_diagnostics["geometry_parse_failures"] != 0:
        raise RuntimeError(f"road geometry parse failures: {road_diagnostics}")
    if not affected_runs:
        raise RuntimeError("no affected road runs found")

    summary_rows = road_summary_rows(affected_runs)
    road_table_path = TABLE_DIR / "hengzhou_road_impact_summary_final_v01.csv"
    write_csv(
        road_table_path,
        ["road_class", "intensity_class", "length_km", "cut_segments"],
        summary_rows,
    )

    total_length_km = sum(float(run["length_m"]) for run in affected_runs) / 1000.0
    total_segments = len(affected_runs)
    by_road_class: dict[str, dict[str, object]] = {}
    for road_class in ROAD_CLASS_ORDER:
        selected = [
            run for run in affected_runs if str(run["road_class"]) == road_class
        ]
        by_road_class[road_class] = {
            "length_km": round(
                sum(float(run["length_m"]) for run in selected) / 1000.0,
                4,
            ),
            "potential_cut_segments": len(selected),
        }
    by_intensity: dict[str, dict[str, object]] = {}
    for class_name in CLASSES:
        selected = [
            run
            for run in affected_runs
            if str(run["intensity_class"]) == class_name
        ]
        by_intensity[class_name] = {
            "length_km": round(
                sum(float(run["length_m"]) for run in selected) / 1000.0,
                4,
            ),
            "potential_cut_segments": len(selected),
        }

    metadata_path = TABLE_DIR / "hengzhou_road_impact_metadata_final_v01.json"
    write_json(
        metadata_path,
        {
            "version": VERSION,
            "data_status": "final",
            "source": {
                "provider": "OpenStreetMap contributors / BBBike extract service",
                "file": GPKG_PATH.name,
                "sha256": sha256(GPKG_PATH),
                "crs": "EPSG:4326",
                "bounds_lon_lat": [108.4155535, 22.3451738, 110.0903418, 23.2019747],
                "requested_bbox_lon_lat": [108.794, 22.491, 109.612, 23.129],
                "created_utc": "2026-11-29T07:19:47Z",
            },
            "method": {
                "flood_mask": "8-neighbour connected components >= 10 pixels",
                "filtered_flood_pixels": FILTERED_FLOOD_PIXELS,
                "filtered_flood_area_km2": FILTERED_FLOOD_AREA_KM2,
                "road_projection": "EPSG:4326 to EPSG:32649",
                "sample_step_m_maximum": ROAD_SAMPLE_STEP_M,
                "affected_definition": (
                    "Road sample intervals whose midpoints fall in filtered flood pixels"
                ),
                "intensity_definition": (
                    "Highest final-v01 1 km grid intensity along each contiguous "
                    "road/flood intersection"
                ),
                "cut_segments_definition": (
                    "Model-inferred contiguous road/flood intersections; potential "
                    "interruptions, not field-confirmed closures"
                ),
            },
            "component_diagnostics": component_diagnostics,
            "road_diagnostics": road_diagnostics,
            "total_affected_length_km": round(total_length_km, 4),
            "potential_cut_segments": total_segments,
            "by_road_class": by_road_class,
            "by_intensity": by_intensity,
            "top_named_roads": aggregate_named_roads(affected_runs),
            "figure_caption": (
                "潜在中断路段主要集中在较强至极强网格；结果表示模型淹没斑块"
                "与OSM道路中心线的空间交叠，不等同于现场封路记录。"
            ),
        },
    )

    png_path = MAP_DIR / "hengzhou_road_impact_map_final_v01.png"
    pdf_path = MAP_DIR / "hengzhou_road_impact_map_final_v01.pdf"
    build_road_map(
        study_mask,
        filtered_mask,
        class_raster,
        all_road_lines,
        affected_runs,
        png_path,
        pdf_path,
    )

    csv_total = sum(float(row["length_km"]) for row in summary_rows)
    if not math.isclose(csv_total, total_length_km, abs_tol=0.001):
        raise RuntimeError(
            f"road table length does not reconcile: {csv_total} vs {total_length_km}"
        )
    if sum(int(row["cut_segments"]) for row in summary_rows) != total_segments:
        raise RuntimeError("road table cut segment count does not reconcile")

    print(
        json.dumps(
            {
                "road_table": str(road_table_path),
                "road_metadata": str(metadata_path),
                "road_map_png": str(png_path),
                "road_map_pdf": str(pdf_path),
                "total_affected_length_km": round(total_length_km, 4),
                "potential_cut_segments": total_segments,
                "by_road_class": by_road_class,
                "by_intensity": by_intensity,
                "road_diagnostics": road_diagnostics,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
