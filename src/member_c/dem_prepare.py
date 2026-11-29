"""Mosaic Copernicus GLO-30 tiles, clip Hengzhou, and calculate slope."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import shape
import tifffile


NODATA = -9999.0


def _polygons(geometry):
    if geometry.geom_type == "Polygon":
        yield geometry
    elif geometry.geom_type == "MultiPolygon":
        yield from geometry.geoms
    else:
        raise ValueError(f"Boundary must be polygonal, got {geometry.geom_type}")


def _geotiff_tags(west: float, north: float, resolution: float):
    # Geographic WGS 84, pixel-is-area, angular unit degree.
    keys = (
        1,
        1,
        0,
        4,
        1024,
        0,
        1,
        2,
        1025,
        0,
        1,
        1,
        2048,
        0,
        1,
        4326,
        2054,
        0,
        1,
        9102,
    )
    return [
        (33550, "d", 3, (resolution, resolution, 0.0), False),
        (33922, "d", 6, (0.0, 0.0, 0.0, west, north, 0.0), False),
        (34735, "H", len(keys), keys, False),
        (42113, "s", 0, str(int(NODATA)), False),
    ]


def _write_geotiff(
    path: Path,
    array: np.ndarray,
    *,
    west: float,
    north: float,
    resolution: float,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tifffile.imwrite(
        path,
        array.astype(np.float32),
        dtype=np.float32,
        photometric="minisblack",
        compression="deflate",
        tile=(256, 256),
        metadata=None,
        extratags=_geotiff_tags(west, north, resolution),
    )


def prepare_dem(
    input_dir: str | Path,
    boundary_path: str | Path,
    output_dem: str | Path,
    output_slope: str | Path,
) -> dict[str, object]:
    tiles = sorted(Path(input_dir).glob("Copernicus_DSM_COG_10_*_DEM.tif"))
    if not tiles:
        raise ValueError("No Copernicus GLO-30 tiles found")
    boundary_payload = json.loads(Path(boundary_path).read_text(encoding="utf-8"))
    boundary = shape(boundary_payload["features"][0]["geometry"])
    if not boundary.is_valid:
        boundary = boundary.buffer(0)
    min_x, min_y, max_x, max_y = boundary.bounds

    tile_records = []
    resolutions = []
    for path in tiles:
        with tifffile.TiffFile(path) as source:
            page = source.pages[0]
            scale = page.tags[33550].value
            tie = page.tags[33922].value
            resolution = float(scale[0])
            resolutions.append(resolution)
            tile_records.append(
                {
                    "path": path,
                    "west": float(tie[3]),
                    "north": float(tie[4]),
                    "width": int(page.imagewidth),
                    "height": int(page.imagelength),
                    "resolution": resolution,
                }
            )
    resolution = resolutions[0]
    if any(not math.isclose(value, resolution, abs_tol=1e-12) for value in resolutions):
        raise ValueError("DEM tiles use inconsistent resolutions")

    west = math.floor(min_x / resolution) * resolution
    east = math.ceil(max_x / resolution) * resolution
    south = math.floor(min_y / resolution) * resolution
    north = math.ceil(max_y / resolution) * resolution
    width = int(round((east - west) / resolution))
    height = int(round((north - south) / resolution))
    mosaic = np.full((height, width), NODATA, dtype=np.float32)

    for record in tile_records:
        tile_west = record["west"]
        tile_north = record["north"]
        tile_east = tile_west + record["width"] * resolution
        tile_south = tile_north - record["height"] * resolution
        intersection_west = max(west, tile_west)
        intersection_east = min(east, tile_east)
        intersection_south = max(south, tile_south)
        intersection_north = min(north, tile_north)
        if intersection_west >= intersection_east or intersection_south >= intersection_north:
            continue
        source_col0 = int(round((intersection_west - tile_west) / resolution))
        source_col1 = int(round((intersection_east - tile_west) / resolution))
        source_row0 = int(round((tile_north - intersection_north) / resolution))
        source_row1 = int(round((tile_north - intersection_south) / resolution))
        target_col0 = int(round((intersection_west - west) / resolution))
        target_col1 = int(round((intersection_east - west) / resolution))
        target_row0 = int(round((north - intersection_north) / resolution))
        target_row1 = int(round((north - intersection_south) / resolution))
        with Image.open(record["path"]) as image:
            tile = np.asarray(image, dtype=np.float32)
        mosaic[target_row0:target_row1, target_col0:target_col1] = tile[
            source_row0:source_row1, source_col0:source_col1
        ]

    mask_image = Image.new("1", (width, height), 0)
    drawer = ImageDraw.Draw(mask_image)
    for polygon in _polygons(boundary):
        exterior = [
            ((x - west) / resolution, (north - y) / resolution)
            for x, y in polygon.exterior.coords
        ]
        drawer.polygon(exterior, fill=1)
        for interior in polygon.interiors:
            hole = [
                ((x - west) / resolution, (north - y) / resolution)
                for x, y in interior.coords
            ]
            drawer.polygon(hole, fill=0)
    study_mask = np.asarray(mask_image, dtype=bool)
    if not study_mask.any():
        raise ValueError("Boundary rasterization produced no valid pixels")
    if np.any(mosaic[study_mask] == NODATA):
        raise ValueError("DEM tiles do not fully cover Hengzhou")

    latitude = (north + south) / 2.0
    dy_m = resolution * 111_132.0
    dx_m = resolution * 111_320.0 * math.cos(math.radians(latitude))
    gradient_y, gradient_x = np.gradient(mosaic.astype(np.float64), dy_m, dx_m)
    slope = np.degrees(np.arctan(np.hypot(gradient_x, gradient_y))).astype(np.float32)
    dem_clipped = np.where(study_mask, mosaic, NODATA).astype(np.float32)
    slope_clipped = np.where(study_mask, slope, NODATA).astype(np.float32)

    output_dem_path = Path(output_dem)
    output_slope_path = Path(output_slope)
    _write_geotiff(
        output_dem_path,
        dem_clipped,
        west=west,
        north=north,
        resolution=resolution,
    )
    _write_geotiff(
        output_slope_path,
        slope_clipped,
        west=west,
        north=north,
        resolution=resolution,
    )
    valid_dem = dem_clipped[study_mask]
    valid_slope = slope_clipped[study_mask]
    manifest: dict[str, object] = {
        "source_tiles": [str(path) for path in tiles],
        "boundary": str(boundary_path),
        "crs": "EPSG:4326",
        "resolution_degree": resolution,
        "width": width,
        "height": height,
        "bounds": [west, south, east, north],
        "valid_pixels": int(study_mask.sum()),
        "elevation_min_m": float(valid_dem.min()),
        "elevation_max_m": float(valid_dem.max()),
        "mean_slope_degree": float(valid_slope.mean()),
        "max_slope_degree": float(valid_slope.max()),
        "dem_output": str(output_dem_path),
        "slope_output": str(output_slope_path),
    }
    manifest_path = output_dem_path.with_name("hengzhou_dem_manifest.json")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--boundary", required=True)
    parser.add_argument("--output-dem", required=True)
    parser.add_argument("--output-slope", required=True)
    args = parser.parse_args()
    manifest = prepare_dem(
        args.input_dir,
        args.boundary,
        args.output_dem,
        args.output_slope,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
