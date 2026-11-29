"""Prepare formal rescue-site candidates without GeoPandas or Rasterio."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
from pyproj import Transformer
from scipy.ndimage import map_coordinates
from scipy.spatial import cKDTree
import tifffile


def _sample_projected_tiff(path: str | Path, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    with tifffile.TiffFile(path) as source:
        page = source.pages[0]
        array = page.asarray().astype(np.float64)
        scale = page.tags[33550].value
        tie = page.tags[33922].value
        nodata = float(page.tags[42113].value) if 42113 in page.tags else -9999.0
    resolution_x, resolution_y = float(scale[0]), float(scale[1])
    west, north = float(tie[3]), float(tie[4])
    columns = (x - west) / resolution_x - 0.5
    rows = (north - y) / resolution_y - 0.5
    sampled = map_coordinates(
        array,
        np.vstack([rows, columns]),
        order=1,
        mode="constant",
        cval=np.nan,
        prefilter=False,
    )
    sampled[np.isclose(sampled, nodata)] = np.nan
    return sampled


def _sample_geographic_tiff(path: str | Path, longitude: np.ndarray, latitude: np.ndarray) -> np.ndarray:
    return _sample_projected_tiff(path, longitude, latitude)


def prepare_candidates(
    facilities_path: str | Path,
    probability_path: str | Path,
    uncertainty_path: str | Path,
    dem_path: str | Path,
    graphml_path: str | Path,
    *,
    default_capacity: float = 1000.0,
    road_connection_limit_m: float = 500.0,
) -> tuple[pd.DataFrame, dict[str, object]]:
    payload = json.loads(Path(facilities_path).read_text(encoding="utf-8"))
    records = []
    for index, feature in enumerate(payload.get("features", [])):
        geometry = feature.get("geometry") or {}
        if geometry.get("type") != "Point":
            continue
        longitude, latitude = geometry["coordinates"][:2]
        properties = feature.get("properties") or {}
        records.append(
            {
                "site_id": str(properties.get("site_id") or f"SITE_{index + 1:05d}"),
                "site_type": str(properties.get("site_type") or "public_facility"),
                "longitude": float(longitude),
                "latitude": float(latitude),
            }
        )
    result = pd.DataFrame(records)
    if result.empty:
        raise ValueError("No point facilities were found")

    projector = Transformer.from_crs("EPSG:4326", "EPSG:32649", always_xy=True)
    x, y = projector.transform(result["longitude"].to_numpy(), result["latitude"].to_numpy())
    result["x"] = x
    result["y"] = y
    result["flood_prob"] = _sample_projected_tiff(probability_path, x, y)
    result["uncertainty"] = _sample_projected_tiff(uncertainty_path, x, y)
    result["elevation_m"] = _sample_geographic_tiff(
        dem_path,
        result["longitude"].to_numpy(),
        result["latitude"].to_numpy(),
    )

    graph = nx.read_graphml(graphml_path)
    node_ids = list(graph.nodes)
    coordinates = np.array(
        [[float(graph.nodes[node]["x"]), float(graph.nodes[node]["y"])] for node in node_ids],
        dtype=np.float64,
    )
    distances, indices = cKDTree(coordinates).query(result[["x", "y"]].to_numpy(float))
    nearest_nodes = [node_ids[int(index)] for index in np.atleast_1d(indices)]
    if graph.is_directed():
        components = list(nx.weakly_connected_components(graph))
    else:
        components = list(nx.connected_components(graph))
    largest_component = max(components, key=len)
    result["nearest_road_node"] = nearest_nodes
    result["nearest_road_node_m"] = distances
    result["road_connected"] = [
        bool(distance <= road_connection_limit_m and node in largest_component)
        for distance, node in zip(distances, nearest_nodes)
    ]
    result["capacity"] = float(default_capacity)
    result = result.dropna(subset=["flood_prob", "uncertainty", "elevation_m"]).reset_index(drop=True)
    result["flood_prob"] = result["flood_prob"].clip(0.0, 1.0)
    result["uncertainty"] = result["uncertainty"].clip(lower=0.0)

    summary: dict[str, object] = {
        "candidate_count": int(len(result)),
        "road_connected_count": int(result["road_connected"].sum()),
        "road_connection_limit_m": float(road_connection_limit_m),
        "nearest_road_node_max_m": float(result["nearest_road_node_m"].max()),
        "flood_probability_min": float(result["flood_prob"].min()),
        "flood_probability_max": float(result["flood_prob"].max()),
        "uncertainty_min": float(result["uncertainty"].min()),
        "uncertainty_max": float(result["uncertainty"].max()),
        "elevation_min_m": float(result["elevation_m"].min()),
        "elevation_max_m": float(result["elevation_m"].max()),
        "point_crs": "EPSG:32649",
    }
    return result, summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--facilities", required=True)
    parser.add_argument("--probability", required=True)
    parser.add_argument("--uncertainty", required=True)
    parser.add_argument("--dem", required=True)
    parser.add_argument("--graphml", required=True)
    parser.add_argument("--default-capacity", type=float, default=1000.0)
    parser.add_argument("--road-connection-limit-m", type=float, default=500.0)
    parser.add_argument("--output", required=True)
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()
    result, summary = prepare_candidates(
        args.facilities,
        args.probability,
        args.uncertainty,
        args.dem,
        args.graphml,
        default_capacity=args.default_capacity,
        road_connection_limit_m=args.road_connection_limit_m,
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
