"""
Build the OSW sanitizer test datasets into tests/assets.

Each is a full six-file OSW dataset (edges, lines, nodes, points, polygons,
zones), plus the invalid inputs used by the "zip only" check:

    passed.zip                    clean dataset, no fixes applied
    failure.zip                   non-finite coordinates and property values
    missing_references.zip        dangling _u_id / _v_id / _w_id references
    unresolvable_references.zip   references the sanitizer cannot place
    precision_and_duplicates.zip  long coordinates and repeated node ids
    collapsible_nodes.zip         duplicate nodes that collapse into one
    misplaced_references.zip      references resolving to the wrong place
    rounding_modes.zip            coordinates where round and truncate differ
    null_and_nan_tags.zip         null / NaN tags and their look-alikes
    oversized_geometry.zip        line and ring past the vertex limit
    cleanup.zip                   clean dataset padded with files to strip
    not_a_zip.geojson             valid geojson, wrong container type
    corrupt.zip                   .zip extension, not a zip archive

Pass a target directory to write them elsewhere, which also keeps a readable
directory of source geojson files beside each zip.

Run:  python tests/dataset_builder.py [target_dir]
"""

import json
import math
import os
import shutil
import sys
import zipfile

DEFAULT_TARGET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
DATASET_FILES = (
    "edges.geojson",
    "lines.geojson",
    "nodes.geojson",
    "points.geojson",
    "polygons.geojson",
    "zones.geojson",
)


OSW_SCHEMA = "https://sidewalks.washington.edu/opensidewalks/0.3/schema.json"
OSW_SCHEMA_04 = "https://sidewalks.washington.edu/opensidewalks/0.4/schema.json"


def feature_collection(features):
    # $schema is required by the OSW 0.3 schema, so every dataset the builder
    # produces carries it and can be handed to the validator as-is.
    return {"$schema": OSW_SCHEMA, "type": "FeatureCollection", "features": features}


ZONE_RING_NODES = (
    ("zone-1-w1", [-122.3130011, 47.6564002]),
    ("zone-1-w2", [-122.3125013, 47.6564002]),
    ("zone-1-w3", [-122.3125013, 47.6566001]),
    ("zone-1-w4", [-122.3130011, 47.6566001]),
    ("zone-2-w1", [-122.3116004, 47.6574001]),
    ("zone-2-w2", [-122.3112002, 47.6574001]),
    ("zone-2-w3", [-122.3112002, 47.6576503]),
    ("zone-2-w4", [-122.3116004, 47.6576503]),
)


def feature(properties, geometry_type, coordinates):
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": {"type": geometry_type, "coordinates": coordinates},
    }


# --------------------------------------------------------------------------- #
# Passing dataset: coordinates already within 7 decimals, no null/NaN tags,
# no zero-length edges, no oversized geometries, only supported filenames.
# --------------------------------------------------------------------------- #

