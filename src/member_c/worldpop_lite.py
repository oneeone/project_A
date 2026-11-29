"""Memory-efficient WorldPop aggregation without Rasterio or GeoPandas."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image
from pyproj import Transformer
from scipy.ndimage import map_coordinates
from shapely import contains_xy
from shapely.geometry import shape
import tifffile


def _decode_tiff_lzw(data: bytes) -> bytes:
    """Decode TIFF LZW (MSB first, EarlyChange=1)."""

    bit_position = 0
    output = bytearray()
    code_width = 9
    next_code = 258
    previous = None
    table: list[bytes | None] = [bytes([value]) for value in range(256)] + [None, None]
    bit_count = len(data) * 8
    while bit_position + code_width <= bit_count:
        code = 0
        for _ in range(code_width):
            code = (code << 1) | (
                (data[bit_position >> 3] >> (7 - (bit_position & 7))) & 1
            )
            bit_position += 1
        if code == 256:
            table = [bytes([value]) for value in range(256)] + [None, None]
            code_width = 9
            next_code = 258
            previous = None
            continue
        if code == 257:
            break
        if code < len(table) and table[code] is not None:
            entry = table[code]
        elif code == next_code and previous is not None:
            entry = previous + previous[:1]
        else:
            raise ValueError(
                f"Invalid TIFF LZW code {code} at dictionary index {next_code}"
            )
        output.extend(entry)
        if previous is not None and next_code < 4096:
            if len(table) <= next_code:
                table.extend([None] * (next_code - len(table) + 1))
            table[next_code] = previous + entry[:1]
            next_code += 1
            if next_code == (1 << code_width) - 1 and code_width < 12:
                code_width += 1
        previous = entry
    return bytes(output)


def _read_worldpop_window(
    path: Path,
    row_start: int,
    row_stop: int,
    column_start: int,
    column_stop: int,
) -> tuple[np.ndarray, dict[str, float | int]]:
    with tifffile.TiffFile(path) as source:
        page = source.pages[0]
        if int(page.tags[259].value) != 5:
            raise ValueError("WorldPop fallback currently expects TIFF LZW compression")
        if int(page.tags[317].value) != 2:
            raise ValueError("WorldPop fallback expects horizontal predictor 2")
        tile_width = int(page.tilewidth)
        tile_height = int(page.tilelength)
        raster_width = int(page.imagewidth)
        raster_height = int(page.imagelength)
        tiles_per_row = math.ceil(raster_width / tile_width)
        offsets = page.dataoffsets
        byte_counts = page.databytecounts
        byte_order = "<" if source.byteorder == "<" else ">"
        scale = page.tags[33550].value
        tie = page.tags[33922].value
        metadata: dict[str, float | int] = {
            "width": raster_width,
            "height": raster_height,
            "tile_width": tile_width,
            "tile_height": tile_height,
            "resolution": float(scale[0]),
            "west": float(tie[3]),
            "north": float(tie[4]),
            "nodata": float(page.tags[42113].value),
        }
    result = np.full(
        (row_stop - row_start, column_stop - column_start),
        float(metadata["nodata"]),
        dtype=np.float32,
    )
    first_tile_row = row_start // tile_height
    last_tile_row = (row_stop - 1) // tile_height
    first_tile_column = column_start // tile_width
    last_tile_column = (column_stop - 1) // tile_width
    with path.open("rb") as handle:
        for tile_row in range(first_tile_row, last_tile_row + 1):
            for tile_column in range(first_tile_column, last_tile_column + 1):
                tile_index = tile_row * tiles_per_row + tile_column
                handle.seek(int(offsets[tile_index]))
                compressed = handle.read(int(byte_counts[tile_index]))
                raw = _decode_tiff_lzw(compressed)
                expected_bytes = tile_width * tile_height * 4
                if len(raw) != expected_bytes:
                    raise ValueError(
                        f"Decoded tile {tile_index} has {len(raw)} bytes, "
                        f"expected {expected_bytes}"
                    )
                differences = np.frombuffer(
                    raw, dtype=f"{byte_order}u4"
                ).reshape(tile_height, tile_width)
                tile = np.cumsum(
                    differences, axis=1, dtype=np.uint32
                ).view(f"{byte_order}f4")
                global_row0 = tile_row * tile_height
                global_col0 = tile_column * tile_width
                overlap_row0 = max(row_start, global_row0)
                overlap_row1 = min(row_stop, global_row0 + tile_height)
                overlap_col0 = max(column_start, global_col0)
                overlap_col1 = min(column_stop, global_col0 + tile_width)
                result[
                    overlap_row0 - row_start : overlap_row1 - row_start,
                    overlap_col0 - column_start : overlap_col1 - column_start,
                ] = tile[
                    overlap_row0 - global_row0 : overlap_row1 - global_row0,
                    overlap_col0 - global_col0 : overlap_col1 - global_col0,
                ]
    return result, metadata


def aggregate_population_lite(
    worldpop_path: str | Path,
    probability_path: str | Path,
    boundary_path: str | Path,
    frozen_grid_json: str | Path,
    output_csv: str | Path,
    output_summary: str | Path,
) -> pd.DataFrame:
    worldpop = Path(worldpop_path)
    boundary_payload = json.loads(Path(boundary_path).read_text(encoding="utf-8"))
    boundary = shape(boundary_payload["features"][0]["geometry"])
    if not boundary.is_valid:
        boundary = boundary.buffer(0)
    min_lon, min_lat, max_lon, max_lat = boundary.bounds

    with tifffile.TiffFile(worldpop) as source:
        page = source.pages[0]
        resolution = float(page.tags[33550].value[0])
        west = float(page.tags[33922].value[3])
        north = float(page.tags[33922].value[4])
        raster_width = int(page.imagewidth)
        raster_height = int(page.imagelength)
    column_start = max(int(math.floor((min_lon - west) / resolution)), 0)
    column_stop = min(int(math.ceil((max_lon - west) / resolution)), raster_width)
    row_start = max(int(math.floor((north - max_lat) / resolution)), 0)
    row_stop = min(int(math.ceil((north - min_lat) / resolution)), raster_height)
    population, metadata = _read_worldpop_window(
        worldpop, row_start, row_stop, column_start, column_stop
    )

    rows = np.arange(row_start, row_stop)
    columns = np.arange(column_start, column_stop)
    lon = west + (columns + 0.5) * resolution
    lat = north - (rows + 0.5) * resolution
    longitude, latitude = np.meshgrid(lon, lat)
    inside = contains_xy(boundary, longitude, latitude)
    nodata = float(metadata["nodata"])
    valid_population = (
        inside
        & np.isfinite(population)
        & (population != nodata)
        & (population >= 0)
    )

    transformer = Transformer.from_crs("EPSG:4326", "EPSG:32649", always_xy=True)
    x, y = transformer.transform(longitude, latitude)
    with tifffile.TiffFile(probability_path) as source:
        page = source.pages[0]
        probability_west = float(page.tags[33922].value[3])
        probability_north = float(page.tags[33922].value[4])
        probability_resolution = float(page.tags[33550].value[0])
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(probability_path) as image:
        probability = np.array(image, dtype=np.float32)
    probability_rows = (probability_north - y) / probability_resolution - 0.5
    probability_columns = (x - probability_west) / probability_resolution - 0.5
    sampled_probability = map_coordinates(
        probability,
        [probability_rows, probability_columns],
        order=1,
        mode="constant",
        cval=np.nan,
        prefilter=False,
    )
    valid = (
        valid_population
        & np.isfinite(sampled_probability)
        & (sampled_probability >= 0)
        & (sampled_probability <= 1)
    )

    grid_payload = json.loads(Path(frozen_grid_json).read_text(encoding="utf-8"))
    cells = sorted(grid_payload["cells"], key=lambda cell: int(cell["sequence"]))
    lookup = {
        (int(cell["row_start"]) // 100, int(cell["column_start"]) // 100): index
        for index, cell in enumerate(cells)
    }
    total = np.zeros(len(cells), dtype=np.float64)
    affected = np.zeros(len(cells), dtype=np.float64)
    grid_rows = np.floor((2559770.0 - y) / 1000.0).astype(int)
    grid_columns = np.floor((x - 273290.0) / 1000.0).astype(int)
    valid_positions = np.argwhere(valid)
    for row_index, column_index in valid_positions:
        target = lookup.get(
            (int(grid_rows[row_index, column_index]), int(grid_columns[row_index, column_index]))
        )
        if target is None:
            continue
        people = float(population[row_index, column_index])
        total[target] += people
        affected[target] += people * float(sampled_probability[row_index, column_index])

    frame = pd.DataFrame(
        {
            "grid_id": [str(cell["grid_id"]) for cell in cells],
            "total_population": total,
            "affected_population": affected,
        }
    )
    output_csv_path = Path(output_csv)
    output_csv_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(output_csv_path, index=False, encoding="utf-8-sig")
    summary = {
        "source": str(worldpop),
        "source_year": 2025,
        "source_resolution_degree": resolution,
        "window": {
            "row_start": row_start,
            "row_stop": row_stop,
            "column_start": column_start,
            "column_stop": column_stop,
        },
        "population_pixels_inside_boundary": int(valid_population.sum()),
        "population_pixels_with_probability": int(valid.sum()),
        "grid_count": len(frame),
        "total_population": float(total.sum()),
        "affected_population": float(affected.sum()),
        "affected_population_ratio": float(affected.sum() / max(total.sum(), 1e-12)),
        "probability_sampling": "bilinear at WorldPop pixel centers",
    }
    output_summary_path = Path(output_summary)
    output_summary_path.parent.mkdir(parents=True, exist_ok=True)
    output_summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return frame


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worldpop", required=True)
    parser.add_argument("--probability", required=True)
    parser.add_argument("--boundary", required=True)
    parser.add_argument("--grid-json", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()
    frame = aggregate_population_lite(
        args.worldpop,
        args.probability,
        args.boundary,
        args.grid_json,
        args.output,
        args.summary,
    )
    print(f"Wrote population exposure for {len(frame)} grids")


if __name__ == "__main__":
    main()
