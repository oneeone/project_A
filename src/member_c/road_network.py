"""Formal road-network travel-time builder with an optional OSMnx fast path."""

from __future__ import annotations

import argparse
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from src.member_c.utils import read_table, require_columns, write_table


def build_road_matrix(
    graphml: str | Path,
    grids: pd.DataFrame,
    sites: pd.DataFrame,
    *,
    point_crs: str,
) -> pd.DataFrame:
    ox = None
    try:
        import osmnx as ox
    except ImportError:
        pass

    require_columns(grids, ["grid_id", "center_x", "center_y"], "grids")
    require_columns(sites, ["site_id", "x", "y"], "sites")
    if ox is not None:
        graph = ox.load_graphml(graphml)
    else:
        graph = nx.read_graphml(graphml)
    graph_crs = str(graph.graph.get("crs", ""))
    if graph_crs.lower() != point_crs.lower():
        if ox is None:
            raise ValueError(
                f"Graph CRS {graph_crs!r} differs from point CRS {point_crs!r}; "
                "install OSMnx to reproject it or rebuild the graph in the point CRS"
            )
        graph = ox.project_graph(graph, to_crs=point_crs)
    if not all("travel_time" in data for _, _, data in graph.edges(data=True)):
        if ox is None:
            raise ValueError("Graph edges require numeric travel_time attributes")
        graph = ox.routing.add_edge_speeds(graph)
        graph = ox.routing.add_edge_travel_times(graph)

    for _, _, data in graph.edges(data=True):
        data["travel_time"] = float(data["travel_time"])

    if ox is not None:
        grid_nodes = ox.distance.nearest_nodes(
            graph,
            grids["center_x"].to_numpy(float),
            grids["center_y"].to_numpy(float),
        )
        site_nodes = ox.distance.nearest_nodes(
            graph,
            sites["x"].to_numpy(float),
            sites["y"].to_numpy(float),
        )
        matrix_source = "osm_shortest_path"
    else:
        node_ids = list(graph.nodes)
        coordinates = np.array(
            [
                [float(graph.nodes[node]["x"]), float(graph.nodes[node]["y"])]
                for node in node_ids
            ],
            dtype=float,
        )
        if len(coordinates) == 0 or not np.isfinite(coordinates).all():
            raise ValueError("Graph requires finite numeric x/y node coordinates")
        tree = cKDTree(coordinates)
        _, grid_indices = tree.query(grids[["center_x", "center_y"]].to_numpy(float))
        _, site_indices = tree.query(sites[["x", "y"]].to_numpy(float))
        grid_nodes = [node_ids[int(index)] for index in np.atleast_1d(grid_indices)]
        site_nodes = [node_ids[int(index)] for index in np.atleast_1d(site_indices)]
        matrix_source = "networkx_graphml_shortest_path"

    rows = []
    reverse_graph = graph.reverse(copy=False) if graph.is_directed() else graph
    grid_pairs = list(zip(grids["grid_id"].astype(str), grid_nodes))
    for site_id, target in zip(sites["site_id"].astype(str), site_nodes):
        # Reverse-graph distances from a site equal forward distances from grids to it.
        lengths = nx.single_source_dijkstra_path_length(
            reverse_graph, target, weight="travel_time"
        )
        for grid_id, source in grid_pairs:
            seconds = lengths.get(source)
            rows.append(
                {
                    "grid_id": grid_id,
                    "site_id": site_id,
                    "travel_time_min": float(seconds / 60.0) if seconds is not None else 0.0,
                    "reachable": seconds is not None,
                    "matrix_source": matrix_source,
                }
            )
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graphml", required=True)
    parser.add_argument("--grids", required=True)
    parser.add_argument("--sites", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--point-crs",
        required=True,
        help="CRS used by grid center_x/center_y and site x/y, e.g. EPSG:32649",
    )
    args = parser.parse_args()
    matrix = build_road_matrix(
        args.graphml,
        read_table(args.grids),
        read_table(args.sites),
        point_crs=args.point_crs,
    )
    write_table(matrix, args.output)
    print(f"Wrote {len(matrix)} road travel-time pairs to {args.output}")


if __name__ == "__main__":
    main()