def passed_dataset():
    edges = feature_collection(
        [
            feature(
                {
                    "_id": "edge-1",
                    "_u_id": "node-1",
                    "_v_id": "node-2",
                    "highway": "footway",
                    "footway": "sidewalk",
                    "surface": "concrete",
                    "width": 1.8,
                },
                "LineString",
                [[-122.3128411, 47.6567214], [-122.3121904, 47.6567198]],
            ),
            feature(
                {
                    "_id": "edge-2",
                    "_u_id": "node-2",
                    "_v_id": "node-3",
                    "highway": "footway",
                    "footway": "crossing",
                    "crossing:markings": "dashes",
                    "width": 3.0,
                },
                "LineString",
                [[-122.3121904, 47.6567198], [-122.3121887, 47.6572461]],
            ),
            feature(
                {
                    "_id": "edge-3",
                    "_u_id": "node-3",
                    "_v_id": "node-4",
                    "highway": "footway",
                    "footway": "sidewalk",
                    "surface": "asphalt",
                    "incline": 0.021,
                },
                "LineString",
                [[-122.3121887, 47.6572461], [-122.3115312, 47.6572477]],
            ),
        ]
    )

    lines = feature_collection(
        [
            feature(
                {"_id": "line-1", "barrier": "fence"},
                "LineString",
                [[-122.3128522, 47.6568903], [-122.3115401, 47.6568931]],
            ),
            feature(
                {"_id": "line-2", "natural": "tree_row"},
                "LineString",
                [[-122.3121904, 47.6566012], [-122.3121899, 47.6566788]],
            ),
        ]
    )

    nodes = feature_collection(
        [
            feature({"_id": "node-1"}, "Point", [-122.3128411, 47.6567214]),
            feature(
                {"_id": "node-2", "barrier": "kerb", "kerb": "lowered", "tactile_paving": "yes"},
                "Point",
                [-122.3121904, 47.6567198],
            ),
            feature(
                {"_id": "node-3", "barrier": "kerb", "kerb": "flush", "tactile_paving": "yes"},
                "Point",
                [-122.3121887, 47.6572461],
            ),
            feature({"_id": "node-4"}, "Point", [-122.3115312, 47.6572477]),
        ]
        # Zones reference their ring vertices through _w_id, so every one of
        # those vertices needs a node for the dataset to stay clean.
        + [
            feature({"_id": node_id}, "Point", coordinates)
            for node_id, coordinates in ZONE_RING_NODES
        ]
    )

    points = feature_collection(
        [
            feature(
                {"_id": "point-1", "amenity": "bench"},
                "Point",
                [-122.3126104, 47.6568012],
            ),
            feature(
                {"_id": "point-2", "highway": "street_lamp"},
                "Point",
                [-122.3118773, 47.6571004],
            ),
            feature(
                {"_id": "point-3", "amenity": "waste_basket"},
                "Point",
                [-122.3117005, 47.656901],
            ),
        ]
    )

    polygons = feature_collection(
        [
            feature(
                {"_id": "polygon-1", "natural": "wood"},
                "Polygon",
                [
                    [
                        [-122.3127011, 47.6569902],
                        [-122.3124015, 47.6569902],
                        [-122.3124015, 47.6571411],
                        [-122.3127011, 47.6571411],
                        [-122.3127011, 47.6569902],
                    ]
                ],
            ),
            feature(
                {"_id": "polygon-2", "building": "shed", "name": "Transit Shelter"},
                "Polygon",
                [
                    [
                        [-122.3119512, 47.6566201],
                        [-122.3118004, 47.6566201],
                        [-122.3118004, 47.6566915],
                        [-122.3119512, 47.6566915],
                        [-122.3119512, 47.6566201],
                    ]
                ],
            ),
        ]
    )

    zones = feature_collection(
        [
            feature(
                {
                    "_id": "zone-1",
                    "_w_id": ["zone-1-w1", "zone-1-w2", "zone-1-w3", "zone-1-w4"],
                    "highway": "pedestrian",
                    "surface": "asphalt",
                },
                "Polygon",
                [
                    [
                        [-122.3130011, 47.6564002],
                        [-122.3125013, 47.6564002],
                        [-122.3125013, 47.6566001],
                        [-122.3130011, 47.6566001],
                        [-122.3130011, 47.6564002],
                    ]
                ],
            ),
            feature(
                {
                    "_id": "zone-2",
                    "_w_id": ["zone-2-w1", "zone-2-w2", "zone-2-w3", "zone-2-w4"],
                    "highway": "pedestrian",
                    "name": "Corner Green",
                },
                "Polygon",
                [
                    [
                        [-122.3116004, 47.6574001],
                        [-122.3112002, 47.6574001],
                        [-122.3112002, 47.6576503],
                        [-122.3116004, 47.6576503],
                        [-122.3116004, 47.6574001],
                    ]
                ],
            ),
        ]
    )

    return {
        "edges.geojson": edges,
        "lines.geojson": lines,
        "nodes.geojson": nodes,
        "points.geojson": points,
        "polygons.geojson": polygons,
        "zones.geojson": zones,
    }


# --------------------------------------------------------------------------- #
# Failing dataset: edges.geojson carries a non-finite (Infinity) coordinate,
# which cannot be sanitized into valid GeoJSON and aborts the run. The other
# files also carry unsanitizable values so the dataset stays a failure case if
# edges are ever reordered.
# --------------------------------------------------------------------------- #

