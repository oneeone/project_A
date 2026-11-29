"""Build Member B final-v01 intensity deliverables from A's frozen rasters.

The final rasters are byte-identical to candidate-v01.  Until the final ZIP is
placed locally, this script therefore reads the verified candidate TIFFs while
recording the authoritative final-v01 version and hashes supplied by Member A.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
CANDIDATE_DIR = (
    ROOT / "data" / "interim" / "handoff2_candidate_v01" / "hengzhou_candidate_v01"
)
MASK_PATH = CANDIDATE_DIR / "hengzhou_flood_mask_candidate_v01.tif"
PROBABILITY_PATH = CANDIDATE_DIR / "hengzhou_flood_probability_candidate_v01.tif"
UNCERTAINTY_PATH = CANDIDATE_DIR / "hengzhou_flood_uncertainty_candidate_v01.tif"
STUDY_MASK_PATH = ROOT / "data" / "processed" / "study_area_mask_final_v01.tif"
GRID_PATH = ROOT / "outputs" / "tables" / "hengzhou_grid_1km.json"

TABLE_DIR = ROOT / "outputs" / "tables"
MAP_DIR = ROOT / "outputs" / "maps"
DOC_DIR = ROOT / "docs"

VERSION = "final_v01"
DATA_STATUS = "final"
PIXEL_AREA_KM2 = 0.0001
TOTAL_FLOOD_PIXELS = 259_731
TOTAL_FLOOD_AREA_KM2 = 25.9731
FILTERED_FLOOD_PIXELS = 247_081
FILTERED_FLOOD_AREA_KM2 = 24.7081
MIN_COMPONENT_PIXELS = 10
BREAKS = (0.1162346884, 0.3774362353, 0.7457304164)
CLASSES = ("一般", "较强", "强", "极强")
NO_FLOOD_CLASS = "无淹没"
CLASS_COLORS = {
    "一般": (255, 237, 160),
    "较强": (254, 178, 76),
    "强": (240, 59, 32),
    "极强": (128, 0, 38),
}
NO_FLOOD_COLOR = (232, 235, 238)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


class UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = np.arange(size, dtype=np.int32)
        self.rank = np.zeros(size, dtype=np.uint8)

    def find(self, item: int) -> int:
        parent = self.parent
        root = item
        while int(parent[root]) != root:
            root = int(parent[root])
        while int(parent[item]) != item:
            nxt = int(parent[item])
            parent[item] = root
            item = nxt
        return root

    def union(self, left: int, right: int) -> None:
        root_left = self.find(left)
        root_right = self.find(right)
        if root_left == root_right:
            return
        rank = self.rank
        parent = self.parent
        if rank[root_left] < rank[root_right]:
            parent[root_left] = root_right
        elif rank[root_left] > rank[root_right]:
            parent[root_right] = root_left
        else:
            parent[root_right] = root_left
            rank[root_left] += 1


def filter_connected_components(flood_mask: np.ndarray) -> tuple[np.ndarray, dict[str, int]]:
    height, width = flood_mask.shape
    flat = np.flatnonzero(flood_mask == 1).astype(np.int64)
    lookup = {int(value): index for index, value in enumerate(flat)}
    union_find = UnionFind(len(flat))

    for index, value_np in enumerate(flat):
        value = int(value_np)
        row, column = divmod(value, width)
        neighbours = []
        if column > 0:
            neighbours.append(value - 1)
        if row > 0:
            neighbours.append(value - width)
            if column > 0:
                neighbours.append(value - width - 1)
            if column + 1 < width:
                neighbours.append(value - width + 1)
        for neighbour in neighbours:
            other = lookup.get(neighbour)
            if other is not None:
                union_find.union(index, other)

    roots = np.fromiter(
        (union_find.find(index) for index in range(len(flat))),
        dtype=np.int32,
        count=len(flat),
    )
    root_counts = Counter(int(root) for root in roots)
    keep = np.fromiter(
        (root_counts[int(root)] >= MIN_COMPONENT_PIXELS for root in roots),
        dtype=bool,
        count=len(roots),
    )
    kept_flat = flat[keep]
    filtered = np.zeros((height, width), dtype=bool)
    filtered.flat[kept_flat] = True
    diagnostics = {
        "connectivity": 8,
        "component_count": len(root_counts),
        "retained_component_count": sum(
            count >= MIN_COMPONENT_PIXELS for count in root_counts.values()
        ),
        "retained_pixels": int(keep.sum()),
        "largest_component_pixels": max(root_counts.values()),
    }
    return filtered, diagnostics


def robust_unit_scale(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=np.float64)
    lower, upper = np.quantile(values, [0.05, 0.95])
    if upper <= lower:
        return np.zeros(values.shape, dtype=np.float64)
    return np.clip((values - lower) / (upper - lower), 0.0, 1.0)


def classify_score(score: float) -> str:
    if score <= BREAKS[0]:
        return CLASSES[0]
    if score <= BREAKS[1]:
        return CLASSES[1]
    if score <= BREAKS[2]:
        return CLASSES[2]
    return CLASSES[3]


def confidence(score: float, uncertainty_scaled: float) -> float:
    index = int(np.searchsorted(np.asarray(BREAKS), score, side="left"))
    bounds = np.asarray((0.0, *BREAKS, 1.0), dtype=np.float64)
    class_width = max(bounds[index + 1] - bounds[index], 1e-12)
    lower_distance = math.inf if index == 0 else abs(score - BREAKS[index - 1])
    upper_distance = math.inf if index == len(BREAKS) else abs(score - BREAKS[index])
    boundary_component = float(
        np.clip(min(lower_distance, upper_distance) / (class_width / 2.0), 0.0, 1.0)
    )
    return boundary_component * (1.0 - float(np.clip(uncertainty_scaled, 0.0, 1.0)))


def grid_statistics(
    cells: list[dict[str, object]],
    study_mask: np.ndarray,
    filtered_mask: np.ndarray,
) -> list[dict[str, object]]:
    probability_image = Image.open(PROBABILITY_PATH)
    uncertainty_image = Image.open(UNCERTAINTY_PATH)
    rows: list[dict[str, object]] = []

    for cell in cells:
        row_start = int(cell["row_start"])
        row_stop = int(cell["row_stop"])
        column_start = int(cell["column_start"])
        column_stop = int(cell["column_stop"])
        box = (column_start, row_start, column_stop, row_stop)
        cell_study = study_mask[row_start:row_stop, column_start:column_stop] == 1
        probability = np.asarray(probability_image.crop(box), dtype=np.float32)
        uncertainty = np.asarray(uncertainty_image.crop(box), dtype=np.float32)
        valid = (
            cell_study
            & np.isfinite(probability)
            & (probability >= 0)
            & (probability <= 1)
            & np.isfinite(uncertainty)
            & (uncertainty >= 0)
        )
        valid_count = int(valid.sum())
        if valid_count == 0:
            raise RuntimeError(f"{cell['grid_id']} has no valid model pixels")
        flooded_count = int(
            filtered_mask[row_start:row_stop, column_start:column_stop].sum()
        )
        grid_area = float(cell["grid_area_km2"])
        flood_area = flooded_count * PIXEL_AREA_KM2
        rows.append(
            {
                "grid_id": str(cell["grid_id"]),
                "center_x": float(cell["center_x"]),
                "center_y": float(cell["center_y"]),
                "grid_area_km2": grid_area,
                "flood_area_km2": flood_area,
                "flood_ratio": flood_area / grid_area,
                "mean_flood_prob": float(probability[valid].mean()),
                "mean_uncertainty": float(uncertainty[valid].mean()),
                "filtered_flood_pixels": flooded_count,
                "row_start": row_start,
                "row_stop": row_stop,
                "column_start": column_start,
                "column_stop": column_stop,
            }
        )

    probability_image.close()
    uncertainty_image.close()
    flood_area = np.asarray([row["flood_area_km2"] for row in rows], dtype=np.float64)
    flood_ratio = np.asarray([row["flood_ratio"] for row in rows], dtype=np.float64)
    scores = 0.5 * robust_unit_scale(flood_area) + 0.5 * robust_unit_scale(flood_ratio)
    uncertainty_values = np.asarray(
        [row["mean_uncertainty"] for row in rows], dtype=np.float64
    )
    uncertainty_scaled = robust_unit_scale(uncertainty_values)

    for row, score, scaled in zip(rows, scores, uncertainty_scaled, strict=True):
        row["intensity_score"] = float(score)
        row["intensity_class"] = classify_score(float(score))
        row["intensity_confidence"] = confidence(float(score), float(scaled))
        has_flood = int(row["filtered_flood_pixels"]) > 0
        row["flood_status"] = "flooded" if has_flood else "no_flood"
        row["intensity_display_class"] = (
            row["intensity_class"] if has_flood else NO_FLOOD_CLASS
        )
        row["data_status"] = DATA_STATUS
        row["version"] = VERSION
    return rows


def build_summary_rows(grid_rows: list[dict[str, object]]) -> list[dict[str, object]]:
    summary: list[dict[str, object]] = []
    for class_name in CLASSES:
        selected = [
            row
            for row in grid_rows
            if int(row["filtered_flood_pixels"]) > 0
            and row["intensity_class"] == class_name
        ]
        pixels = sum(int(row["filtered_flood_pixels"]) for row in selected)
        summary.append(
            {
                "class": class_name,
                "n_cells": len(selected),
                "n_pixels": pixels,
                "area_km2": f"{pixels * PIXEL_AREA_KM2:.4f}",
                "share_of_filtered": f"{pixels / FILTERED_FLOOD_PIXELS:.10f}",
                "share_of_total_flood": f"{pixels / TOTAL_FLOOD_PIXELS:.10f}",
            }
        )
    return summary


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        Path(r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\simhei.ttf"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def build_intensity_map(
    grid_rows: list[dict[str, object]],
    study_mask: np.ndarray,
    png_path: Path,
    pdf_path: Path,
) -> None:
    height, width = study_mask.shape
    class_code = {name: index + 1 for index, name in enumerate(CLASSES)}
    class_raster = np.zeros((height, width), dtype=np.uint8)
    for row in grid_rows:
        if int(row["filtered_flood_pixels"]) == 0:
            continue
        class_raster[
            int(row["row_start"]):int(row["row_stop"]),
            int(row["column_start"]):int(row["column_stop"]),
        ] = class_code[str(row["intensity_class"])]
    class_raster[study_mask != 1] = 0

    study_rows, study_columns = np.where(study_mask == 1)
    row_min, row_max = int(study_rows.min()), int(study_rows.max()) + 1
    column_min, column_max = int(study_columns.min()), int(study_columns.max()) + 1
    cropped_classes = class_raster[row_min:row_max, column_min:column_max]
    cropped_study = study_mask[row_min:row_max, column_min:column_max] == 1

    map_width = 2050
    map_height = int(round(map_width * cropped_classes.shape[0] / cropped_classes.shape[1]))
    color_array = np.full(
        (*cropped_classes.shape, 3),
        NO_FLOOD_COLOR,
        dtype=np.uint8,
    )
    for class_name, code in class_code.items():
        color_array[cropped_classes == code] = CLASS_COLORS[class_name]
    map_image = Image.fromarray(color_array, mode="RGB").resize(
        (map_width, map_height), Image.Resampling.NEAREST
    )
    study_image = Image.fromarray((cropped_study * 255).astype(np.uint8), mode="L").resize(
        (map_width, map_height), Image.Resampling.NEAREST
    )

    canvas_width = 2550
    canvas_height = max(2100, map_height + 320)
    result = Image.new("RGB", (canvas_width, canvas_height), "white")
    map_x, map_y = 100, 175
    result.paste(map_image, (map_x, map_y), study_image)
    draw = ImageDraw.Draw(result)

    scale_x = map_width / cropped_classes.shape[1]
    scale_y = map_height / cropped_classes.shape[0]
    grid_overlay = Image.new("RGBA", (map_width, map_height), (255, 255, 255, 0))
    grid_draw = ImageDraw.Draw(grid_overlay)
    first_column = ((column_min + 99) // 100) * 100
    first_row = ((row_min + 99) // 100) * 100
    for column in range(first_column, column_max + 1, 100):
        x = int(round((column - column_min) * scale_x))
        grid_draw.line((x, 0, x, map_height), fill=(255, 255, 255, 115), width=1)
    for row in range(first_row, row_max + 1, 100):
        y = int(round((row - row_min) * scale_y))
        grid_draw.line((0, y, map_width, y), fill=(255, 255, 255, 115), width=1)
    grid_overlay.putalpha(
        Image.composite(grid_overlay.getchannel("A"), Image.new("L", grid_overlay.size, 0), study_image)
    )
    result.paste(grid_overlay, (map_x, map_y), grid_overlay)

    study_binary = np.asarray(study_image) > 0
    edge = study_binary & (
        ~np.roll(study_binary, 1, axis=0)
        | ~np.roll(study_binary, -1, axis=0)
        | ~np.roll(study_binary, 1, axis=1)
        | ~np.roll(study_binary, -1, axis=1)
    )
    edge_image = Image.new("RGBA", (map_width, map_height), (0, 0, 0, 0))
    edge_pixels = np.asarray(edge_image).copy()
    edge_pixels[edge] = (35, 35, 35, 255)
    edge_image = Image.fromarray(edge_pixels, mode="RGBA")
    result.paste(edge_image, (map_x, map_y), edge_image)

    draw.text((100, 45), "横州市新增淹没强度分级（final v01）", fill=(20, 20, 20), font=font(52, True))
    draw.text(
        (100, 112),
        "1 km 评估网格；8 邻域连通域 ≥10 px；总面积仍按未过滤 25.9731 km² 报告",
        fill=(70, 70, 70),
        font=font(27),
    )

    legend_x = map_x + map_width + 65
    legend_y = map_y + 90
    draw.text((legend_x, legend_y - 65), "强度等级", fill=(30, 30, 30), font=font(31, True))
    legend_classes = (NO_FLOOD_CLASS, *CLASSES)
    legend_colors = {NO_FLOOD_CLASS: NO_FLOOD_COLOR, **CLASS_COLORS}
    for index, class_name in enumerate(legend_classes):
        y = legend_y + index * 92
        draw.rectangle(
            (legend_x, y, legend_x + 55, y + 55),
            fill=legend_colors[class_name],
            outline=(80, 80, 80),
            width=2,
        )
        draw.text((legend_x + 72, y + 7), class_name, fill=(30, 30, 30), font=font(29))

    draw.text(
        (legend_x, legend_y + 520),
        "断点",
        fill=(30, 30, 30),
        font=font(29, True),
    )
    for index, value in enumerate(BREAKS):
        draw.text(
            (legend_x, legend_y + 570 + index * 45),
            f"b{index + 1} = {value:.10f}",
            fill=(55, 55, 55),
            font=font(22),
        )
    draw.text(
        (legend_x, legend_y + 745),
        "投影：EPSG:32649",
        fill=(65, 65, 65),
        font=font(22),
    )
    draw.text(
        (legend_x, legend_y + 790),
        "像元：10 m × 10 m",
        fill=(65, 65, 65),
        font=font(22),
    )

    bar_km = 10
    bar_pixels = int(round((bar_km * 1000.0 / 10.0) * scale_x))
    bar_x = map_x + 80
    bar_y = map_y + map_height - 70
    draw.line((bar_x, bar_y, bar_x + bar_pixels, bar_y), fill=(20, 20, 20), width=8)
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
    for path in (MASK_PATH, PROBABILITY_PATH, UNCERTAINTY_PATH, STUDY_MASK_PATH, GRID_PATH):
        if not path.exists():
            raise FileNotFoundError(path)

    mask = np.asarray(Image.open(MASK_PATH), dtype=np.uint8)
    study_mask = np.asarray(Image.open(STUDY_MASK_PATH), dtype=np.uint8)
    if mask.shape != study_mask.shape:
        raise RuntimeError("flood mask and study mask dimensions differ")
    if int((mask == 1).sum()) != TOTAL_FLOOD_PIXELS:
        raise RuntimeError("unfiltered flood pixel total differs from final-v01 contract")

    filtered_mask, component_diagnostics = filter_connected_components(mask)
    if int(filtered_mask.sum()) != FILTERED_FLOOD_PIXELS:
        raise RuntimeError(
            f"CC filter returned {int(filtered_mask.sum())} pixels, "
            f"expected {FILTERED_FLOOD_PIXELS}"
        )

    grid_payload = json.loads(GRID_PATH.read_text(encoding="utf-8"))
    cells = list(grid_payload["cells"])
    grid_rows = grid_statistics(cells, study_mask, filtered_mask)
    summary_rows = build_summary_rows(grid_rows)

    class_counts = {row["class"]: int(row["n_cells"]) for row in summary_rows}
    expected_class_counts = {"一般": 514, "较强": 471, "强": 252, "极强": 277}
    if class_counts != expected_class_counts:
        raise RuntimeError(
            f"intensity class counts differ: {class_counts} != {expected_class_counts}"
        )
    no_flood_count = sum(
        int(row["filtered_flood_pixels"]) == 0 for row in grid_rows
    )
    if no_flood_count != 2176:
        raise RuntimeError(
            f"no-flood grid count differs: {no_flood_count} != 2176"
        )
    if sum(int(row["n_pixels"]) for row in summary_rows) != FILTERED_FLOOD_PIXELS:
        raise RuntimeError("intensity summary does not reconcile to filtered pixels")

    intensity_summary_path = (
        TABLE_DIR / "hengzhou_intensity_class_summary_final_v01.csv"
    )
    write_csv(
        intensity_summary_path,
        [
            "class",
            "n_cells",
            "n_pixels",
            "area_km2",
            "share_of_filtered",
            "share_of_total_flood",
        ],
        summary_rows,
    )

    assessment_fields = [
        "grid_id",
        "center_x",
        "center_y",
        "grid_area_km2",
        "flood_area_km2",
        "flood_ratio",
        "mean_flood_prob",
        "mean_uncertainty",
        "intensity_score",
        "intensity_class",
        "intensity_confidence",
        "flood_status",
        "intensity_display_class",
        "data_status",
        "version",
    ]
    public_grid_rows = [
        {field: row[field] for field in assessment_fields} for row in grid_rows
    ]
    assessment_path = TABLE_DIR / "assessment_grid_final_v01.csv"
    write_csv(assessment_path, assessment_fields, public_grid_rows)

    thresholds_path = TABLE_DIR / "intensity_thresholds_final_v01.json"
    write_json(
        thresholds_path,
        {
            "version": VERSION,
            "data_status": DATA_STATUS,
            "method": "jenks",
            "classes": list(CLASSES),
            "breaks": list(BREAKS),
            "no_flood_display_class": NO_FLOOD_CLASS,
            "no_flood_rule": "filtered_flood_pixels == 0",
            "compatibility_note": (
                "intensity_class retains the frozen four-class interface; "
                "use intensity_display_class or flood_status for maps and counts"
            ),
            "area_weight": 0.5,
            "ratio_weight": 0.5,
            "component_filter": {
                "connectivity": 8,
                "minimum_pixels": MIN_COMPONENT_PIXELS,
                "filtered_flood_pixels": FILTERED_FLOOD_PIXELS,
                "filtered_flood_area_km2": FILTERED_FLOOD_AREA_KM2,
            },
        },
    )

    metadata_path = TABLE_DIR / "assessment_metadata_final_v01.json"
    write_json(
        metadata_path,
        {
            "version": VERSION,
            "data_status": DATA_STATUS,
            "source_release": "hengzhou_final_v01.zip",
            "source_release_sha256": (
                "8fc579463452612e3b5c7e6e1e9d5bf541c49103b7e1418d25350c7d3a9af6e3"
            ),
            "local_source_note": (
                "Member A declared final rasters byte-identical to verified candidate-v01; "
                "the local run used those candidate TIFF bytes."
            ),
            "probability_sha256_prefix": "7e459ab8",
            "mask_sha256_prefix": "e4e8d8ef",
            "probability_local_sha256": sha256(PROBABILITY_PATH),
            "mask_local_sha256": sha256(MASK_PATH),
            "uncertainty_local_sha256": sha256(UNCERTAINTY_PATH),
            "flood_threshold": 0.36,
            "total_flood_pixels": TOTAL_FLOOD_PIXELS,
            "total_flood_area_km2": TOTAL_FLOOD_AREA_KM2,
            "intensity_filtered_pixels": FILTERED_FLOOD_PIXELS,
            "intensity_filtered_area_km2": FILTERED_FLOOD_AREA_KM2,
            "component_diagnostics": component_diagnostics,
            "intensity_breaks": list(BREAKS),
            "assessment_grid_cells": len(grid_rows),
            "flooded_grid_cells": len(grid_rows) - no_flood_count,
            "no_flood_grid_cells": no_flood_count,
            "display_class_field": "intensity_display_class",
            "assessment_grid_crs": "EPSG:32649",
        },
    )

    flood_summary_path = TABLE_DIR / "flood_summary_final_v01.json"
    write_json(
        flood_summary_path,
        {
            "version": VERSION,
            "data_status": DATA_STATUS,
            "study_area_km2": float((study_mask == 1).sum()) * PIXEL_AREA_KM2,
            "permanent_water_area_km2": 51.8594,
            "newly_inundated_pixels": TOTAL_FLOOD_PIXELS,
            "newly_inundated_area_km2": TOTAL_FLOOD_AREA_KM2,
            "intensity_filtered_pixels": FILTERED_FLOOD_PIXELS,
            "intensity_filtered_area_km2": FILTERED_FLOOD_AREA_KM2,
            "intensity_filter_retained_share": (
                FILTERED_FLOOD_PIXELS / TOTAL_FLOOD_PIXELS
            ),
            "note": (
                "新增淹没已扣除永久水体；总淹没面积报告未过滤值，"
                "强度分级使用8邻域CC不少于10像元的过滤值。"
            ),
        },
    )

    png_path = MAP_DIR / "hengzhou_intensity_map_final_v01.png"
    pdf_path = MAP_DIR / "hengzhou_intensity_map_final_v01.pdf"
    build_intensity_map(grid_rows, study_mask, png_path, pdf_path)

    top_grids = sorted(
        [row for row in grid_rows if int(row["filtered_flood_pixels"]) > 0],
        key=lambda row: (
            float(row["intensity_score"]),
            float(row["flood_area_km2"]),
        ),
        reverse=True,
    )[:20]
    write_json(
        TABLE_DIR / "hengzhou_intensity_spatial_notes_final_v01.json",
        {
            "version": VERSION,
            "top_20_grids": [
                {
                    "grid_id": row["grid_id"],
                    "center_x": row["center_x"],
                    "center_y": row["center_y"],
                    "flood_area_km2": row["flood_area_km2"],
                    "flood_ratio": row["flood_ratio"],
                    "intensity_score": row["intensity_score"],
                    "intensity_class": row["intensity_class"],
                }
                for row in top_grids
            ],
            "figure_caption": (
                "2176个无淹没网格以灰色单列；1514个有淹没网格中，"
                "较强至极强等级形成若干局地集聚区，应作为道路阻断与"
                "救援资源配置的优先核查区域。"
            ),
        },
    )

    print(
        json.dumps(
            {
                "intensity_summary": str(intensity_summary_path),
                "assessment_grid": str(assessment_path),
                "intensity_map_png": str(png_path),
                "intensity_map_pdf": str(pdf_path),
                "summary_rows": summary_rows,
                "component_diagnostics": component_diagnostics,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
