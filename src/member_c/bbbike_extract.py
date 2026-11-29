"""Convert a BBBike OSM GeoPackage into Member C's standard local layers.

This fallback intentionally uses sqlite3, Shapely, PyProj, and NetworkX only, so the
OSM handoff can be prepared even when GeoPandas/OSMnx are not installed.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sqlite3
import struct
from typing import Iterable

import networkx as nx
from pyproj import Transformer
from shapely import from_wkb
from shapely.geometry import LineString, mapping, shape


FACILITY_AMENITIES = {
    "hospital",
    "clinic",
    "school",
    "college",
    "university",
    "community_centre",
    "townhall",
    "fire_station",
    "police",
    "shelter",
    "kindergarten",
    "bus_station",
    "marketplace",
    "parking",
}
FACILITY_LEISURE = {"stadium", "sports_centre", "pitch", "park"}
FACILITY_EMERGENCY = {"assembly_point"}
DRIVE_HIGHWAYS = {
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
    "residential",
    "living_street",
    "unclassified",
    "service",
    "road",
}
DEFAULT_SPEED_KPH = {
    "motorway": 90.0,
    "motorway_link": 50.0,
    "trunk": 70.0,
    "trunk_link": 40.0,
    "primary": 60.0,
    "primary_link": 35.0,
    "secondary": 50.0,
    "secondary_link": 30.0,
    "tertiary": 40.0,
    "tertiary_link": 25.0,
    "residential": 30.0,
    "living_street": 15.0,
    "unclassified": 30.0,
    "service": 20.0,
    "road": 25.0,
}


def parse_other_tags(value: str | None) -> dict[str, str]:
    """Parse GDAL's PostgreSQL-hstore-like OSM other_tags field."""

    if not value:
        return {}
    return dict(re.findall(r'"([^"\\]+)"=>"([^"\\]*)"', value))


def decode_gpkg_geometry(blob: bytes | None):
    """Decode a GeoPackage geometry header and return a Shapely geometry."""

    if not blob or blob[:2] != b"GP":
        return None
    flags = blob[3]
    endian = "<" if flags & 1 else ">"
    envelope_code = (flags >> 1) & 0b111
    envelope_doubles = {0: 0, 1: 4, 2: 6, 3: 6, 4: 8}.get(envelope_code)
    if envelope_doubles is None:
        raise ValueError(f"Unsupported GeoPackage envelope code: {envelope_code}")
    # Validate that the SRS id can be decoded even though the source is known to be 4326.
    struct.unpack(f"{endian}i", blob[4:8])[0]
    header_size = 8 + envelope_doubles * 8
    return from_wkb(blob[header_size:])


def _iter_lines(geometry) -> Iterable[LineString]:
    if geometry is None or geometry.is_empty:
        return
    if geometry.geom_type == "LineString":
        yield geometry
    elif geometry.geom_type in {"MultiLineString", "GeometryCollection"}:
        for part in geometry.geoms:
            yield from _iter_lines(part)


def _write_geojson(path: Path, features: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"type": "FeatureCollection", "features": features},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )


def _feature(geometry, properties: dict) -> dict:
    return {
        "type": "Feature",
        "geometry": mapping(geometry),
        "properties": properties,
    }


def _speed_kph(highway: str, tags: dict[str, str]) -> float:
    maximum = tags.get("maxspeed", "")
    match = re.search(r"\d+(?:\.\d+)?", maximum)
    if match:
        value = float(match.group())
        if "mph" in maximum.lower():
            value *= 1.609344
        if 5.0 <= value <= 160.0:
            return value
    return DEFAULT_SPEED_KPH.get(highway, 25.0)


def _is_oneway(tags: dict[str, str]) -> bool:
    return tags.get("oneway", "").lower() in {"yes", "true", "1"}