def failure_dataset():
    edges = feature_collection(
        [
            feature(
                {
                    "_id": "edge-bad-1",
                    "_u_id": "node-1",
                    "_v_id": "node-2",
                    "highway": "footway",
                    "footway": "sidewalk",
                },
                "LineString",
                # Non-finite coordinate: DatasetValidationError.
                [[float("inf"), 47.6567214], [-122.3121904, 47.6567198]],
            ),
            feature(
                {
                    "_id": "edge-bad-2",
                    "_u_id": "node-2",
                    "_v_id": "node-3",
                    "highway": "footway",
                    # Non-finite property value: DatasetValidationError.
                    "width": float("inf"),
                },
                "LineString",
                [[-122.3121904, 47.6567198], [-122.3121887, 47.6572461]],
            ),
        ]
    )

    lines = feature_collection(
        [
            feature(
                {"_id": "line-bad-1", "barrier": "fence", "height": float("-inf")},
                "LineString",
                [[-122.3128522, 47.6568903], [-122.3115401, 47.6568931]],
            )
        ]
    )

    nodes = feature_collection(
        [
            feature({"_id": "node-1"}, "Point", [-122.3128411, 47.6567214]),
            feature(
                {"_id": "node-bad-2", "highway": "crossing"},
                "Point",
                [-122.3121904, float("inf")],
            ),
        ]
    )

    points = feature_collection(
        [
            feature(
                {"_id": "point-bad-1", "amenity": "bench", "height": float("inf")},
                "Point",
                [-122.3126104, 47.6568012],
            )
        ]
    )

    polygons = feature_collection(
        [
            feature(
                {"_id": "polygon-bad-1", "highway": "pedestrian"},
                "Polygon",
                [
                    [
                        [-122.3127011, 47.6569902],
                        [float("inf"), 47.6569902],
                        [-122.3124015, 47.6571411],
                        [-122.3127011, 47.6569902],
                    ]
                ],
            )
        ]
    )

    zones = feature_collection(
        [
            feature(
                {"_id": "zone-bad-1", "amenity": "parking", "capacity": float("inf")},
                "Polygon",
                [
                    [
                        [-122.3130011, 47.6564002],
                        [-122.3125013, 47.6564002],
                        [-122.3125013, 47.6566001],
                        [-122.3130011, 47.6564002],
                    ]
                ],
            )
        ]
    )

    return {
        "edges.geojson": edges,
        "lines.geojson": lines,
        "nodes.geojson": nodes,
        "points.geojson": points,
        "polygons.geojson": polygons,
        "zones.geojson": zones,
    }


