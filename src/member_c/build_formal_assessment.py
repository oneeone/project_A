"""Build B's final assessment handoff without Rasterio or GeoPandas.

The authoritative B grid geometry is preserved by copying its GeoPackage and adding
the final hazard/intensity attributes through SQLite.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

import numpy as np
import pandas as pd
from PIL import Image
import tifffile

from src.member_b.area import probabilistic_flood_area, summarize_new_inundation_mask
from src.member_b.assessment import aggregate_assessment_grid


PUBLIC_COLUMNS = [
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
    "data_status",
]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _spatial_signature(path: Path) -> tuple:
    with tifffile.TiffFile(path) as source:
        page = source.pages[0]
        geokeys = tuple(page.tags[34735].value)
        epsg = None
        key_count = int(geokeys[3])
        for index in range(key_count):
            key, location, count, value = geokeys[4 + index * 4 : 8 + index * 4]
            if key in {2048, 3072} and location == 0 and count == 1:
                epsg = int(value)
                break
        return (
            int(page.imagewidth),
            int(page.imagelength),
            tuple(page.tags[33550].value),
            tuple(page.tags[33922].value),
            epsg,
        )


def _read_raster(path: Path) -> np.ndarray:
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(path) as image:
        return np.array(image)


def _write_gpkg_attributes(source: Path, destination: Path, table: pd.DataFrame) -> None:
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite final GeoPackage: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    connection = sqlite3.connect(destination)
    try:
        layer_row = connection.execute(
            "SELECT table_name FROM gpkg_contents WHERE data_type='features'"
        ).fetchone()
        if not layer_row:
            raise ValueError("Frozen GeoPackage contains no feature layer")
        layer = str(layer_row[0])
        existing = {
            row[1] for row in connection.execute(f'PRAGMA table_info("{layer}")')
        }
        field_types = {
            "flood_area_km2": "REAL",
            "flood_ratio": "REAL",
            "mean_flood_prob": "REAL",
            "mean_uncertainty": "REAL",
            "intensity_score": "REAL",
            "intensity_class": "TEXT",
            "intensity_confidence": "REAL",
            "data_status": "TEXT",
        }
        for field, sql_type in field_types.items():
            if field not in existing:
                connection.execute(
                    f'ALTER TABLE "{layer}" ADD COLUMN "{field}" {sql_type}'
                )
        update = (
            f'UPDATE "{layer}" SET flood_area_km2=?, flood_ratio=?, '
            "mean_flood_prob=?, mean_uncertainty=?, intensity_score=?, "
            "intensity_class=?, intensity_confidence=?, data_status=? WHERE grid_id=?"
        )
        rows = [
            (
                float(row.flood_area_km2),
                float(row.flood_ratio),
                float(row.mean_flood_prob),
                float(row.mean_uncertainty),
                float(row.intensity_score),
                str(row.intensity_class),
                float(row.intensity_confidence),
                str(row.data_status),
                str(row.grid_id),
            )
            for row in table.itertuples(index=False)
        ]
        connection.executemany(update, rows)
        connection.commit()
        matched = connection.execute(
            f'SELECT COUNT(*) FROM "{layer}" WHERE data_status="final"'
        ).fetchone()[0]
        if matched != len(table):
            raise RuntimeError(
                f"Only {matched} of {len(table)} final rows were written to GeoPackage"
            )
    finally:
        connection.close()


def build(
    probability_path: str | Path,
    mask_path: str | Path,
    uncertainty_path: str | Path,
    study_mask_path: str | Path,
    frozen_grid_json: str | Path,
    frozen_grid_gpkg: str | Path,
    output_dir: str | Path,
    *,
    version: str = "v01",
) -> dict[str, object]:
    paths = {
        "probability": Path(probability_path),
        "mask": Path(mask_path),
        "uncertainty": Path(uncertainty_path),
        "study_mask": Path(study_mask_path),
    }
    signatures = {_spatial_signature(path) for path in paths.values()}
    if len(signatures) != 1:
        raise ValueError("A rasters and B study mask do not share one spatial signature")

    probability = _read_raster(paths["probability"])
    mask = _read_raster(paths["mask"])
    uncertainty = _read_raster(paths["uncertainty"])
    study_mask = _read_raster(paths["study_mask"]) == 1
    if probability.dtype != np.float32 or uncertainty.dtype != np.float32:
        raise ValueError("Probability and uncertainty must be float32")
    if mask.dtype != np.uint8:
        raise ValueError("Flood mask must be uint8")
    valid = study_mask & (probability != -9999) & (uncertainty != -9999) & (mask != 255)
    if not valid.any():
        raise ValueError("No valid Hengzhou model pixels")
    if not np.isfinite(probability[valid]).all() or not np.isfinite(uncertainty[valid]).all():
        raise ValueError("A rasters contain NaN or Inf")
    if probability[valid].min() < 0 or probability[valid].max() > 1:
        raise ValueError("Probability values must be in [0, 1]")
    if uncertainty[valid].min() < 0:
        raise ValueError("Uncertainty values must be non-negative")
    if not set(np.unique(mask)).issubset({0, 1, 255}):
        raise ValueError("Mask values must be 0, 1, or 255")

    grid_payload = json.loads(Path(frozen_grid_json).read_text(encoding="utf-8"))
    grid_cells = sorted(grid_payload["cells"], key=lambda cell: int(cell["sequence"]))
    expected_ids = [f"G{index:06d}" for index in range(1, len(grid_cells) + 1)]
    if [str(cell["grid_id"]) for cell in grid_cells] != expected_ids:
        raise ValueError("Frozen grid IDs are not continuous G000001 identifiers")

    result = aggregate_assessment_grid(
        probability,
        mask,
        uncertainty,
        pixel_size_m=10.0,
        grid_size_m=1000.0,
        transform=(10.0, 0.0, 273290.0, 0.0, -10.0, 2559770.0),
        valid_mask=study_mask,
        grid_cells=grid_cells,
        data_status="final",
    )
    public = result.table[PUBLIC_COLUMNS].copy()
    if public["grid_id"].tolist() != expected_ids:
        raise RuntimeError("Final assessment IDs differ from the frozen grid")

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    prefix = f"assessment_grid_final_{version}"
    csv_path = output / f"{prefix}.csv"
    gpkg_path = output / f"{prefix}.gpkg"
    if csv_path.exists():
        raise FileExistsError(f"Refusing to overwrite final CSV: {csv_path}")
    public.to_csv(csv_path, index=False, encoding="utf-8-sig")
    _write_gpkg_attributes(Path(frozen_grid_gpkg), gpkg_path, public)

    summary = summarize_new_inundation_mask(
        mask,
        100.0,
        study_mask=study_mask,
    )
    expected_area = probabilistic_flood_area(
        probability,
        100.0,
        uncertainty=uncertainty,
        valid_mask=valid,
    )
    (output / f"intensity_thresholds_final_{version}.json").write_text(
        json.dumps(result.thresholds.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output / f"flood_summary_final_{version}.json").write_text(
        json.dumps(
            {**summary, "probabilistic_area": expected_area.to_dict()},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    metadata: dict[str, object] = {
        "data_status": "final",
        "version": version,
        "crs": "EPSG:32649",
        "pixel_size_m": 10.0,
        "assessment_grid_size_m": 1000.0,
        "grid_count": len(public),
        "grid_id_start": public.iloc[0]["grid_id"],
        "grid_id_end": public.iloc[-1]["grid_id"],
        "inputs": {name: str(path) for name, path in paths.items()},
        "input_sha256": {name: _sha256(path) for name, path in paths.items()},
        "frozen_grid_json": str(frozen_grid_json),
        "frozen_grid_gpkg": str(frozen_grid_gpkg),
        "outputs": {"csv": str(csv_path), "gpkg": str(gpkg_path)},
    }
    (output / f"assessment_metadata_final_{version}.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    del probability, mask, uncertainty, study_mask
    gc.collect()
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probability", required=True)
    parser.add_argument("--mask", required=True)
    parser.add_argument("--uncertainty", required=True)
    parser.add_argument("--study-mask", required=True)
    parser.add_argument("--grid-json", required=True)
    parser.add_argument("--grid-gpkg", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--version", default="v01")
    args = parser.parse_args()
    metadata = build(
        args.probability,
        args.mask,
        args.uncertainty,
        args.study_mask,
        args.grid_json,
        args.grid_gpkg,
        args.output_dir,
        version=args.version,
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