def convert(
    gpkg_path: str | Path,
    boundary_path: str | Path,
    output_dir: str | Path,
    *,
    output_crs: str = "EPSG:32649",
) -> dict[str, object]:
    """Clip BBBike layers and write GeoJSON plus a routable projected GraphML."""

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    boundary_payload = json.loads(Path(boundary_path).read_text(encoding="utf-8"))
    boundary = shape(boundary_payload["features"][0]["geometry"])
    if not boundary.is_valid:
        boundary = boundary.buffer(0)
    transformer = Transformer.from_crs("EPSG:4326", output_crs, always_xy=True)

    connection = sqlite3.connect(Path(gpkg_path))
    buildings: list[dict] = []
    roads: list[dict] = []
    facilities: list[dict] = []
    road_records: list[tuple[object, str, dict[str, str], str]] = []
    seen_facilities: set[str] = set()
    try:
        for osm_id, building, geom_blob in connection.execute(
            "SELECT osm_id, building, geom FROM multipolygons "
            "WHERE building IS NOT NULL AND TRIM(building) <> ''"
        ):
            geometry = decode_gpkg_geometry(geom_blob)
            if geometry is None or not geometry.intersects(boundary):
                continue
            clipped = geometry.intersection(boundary)
            if clipped.is_empty:
                continue
            buildings.append(
                _feature(
                    clipped,
                    {"osm_id": str(osm_id), "building": str(building)},
                )
            )

        for osm_id, highway, other_tags, geom_blob in connection.execute(
            "SELECT osm_id, highway, other_tags, geom FROM lines "
            "WHERE highway IS NOT NULL AND TRIM(highway) <> ''"
        ):
            highway = str(highway)
            if highway not in DRIVE_HIGHWAYS:
                continue
            geometry = decode_gpkg_geometry(geom_blob)
            if geometry is None or not geometry.intersects(boundary):
                continue
            tags = parse_other_tags(other_tags)
            clipped = geometry.intersection(boundary)
            if clipped.is_empty:
                continue
            roads.append(
                _feature(
                    clipped,
                    {"osm_id": str(osm_id), "highway": highway},
                )
            )
            road_records.append((clipped, highway, tags, str(osm_id)))

        for layer, query in (
            (
                "point",
                "SELECT osm_id, other_tags, geom FROM points WHERE other_tags IS NOT NULL",
            ),
            (
                "area",
                "SELECT COALESCE(osm_id, osm_way_id), amenity, leisure, other_tags, geom "
                "FROM multipolygons",
            ),
        ):
            for row in connection.execute(query):
                if layer == "point":
                    osm_id, other_tags, geom_blob = row
                    amenity = leisure = None
                else:
                    osm_id, amenity, leisure, other_tags, geom_blob = row
                tags = parse_other_tags(other_tags)
                amenity = amenity or tags.get("amenity")
                leisure = leisure or tags.get("leisure")
                emergency = tags.get("emergency")
                if amenity in FACILITY_AMENITIES:
                    site_type = str(amenity)
                elif leisure in FACILITY_LEISURE:
                    site_type = str(leisure)
                elif emergency in FACILITY_EMERGENCY:
                    site_type = "emergency"
                else:
                    continue
                facility_id = f"OSM_{layer.upper()}_{osm_id}"
                if facility_id in seen_facilities:
                    continue
                geometry = decode_gpkg_geometry(geom_blob)
                if geometry is None or not geometry.intersects(boundary):
                    continue
                point = geometry if geometry.geom_type == "Point" else geometry.representative_point()
                if not boundary.covers(point):
                    continue
                facilities.append(
                    _feature(
                        point,
                        {
                            "site_id": facility_id,
                            "osm_id": str(osm_id),
                            "site_type": site_type,
                        },
                    )
                )
                seen_facilities.add(facility_id)
    finally:
        connection.close()

    graph = nx.MultiDiGraph()
    graph.graph.update(crs=output_crs, source="BBBike OpenStreetMap extract")
    node_ids: dict[tuple[float, float], str] = {}

    def node_for(lon: float, lat: float) -> str:
        x, y = transformer.transform(lon, lat)
        key = (round(float(x), 3), round(float(y), 3))
        if key not in node_ids:
            identifier = str(len(node_ids))
            node_ids[key] = identifier
            graph.add_node(identifier, x=key[0], y=key[1])
        return node_ids[key]

    for geometry, highway, tags, osm_id in road_records:
        speed = _speed_kph(highway, tags)
        oneway = _is_oneway(tags)
        for line in _iter_lines(geometry):
            coordinates = list(line.coords)
            for start, end in zip(coordinates, coordinates[1:]):
                start_id = node_for(float(start[0]), float(start[1]))
                end_id = node_for(float(end[0]), float(end[1]))
                if start_id == end_id:
                    continue
                x1, y1 = float(graph.nodes[start_id]["x"]), float(graph.nodes[start_id]["y"])
                x2, y2 = float(graph.nodes[end_id]["x"]), float(graph.nodes[end_id]["y"])
                length_m = math.hypot(x2 - x1, y2 - y1)
                if length_m <= 0:
                    continue
                travel_time = length_m / (speed * 1000.0 / 3600.0)
                attributes = {
                    "length": length_m,
                    "speed_kph": speed,
                    "travel_time": travel_time,
                    "highway": highway,
                    "osm_id": osm_id,
                }
                graph.add_edge(start_id, end_id, **attributes)
                if not oneway:
                    graph.add_edge(end_id, start_id, **attributes)

    _write_geojson(output / "osm_buildings.geojson", buildings)
    _write_geojson(output / "osm_roads.geojson", roads)
    _write_geojson(output / "osm_facilities.geojson", facilities)
    nx.write_graphml(graph, output / "osm_drive.graphml")
    manifest: dict[str, object] = {
        "source": str(Path(gpkg_path)),
        "boundary": str(Path(boundary_path)),
        "source_crs": "EPSG:4326",
        "graph_crs": output_crs,
        "buildings": len(buildings),
        "roads": len(roads),
        "facilities": len(facilities),
        "graph_nodes": graph.number_of_nodes(),
        "graph_edges": graph.number_of_edges(),
        "facility_types": {},
    }
    type_counts: dict[str, int] = {}
    for feature in facilities:
        site_type = str(feature["properties"]["site_type"])
        type_counts[site_type] = type_counts.get(site_type, 0) + 1
    manifest["facility_types"] = dict(sorted(type_counts.items()))
    (output / "osm_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="BBBike GeoPackage")
    parser.add_argument("--boundary", required=True, help="Hengzhou GeoJSON boundary")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--output-crs", default="EPSG:32649")
    args = parser.parse_args()
    manifest = convert(
        args.input,
        args.boundary,
        args.output_dir,
        output_crs=args.output_crs,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