def write_dataset(target_dir, dataset_name, files):
    dataset_dir = os.path.join(target_dir, dataset_name)
    os.makedirs(dataset_dir, exist_ok=True)
    for filename, payload in files.items():
        with open(os.path.join(dataset_dir, filename), "w", encoding="utf-8") as handle:
            # allow_nan=True emits the literal Infinity tokens the failure
            # dataset needs; the passing dataset has no non-finite values.
            json.dump(payload, handle, indent=2, allow_nan=True)

    zip_path = os.path.join(target_dir, f"{dataset_name}.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for filename in DATASET_FILES:
            # A dataset may leave files out; no single one is required.
            if filename in files:
                zip_file.write(os.path.join(dataset_dir, filename), filename)
    return zip_path


# --------------------------------------------------------------------------- #
# Reference topology: every _u_id / _v_id / _w_id must resolve to a node. The
# sanitizer creates a node with the referenced id at the coordinate the
# reference implies, so these datasets come out with more nodes than they went
# in with.
# --------------------------------------------------------------------------- #

def missing_references_dataset():
    files = passed_dataset()

    # edge-2 points at a node nobody declares; edge-3 loses both endpoints.
    files["edges.geojson"]["features"][1]["properties"]["_v_id"] = "node-3-missing"
    files["edges.geojson"]["features"][2]["properties"]["_u_id"] = "node-3-missing"
    files["edges.geojson"]["features"][2]["properties"]["_v_id"] = "node-4-missing"

    # zone-2 keeps its ring but none of its ring nodes exist.
    files["zones.geojson"]["features"][1]["properties"]["_w_id"] = [
        "zone-2-missing-1",
        "zone-2-missing-2",
        "zone-2-missing-3",
        "zone-2-missing-4",
    ]

    declared = {"zone-2-w1", "zone-2-w2", "zone-2-w3", "zone-2-w4", "node-3", "node-4"}
    files["nodes.geojson"]["features"] = [
        node
        for node in files["nodes.geojson"]["features"]
        if node["properties"]["_id"] not in declared
    ]
    return files


def unresolvable_references_dataset():
    files = passed_dataset()

    # Fewer _w_ids than ring vertices: which vertex a missing id belongs to is
    # unknowable, so the sanitizer logs it instead of inventing a coordinate.
    files["zones.geojson"]["features"][0]["properties"]["_w_id"] = [
        "zone-1-mismatch-1",
        "zone-1-mismatch-2",
    ]
    # An empty reference id cannot name a node either.
    files["edges.geojson"]["features"][0]["properties"]["_u_id"] = ""
    return files


def precision_and_duplicates_dataset():
    """
    Coordinates beyond the precision limit, plus node ids that repeat. After
    rounding, node-dup-a and node-dup-b become identical and collapse; the
    node-2 clash keeps the first node and re-ids the second.
    """
    files = passed_dataset()

    # Both endpoints round back onto their nodes, so this dataset exercises
    # rounding without also detaching the graph -- that is what
    # misplaced_references is for.
    files["edges.geojson"]["features"][0]["geometry"]["coordinates"] = [
        [-122.31284114999, 47.65672139999],
        [-122.31219044999, 47.65671984999],
    ]
    files["points.geojson"]["features"][0]["geometry"]["coordinates"] = [
        -122.312610449,
        47.656801239,
    ]

    files["nodes.geojson"]["features"].extend(
        [
            feature(
                {"_id": "node-dup", "barrier": "kerb", "kerb": "lowered"},
                "Point",
                [-122.3119, 47.6569],
            ),
            # Same id and tags, differing only past the precision limit.
            feature(
                {"_id": "node-dup", "barrier": "kerb", "kerb": "lowered"},
                "Point",
                [-122.31189999999, 47.65690000001],
            ),
            # Same id as an existing node, different tags: gets a new id.
            feature(
                {"_id": "node-2", "barrier": "kerb", "kerb": "raised"},
                "Point",
                [-122.3118, 47.6568],
            ),
            # Duplicate location under a distinct id: allowed, left alone.
            feature({"_id": "node-twin"}, "Point", [-122.3128411, 47.6567214]),
        ]
    )
    return files


def collapsible_nodes_dataset():
    """
    Nodes that describe the same place with the same tags, under different ids,
    plus references pointing at the ones that get collapsed away.
    """
    files = passed_dataset()

    # node-1-twin duplicates node-1 exactly (both untagged, same coordinates),
    # and edge-1 points at the twin rather than the original.
    files["nodes.geojson"]["features"].append(
        feature({"_id": "node-1-twin"}, "Point", [-122.3128411, 47.6567214])
    )
    files["edges.geojson"]["features"][0]["properties"]["_u_id"] = "node-1-twin"

    # zone-1-w1 gets a duplicate that zone-1 references through _w_id.
    files["nodes.geojson"]["features"].append(
        feature({"_id": "zone-1-w1-twin"}, "Point", [-122.3130011, 47.6564002])
    )
    files["zones.geojson"]["features"][0]["properties"]["_w_id"][0] = "zone-1-w1-twin"

    # Same place as node-2 but differently tagged, so it must survive.
    files["nodes.geojson"]["features"].append(
        feature(
            {"_id": "node-2-lookalike", "barrier": "kerb", "kerb": "raised"},
            "Point",
            [-122.3121904, 47.6567198],
        )
    )
    return files


def misplaced_references_dataset():
    """
    References that resolve but do not sit on the vertex they describe. The
    sanitizer leaves them alone — the reference is authoritative — and the
    verification pass reports them.
    """
    files = passed_dataset()

    # node-4 exists, so edge-3._v_id resolves, but the node is moved well away
    # from the edge's last vertex.
    for node in files["nodes.geojson"]["features"]:
        if node["properties"]["_id"] == "node-4":
            node["geometry"]["coordinates"] = [-122.2000001, 47.5000001]

    # A coordinate that rounds onto a different position than its node, the
    # way real precision cleanup can detach an endpoint.
    files["edges.geojson"]["features"][0]["geometry"]["coordinates"][0] = [
        -122.31284114999,
        47.65672139999,
    ]
    files["edges.geojson"]["features"][0]["geometry"]["coordinates"][1] = [
        -122.31219045,
        47.6567198,
    ]
    return files


def rounding_modes_dataset():
    """
    Coordinates chosen so "round" and "truncate" disagree on every one of them:
    a digit above the halfway point, an exact half, and the negative of each.
    Sanitizing this with coordinate_rounding="round" and "truncate" produces
    two different datasets.
    """
    files = passed_dataset()

    files["nodes.geojson"]["features"] = [
        feature({"_id": "node-1"}, "Point", [-122.31284118, 47.65672138]),
        feature({"_id": "node-2"}, "Point", [-122.31219045, 47.65671985]),
        feature({"_id": "node-3"}, "Point", [-122.31218875, 47.65724615]),
        feature({"_id": "node-4"}, "Point", [-122.31153125, 47.65724765]),
    ] + [
        feature({"_id": node_id}, "Point", coordinates)
        for node_id, coordinates in ZONE_RING_NODES
    ]

    # The edges keep the same over-long endpoints, so both modes shift them.
    files["edges.geojson"]["features"][0]["geometry"]["coordinates"] = [
        [-122.31284118, 47.65672138],
        [-122.31219045, 47.65671985],
    ]
    files["edges.geojson"]["features"][1]["geometry"]["coordinates"] = [
        [-122.31219045, 47.65671985],
        [-122.31218875, 47.65724615],
    ]
    files["edges.geojson"]["features"][2]["geometry"]["coordinates"] = [
        [-122.31218875, 47.65724615],
        [-122.31153125, 47.65724765],
    ]
    return files


def null_and_nan_tags_dataset():
    """
    Tags that would break downstream consumers, alongside the look-alikes that
    must survive: null-ish strings, empty strings, and falsy-but-valid values.
    """
    files = passed_dataset()

    files["edges.geojson"]["features"][0]["properties"].update(
        {
            "width": None,
            "surface": None,
            "incline": float("nan"),
        }
    )
    files["edges.geojson"]["features"][1]["properties"].update(
        {
            # Strings that only look null: kept verbatim. They live in the
            # free-text fields, since the enum fields would reject them.
            "name": "None",
            "description": "null",
        }
    )
    files["zones.geojson"]["features"][1]["properties"].update(
        {"name": "nan", "description": "n/a"}
    )
    files["polygons.geojson"]["features"][1]["properties"]["name"] = "na"
    files["edges.geojson"]["features"][2]["properties"].update(
        {
            # Falsy but meaningful: kept.
            "width": 0,
            "incline": 0.0,
            "name": "",
        }
    )
    files["nodes.geojson"]["features"][0]["properties"]["tactile_paving"] = None
    files["nodes.geojson"]["features"][1]["properties"]["tactile_paving"] = None
    files["points.geojson"]["features"][0]["properties"]["amenity"] = float("nan")
    files["points.geojson"]["features"][0]["properties"]["_id"] = "point-1"
    files["lines.geojson"]["features"][0]["properties"]["barrier"] = None
    files["polygons.geojson"]["features"][0]["properties"]["natural"] = None
    files["zones.geojson"]["features"][0]["properties"]["surface"] = None
    return files


def oversized_geometry_dataset():
    """
    An edge and a polygon carrying more than DEFAULT_MAX_GEOMETRY_VERTICES
    vertices, so a default run splits both. The edge runs between two real
    nodes; the split creates the node at the cut and rewires _u_id / _v_id.
    """
    files = passed_dataset()
    limit = 2000

    # 2500-vertex sidewalk, from node-1 to node-4.
    long_line = [
        [round(-122.3128411 + index * 1e-6, 7), round(47.6567214 + index * 1e-7, 7)]
        for index in range(2500)
    ]
    files["edges.geojson"]["features"] = [
        feature(
            {
                "_id": "edge-long",
                "_u_id": "node-long-start",
                "_v_id": "node-long-end",
                "highway": "footway",
                "footway": "sidewalk",
            },
            "LineString",
            long_line,
        )
    ]
    files["nodes.geojson"]["features"] = [
        feature({"_id": "node-long-start"}, "Point", long_line[0]),
        feature({"_id": "node-long-end"}, "Point", long_line[-1]),
    ] + [
        feature({"_id": node_id}, "Point", coordinates)
        for node_id, coordinates in ZONE_RING_NODES
    ]

    # 2500-vertex ring, walked as a circle so the parts stay well formed.
    ring = [
        [
            round(-122.3120000 + 0.0010000 * math.cos(2 * math.pi * index / 2500), 7),
            round(47.6600000 + 0.0010000 * math.sin(2 * math.pi * index / 2500), 7),
        ]
        for index in range(2500)
    ]
    files["polygons.geojson"]["features"] = [
        feature({"_id": "polygon-long", "building": "shed"}, "Polygon", [ring + [ring[0]]])
    ]

    assert len(long_line) > limit and len(ring) > limit
    return files


def passed_osw_04_dataset():
    """
    A clean OSW 0.4 dataset: every file declares the 0.4 $schema, and edges,
    points, polygons, and zones use fields and values that 0.3 does not have.
    """
    files = passed_dataset()
    for payload in files.values():
        payload["$schema"] = OSW_SCHEMA_04

    edges = files["edges.geojson"]["features"]
    for edge, tags in (
        (
            edges[0],
            {
                "highway": "residential",
                "surface": "chipseal",
                "cross_slope": 0.02,
                "bike_lane:left": "yes",
                "bike_lane:left:separation": "flex_post",
                "bike_lane:left:width": 1.5,
                "paved_shoulder:right": "yes",
                "paved_shoulder:right:width": "unknown",
                "sidewalk:left": "separate",
                "sidewalk:right": "no",
            },
        ),
        (edges[1], {"highway": "cycleway", "surface": "asphalt", "cross_slope": -0.01}),
        (edges[2], {"highway": "track", "surface": "sand"}),
    ):
        references = {key: edge["properties"][key] for key in ("_id", "_u_id", "_v_id")}
        edge["properties"] = {**references, **tags}

    for point, tags in zip(
        files["points.geojson"]["features"],
        (
            {"amenity": "bicycle_parking"},
            {"man_made": "street_cabinet"},
            {"public_transport": "platform"},
        ),
    ):
        point["properties"] = {"_id": point["properties"]["_id"], **tags}

    files["polygons.geojson"]["features"][1]["properties"] = {
        "_id": "polygon-2",
        "public_transport": "shelter",
    }
    files["zones.geojson"]["features"][0]["properties"]["surface"] = "chipseal"
    return files


def fixable_osw_04_dataset():
    """
    An OSW 0.4 dataset whose 0.4-only tags carry null and NaN values, with an
    over-long coordinate and a duplicate node: every problem is fixable.
    """
    files = passed_osw_04_dataset()
    edges = files["edges.geojson"]["features"]
    edges[0]["properties"].update(
        {"bike_lane:left:width": None, "paved_shoulder:right:width": float("nan")}
    )
    edges[1]["properties"]["cross_slope"] = float("nan")
    # Falsy but meaningful: kept.
    edges[2]["properties"]["cross_slope"] = 0
    files["points.geojson"]["features"][0]["geometry"]["coordinates"] = [
        -122.312610449,
        47.656801239,
    ]
    files["nodes.geojson"]["features"].append(
        feature({"_id": "node-1-twin"}, "Point", [-122.3128411, 47.6567214])
    )
    edges[0]["properties"]["_u_id"] = "node-1-twin"
    return files


def missing_nodes_osw_04_dataset():
    """An OSW 0.4 dataset with no nodes file, so the sanitizer creates one."""
    files = passed_osw_04_dataset()
    del files["nodes.geojson"]
    return files


def oversized_geometry_osw_04_dataset():
    """The oversized geometries as OSW 0.4, the edge carrying 0.4-only tags."""
    files = oversized_geometry_dataset()
    for payload in files.values():
        payload["$schema"] = OSW_SCHEMA_04
    edge = files["edges.geojson"]["features"][0]
    del edge["properties"]["footway"]
    edge["properties"].update(
        {"highway": "residential", "bike_lane:left": "yes", "sidewalk:right": "separate"}
    )
    return files


def mixed_schema_versions_dataset():
    """0.4 files alongside one 0.3 file, which the validator rejects."""
    files = passed_osw_04_dataset()
    files["lines.geojson"]["$schema"] = OSW_SCHEMA
    return files


def osw_04_values_in_03_dataset():
    """0.4-only fields and values in files that declare the 0.3 $schema."""
    files = passed_osw_04_dataset()
    for payload in files.values():
        payload["$schema"] = OSW_SCHEMA
    return files


def unknown_schema_version_dataset():
    """Files declaring an OSW version that does not exist."""
    files = passed_osw_04_dataset()
    for payload in files.values():
        payload["$schema"] = OSW_SCHEMA_04.replace("/0.4/", "/9.9/")
    return files


def write_cleanup_dataset(target_dir):
    """
    A clean dataset padded with everything the sanitizer strips: macOS
    metadata, a non-geojson file, and geojson files whose names are not
    supported OSW dataset filenames.
    """
    files = passed_dataset()
    dataset_dir = os.path.join(target_dir, "cleanup")
    os.makedirs(dataset_dir, exist_ok=True)
    for filename, payload in files.items():
        with open(os.path.join(dataset_dir, filename), "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)

    zip_path = os.path.join(target_dir, "cleanup.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for filename in DATASET_FILES:
            zip_file.write(os.path.join(dataset_dir, filename), filename)
        zip_file.writestr("__MACOSX/._edges.geojson", "resource fork")
        zip_file.writestr("._nodes.geojson", "resource fork")
        zip_file.writestr(".DS_Store", "finder metadata")
        zip_file.writestr("readme.txt", "not part of the dataset\n")
        zip_file.writestr("buildings.geojson", json.dumps(files["points.geojson"]))
    return zip_path


def write_invalid_inputs(target_dir):
    not_a_zip = os.path.join(target_dir, "not_a_zip.geojson")
    with open(not_a_zip, "w", encoding="utf-8") as handle:
        json.dump(passed_dataset()["edges.geojson"], handle, indent=2)

    corrupt_zip = os.path.join(target_dir, "corrupt.zip")
    with open(corrupt_zip, "wb") as handle:
        handle.write(b"this file is named .zip but is not a zip archive\n")

    return not_a_zip, corrupt_zip


DATASETS = {
    "passed": passed_dataset,
    "failure": failure_dataset,
    "missing_references": missing_references_dataset,
    "unresolvable_references": unresolvable_references_dataset,
    "precision_and_duplicates": precision_and_duplicates_dataset,
    "collapsible_nodes": collapsible_nodes_dataset,
    "misplaced_references": misplaced_references_dataset,
    "rounding_modes": rounding_modes_dataset,
    "null_and_nan_tags": null_and_nan_tags_dataset,
    "oversized_geometry": oversized_geometry_dataset,
    "passed_osw_04": passed_osw_04_dataset,
    "fixable_osw_04": fixable_osw_04_dataset,
    "missing_nodes_osw_04": missing_nodes_osw_04_dataset,
    "oversized_geometry_osw_04": oversized_geometry_osw_04_dataset,
    "mixed_schema_versions": mixed_schema_versions_dataset,
    "osw_04_values_in_03": osw_04_values_in_03_dataset,
    "unknown_schema_version": unknown_schema_version_dataset,
}


def build_all(target_dir=DEFAULT_TARGET_DIR, keep_source_dirs=True):
    """Write every dataset zip into ``target_dir`` and return their paths."""
    os.makedirs(target_dir, exist_ok=True)
    written = [
        write_dataset(target_dir, name, builder()) for name, builder in DATASETS.items()
    ]
    written.append(write_cleanup_dataset(target_dir))
    written.extend(write_invalid_inputs(target_dir))
    if not keep_source_dirs:
        for name in list(DATASETS) + ["cleanup"]:
            shutil.rmtree(os.path.join(target_dir, name), ignore_errors=True)
    return written


def main():
    target_dir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TARGET_DIR
    # The committed assets are zips only; a custom target also keeps the
    # readable per-dataset directories.
    keep_source_dirs = os.path.abspath(target_dir) != os.path.abspath(DEFAULT_TARGET_DIR)
    for path in build_all(target_dir, keep_source_dirs):
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
