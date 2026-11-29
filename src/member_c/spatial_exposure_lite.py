"""Build the formal exposure grid without GeoPandas or Rasterio.

The module joins the frozen 1 km grid and flood assessment with WorldPop,
OSM buildings/roads/facilities, and the prepared slope raster.  All spatial
measurements are carried out in EPSG:32649.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from pyproj import Transformer
from shapely.geometry import box, shape
from shapely.ops import transform
import tifffile


NODATA = -9999.0


def _load_grid(path: str | Path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    cells = payload["cells"]
    grid_size = float(payload["grid_size_m"])
    origin_x, origin_y = (float(value) for value in payload["origin_m"])
    row_values = np.array([int(cell["row_start"]) // int(cell["row_stop"] - cell["row_start"]) for cell in cells])
    column_values = np.array(
        [int(cell["column_start"]) // int(cell["column_stop"] - cell["column_start"]) for cell in cells]
    )
    lookup = np.full((int(row_values.max()) + 1, int(column_values.max()) + 1), -1, dtype=np.int32)
    lookup[row_values, column_values] = np.arange(len(cells), dtype=np.int32)
    return payload, cells, grid_size, origin_x, origin_y, lookup


def _grid_position(x: float, y: float, grid_size: float, origin_x: float, origin_y: float, lookup: np.ndarray) -> int:
    column = math.floor((x - origin_x) / grid_size)
    row = math.floor((origin_y - y) / grid_size)
    if row < 0 or column < 0 or row >= lookup.shape[0] or column >= lookup.shape[1]:
        return -1
    return int(lookup[row, column])


def _features(path: str | Path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return payload.get("features", [])


def _aggregate_osm(
    buildings_path: str | Path,
    roads_path: str | Path,
    facilities_path: str | Path,
    cell_count: int,
    grid_size: float,
    origin_x: float,
    origin_y: float,
    lookup: np.ndarray,
):
    projector = Transformer.from_crs("EPSG:4326", "EPSG:32649", always_xy=True)
    counts = np.zeros(cell_count, dtype=np.int64)
    areas = np.zeros(cell_count, dtype=np.float64)
    road_lengths = np.zeros(cell_count, dtype=np.float64)
    facility_counts = np.zeros(cell_count, dtype=np.int64)

    for feature in _features(buildings_path):
        geometry = feature.get("geometry")
        if not geometry:
            continue
        projected = transform(projector.transform, shape(geometry))
        if projected.is_empty:
            continue
        point = projected.representative_point()
        position = _grid_position(point.x, point.y, grid_size, origin_x, origin_y, lookup)
        if position >= 0:
            counts[position] += 1
            areas[position] += max(float(projected.area), 0.0) / 1_000_000.0

    for feature in _features(facilities_path):
        geometry = feature.get("geometry")
        if not geometry:
            continue
        projected = transform(projector.transform, shape(geometry))
        if projected.is_empty:
            continue
        point = projected if projected.geom_type == "Point" else projected.representative_point()
        position = _grid_position(point.x, point.y, grid_size, origin_x, origin_y, lookup)
        if position >= 0:
            facility_counts[position] += 1

    for feature in _features(roads_path):
        geometry = feature.get("geometry")
        if not geometry:
            continue
        projected = transform(projector.transform, shape(geometry))
        if projected.is_empty:
            continue
        min_x, min_y, max_x, max_y = projected.bounds
        first_column = max(0, math.floor((min_x - origin_x) / grid_size))
        last_column = min(lookup.shape[1] - 1, math.floor((max_x - origin_x) / grid_size))
        first_row = max(0, math.floor((origin_y - max_y) / grid_size))
        last_row = min(lookup.shape[0] - 1, math.floor((origin_y - min_y) / grid_size))
        for row in range(first_row, last_row + 1):
            cell_north = origin_y - row * grid_size
            for column in range(first_column, last_column + 1):
                position = int(lookup[row, column])
                if position < 0:
                    continue
                cell_west = origin_x + column * grid_size
                clipped = projected.intersection(
                    box(cell_west, cell_north - grid_size, cell_west + grid_size, cell_north)
                )
                if not clipped.is_empty:
                    road_lengths[position] += max(float(clipped.length), 0.0) / 1000.0
    return counts, areas, road_lengths, facility_counts


def _aggregate_slope(
    slope_path: str | Path,
    cell_count: int,
    grid_size: float,
    origin_x: float,
    origin_y: float,
    lookup: np.ndarray,
):
    with tifffile.TiffFile(slope_path) as source:
        page = source.pages[0]
        slope = page.asarray().astype(np.float64)
        scale = page.tags[33550].value
        tie = page.tags[33922].value
    resolution_x, resolution_y = float(scale[0]), float(scale[1])
    west, north = float(tie[3]), float(tie[4])
    projector = Transformer.from_crs("EPSG:4326", "EPSG:32649", always_xy=True)
    sums = np.zeros(cell_count, dtype=np.float64)
    counts = np.zeros(cell_count, dtype=np.int64)

    # Work in strips to keep the coordinate arrays small.
    for row_start in range(0, slope.shape[0], 128):
        row_stop = min(row_start + 128, slope.shape[0])
        values = slope[row_start:row_stop]
        valid = np.isfinite(values) & (values != NODATA) & (values >= 0.0)
        if not valid.any():
            continue
        local_rows, columns = np.nonzero(valid)
        raster_rows = local_rows + row_start
        longitude = west + (columns + 0.5) * resolution_x
        latitude = north - (raster_rows + 0.5) * resolution_y
        x, y = projector.transform(longitude, latitude)
        grid_columns = np.floor((x - origin_x) / grid_size).astype(np.int64)
        grid_rows = np.floor((origin_y - y) / grid_size).astype(np.int64)
        inside = (
            (grid_rows >= 0)
            & (grid_rows < lookup.shape[0])
            & (grid_columns >= 0)
            & (grid_columns < lookup.shape[1])
        )
        if not inside.any():
            continue
        positions = lookup[grid_rows[inside], grid_columns[inside]]
        present = positions >= 0
        positions = positions[present]
        selected_values = values[local_rows[inside], columns[inside]][present]
        sums += np.bincount(positions, weights=selected_values, minlength=cell_count)
        counts += np.bincount(positions, minlength=cell_count)
    means = np.divide(sums, counts, out=np.zeros_like(sums), where=counts > 0)
    return means, counts


def build_exposure(
    assessment_csv: str | Path,
    grid_json: str | Path,
    population_csv: str | Path,
    buildings_path: str | Path,
    roads_path: str | Path,
    facilities_path: str | Path,
    slope_path: str | Path,
) -> tuple[pd.DataFrame, dict[str, object]]:
    _, cells, grid_size, origin_x, origin_y, lookup = _load_grid(grid_json)
    assessment = pd.read_csv(assessment_csv)
    population = pd.read_csv(population_csv)
    if len(assessment) != len(cells) or assessment["grid_id"].duplicated().any():
        raise ValueError("Assessment grid does not match the frozen grid contract")
    result = assessment.merge(population, on="grid_id", how="left", validate="one_to_one")
    cell_count = len(cells)

    buildings, building_area, roads, facilities = _aggregate_osm(
        buildings_path,
        roads_path,
        facilities_path,
        cell_count,
        grid_size,
        origin_x,
        origin_y,
        lookup,
    )
    mean_slope, slope_pixels = _aggregate_slope(
        slope_path, cell_count, grid_size, origin_x, origin_y, lookup
    )
    result["total_population"] = pd.to_numeric(result["total_population"], errors="coerce").fillna(0.0)
    result["affected_population"] = pd.to_numeric(result["affected_population"], errors="coerce").fillna(0.0)
    result["total_buildings"] = buildings
    result["building_area_km2"] = building_area
    result["total_road_km"] = roads
    result["total_facilities"] = facilities
    result["mean_slope_degree"] = mean_slope
    probability = result["mean_flood_prob"].clip(0.0, 1.0)
    result["affected_buildings"] = result["total_buildings"] * probability
    result["flooded_road_km"] = result["total_road_km"] * probability
    result["affected_facilities"] = result["total_facilities"] * probability
    result["road_density_km_per_km2"] = result["total_road_km"] / result["grid_area_km2"].clip(lower=1e-9)

    summary: dict[str, object] = {
        "grid_count": int(len(result)),
        "total_population": float(result["total_population"].sum()),
        "affected_population": float(result["affected_population"].sum()),
        "osm_buildings": int(result["total_buildings"].sum()),
        "osm_building_area_km2": float(result["building_area_km2"].sum()),
        "osm_road_km": float(result["total_road_km"].sum()),
        "osm_facilities": int(result["total_facilities"].sum()),
        "slope_pixels_assigned": int(slope_pixels.sum()),
        "mean_grid_slope_degree": float(result.loc[slope_pixels > 0, "mean_slope_degree"].mean()),
        "crs": "EPSG:32649",
        "exposure_note": "Affected population uses pixel-level probability; other affected assets use grid mean probability.",
    }
    return result, summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assessment", required=True)
    parser.add_argument("--grid-json", required=True)
    parser.add_argument("--population", required=True)
    parser.add_argument("--buildings", required=True)
    parser.add_argument("--roads", required=True)
    parser.add_argument("--facilities", required=True)
    parser.add_argument("--slope", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()
    result, summary = build_exposure(
        args.assessment,
        args.grid_json,
        args.population,
        args.buildings,
        args.roads,
        args.facilities,
        args.slope,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(output, index=False)
    Path(args.summary).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
