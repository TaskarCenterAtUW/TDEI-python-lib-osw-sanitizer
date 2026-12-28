import json
import math
import os
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import python_osw_validation as validator

from osw_sanitizer import (
    COORDINATE_ROUNDING_MODES,
    DEFAULT_MAX_GEOMETRY_VERTICES,
    DEFAULT_VALIDATE_OUTPUT,
    SanitizedDatasetValidationError,
    format_issues,
    DEFAULT_COORDINATE_PRECISION,
    DEFAULT_COORDINATE_ROUNDING,
    ROUND,
    TRUNCATE,
    DatasetValidationError,
    OSWSanitization,
    SanitizationConfig,
    SanitizationProcessor,
    SanitizationResult,
)
from osw_sanitizer import __version__ as osw_sanitizer_version


ASSETS_DIR = Path(__file__).parent / "assets"


class TestOSWSanitization(unittest.TestCase):
    def test_public_api_sanitizes_dataset_and_returns_result(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = os.path.join(temp_dir, "output")

            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "precision_and_null_tags.zip"),
                output_dir=output_dir,
                validate_output=False,
            ).sanitize()

            self.assertTrue(result.success)
            self.assertTrue(os.path.isfile(result.updated_dataset_zip))
            self.assertTrue(os.path.isfile(result.fixes_json))

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            self.assertNotIn("width", sanitized["features"][0]["properties"])
            # -122.123456789 rounds up at the 8th decimal, it is not truncated.
            self.assertEqual(
                sanitized["features"][0]["geometry"]["coordinates"],
                [-122.1234568, 47.1234568],
            )

            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(fixes["files"][0]["removedTags"][0]["tag"], "width")
            self.assertEqual(len(fixes["files"][0]["precisionUpdates"]), 2)

    def test_sanitize_dataset_classmethod_returns_service_compatible_dict(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = os.path.join(temp_dir, "output")

            result = OSWSanitization.sanitize_dataset(
                str(ASSETS_DIR / "zero_length_edge.zip"),
                output_dir,
                SanitizationConfig(validate_output=False),
            )

            self.assertIsInstance(result, dict)
            self.assertTrue(result["success"])
            # Zero-length lines are allowed by default, so the edge survives.
            sanitized = self._read_geojson_from_zip(result["updated_dataset_zip"], "edges.geojson")
            self.assertEqual(len(sanitized["features"]), 1)

    def test_backward_compatible_processor_alias(self):
        self.assertIs(SanitizationProcessor, OSWSanitization)

    def test_missing_edge_endpoint_nodes_are_created_with_the_referenced_id(self):
        edges = self._feature_collection(
            properties={"_id": "e1", "_u_id": "n1", "_v_id": "n-missing"},
            coordinates=[[-122.31, 47.65], [-122.3, 47.66]],
            geometry_type="LineString",
        )
        nodes = self._feature_collection(properties={"_id": "n1"}, coordinates=[-122.31, 47.65])

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "topology.zip")
            self._write_zip(input_zip, {"edges.geojson": edges, "nodes.geojson": nodes})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized_nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            created = {
                feature["properties"]["_id"]: feature["geometry"]["coordinates"]
                for feature in sanitized_nodes["features"]
            }
            self.assertEqual(created, {"n1": [-122.31, 47.65], "n-missing": [-122.3, 47.66]})

            sanitized_edges = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            properties = sanitized_edges["features"][0]["properties"]
            self.assertEqual((properties["_u_id"], properties["_v_id"]), ("n1", "n-missing"))

    def test_missing_zone_w_id_nodes_are_created_per_ring_vertex(self):
        zones = self._feature_collection(
            properties={"_id": "z1", "_w_id": ["w1", "w2", "w3"]},
            coordinates=[
                [[-122.31, 47.65], [-122.32, 47.65], [-122.32, 47.66], [-122.31, 47.65]]
            ],
            geometry_type="Polygon",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "zones.zip")
            self._write_zip(input_zip, {"zones.geojson": zones})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            # No nodes file in the input, so one is created for the new nodes.
            sanitized_nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            created = {
                feature["properties"]["_id"]: feature["geometry"]["coordinates"]
                for feature in sanitized_nodes["features"]
            }
            self.assertEqual(
                created,
                {
                    "w1": [-122.31, 47.65],
                    "w2": [-122.32, 47.65],
                    "w3": [-122.32, 47.66],
                },
            )

    def test_resolvable_references_are_left_alone(self):
        edges = self._feature_collection(
            properties={"_id": "e1", "_u_id": "n1", "_v_id": "n2"},
            coordinates=[[-122.31, 47.65], [-122.3, 47.66]],
            geometry_type="LineString",
        )
        nodes = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"_id": node_id},
                    "geometry": {"type": "Point", "coordinates": coordinates},
                }
                # n2 sits away from the edge endpoint: the reference resolves,
                # so the node is not moved and no node is added.
                for node_id, coordinates in (("n1", [-122.31, 47.65]), ("n2", [-100.0, 40.0]))
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "resolvable.zip")
            self._write_zip(input_zip, {"edges.geojson": edges, "nodes.geojson": nodes})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized_nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(
                [
                    (feature["properties"]["_id"], feature["geometry"]["coordinates"])
                    for feature in sanitized_nodes["features"]
                ],
                [("n1", [-122.31, 47.65]), ("n2", [-100.0, 40.0])],
            )
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                self.assertEqual(json.load(fixes_file)["files"], [])

    def test_w_id_count_mismatch_is_logged_instead_of_guessed(self):
        zones = self._feature_collection(
            properties={"_id": "z1", "_w_id": ["w1", "w2"]},
            coordinates=[
                [[-122.31, 47.65], [-122.32, 47.65], [-122.32, 47.66], [-122.31, 47.65]]
            ],
            geometry_type="Polygon",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "mismatch.zip")
            self._write_zip(input_zip, {"zones.geojson": zones})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            self.assertTrue(result.success)
            with zipfile.ZipFile(result.updated_dataset_zip, "r") as zip_file:
                self.assertNotIn("nodes.geojson", zip_file.namelist())
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(
                [entry["fixType"] for entry in fixes["files"][0]["unresolvedReferences"]],
                ["reference_coordinate_unknown", "reference_coordinate_unknown"],
            )

    def test_coordinates_are_rounded_half_away_from_zero(self):
        payload = self._feature_collection(
            properties={"_id": "n1"},
            coordinates=[-122.12345675, 47.12345674],
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "rounding.zip")
            self._write_zip(input_zip, {"nodes.geojson": payload})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            # .5 rounds away from zero, the digit below it rounds down.
            self.assertEqual(
                sanitized["features"][0]["geometry"]["coordinates"],
                [-122.1234568, 47.1234567],
            )

    def test_truncate_mode_drops_digits_instead_of_rounding(self):
        payload = self._feature_collection(
            properties={"_id": "n1"},
            coordinates=[-122.123456789, 47.123456789],
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "truncate.zip")
            self._write_zip(input_zip, {"nodes.geojson": payload})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                config=SanitizationConfig(validate_output=False, coordinate_rounding=TRUNCATE),
            ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(
                sanitized["features"][0]["geometry"]["coordinates"],
                [-122.1234567, 47.1234567],
            )
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(fixes["files"][0]["precisionUpdates"][0]["rounding"], "truncate")

    def test_rounding_mode_defaults_to_round(self):
        self.assertEqual(SanitizationConfig().coordinate_rounding, ROUND)
        self.assertEqual(DEFAULT_COORDINATE_ROUNDING, ROUND)
        self.assertEqual(COORDINATE_ROUNDING_MODES, ("round", "truncate"))

    def test_rounding_mode_can_be_passed_to_the_constructor(self):
        sanitizer = OSWSanitization(coordinate_rounding=TRUNCATE, coordinate_precision=3, validate_output=False)

        self.assertEqual(sanitizer.config.coordinate_rounding, TRUNCATE)
        self.assertEqual(sanitizer.config.coordinate_precision, 3)

    def test_invalid_rounding_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            SanitizationConfig(coordinate_rounding="nearest")
        with self.assertRaises(TypeError):
            SanitizationConfig(coordinate_rounding=1)

    def test_oversized_line_is_split_and_endpoints_are_rewired(self):
        edges = self._feature_collection(
            properties={"_id": "e1", "_u_id": "n-start", "_v_id": "n-end"},
            coordinates=self._line_coordinates(7),
            geometry_type="LineString",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "oversized.zip")
            self._write_zip(input_zip, {"edges.geojson": edges})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                max_geometry_vertices=3,
                validate_output=False,
            ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            parts = sanitized["features"]
            self.assertEqual([f["properties"]["_id"] for f in parts], ["e1-part-1", "e1-part-2", "e1-part-3"])
            for part in parts:
                with self.subTest(part=part["properties"]["_id"]):
                    self.assertLessEqual(len(part["geometry"]["coordinates"]), 3)
            # Every original vertex survives, counting the shared cuts once.
            rebuilt = parts[0]["geometry"]["coordinates"]
            for part in parts[1:]:
                rebuilt = rebuilt + part["geometry"]["coordinates"][1:]
            self.assertEqual(rebuilt, self._line_coordinates(7))

            # Parts share a boundary vertex, so the line stays continuous.
            for left, right in zip(parts, parts[1:]):
                self.assertEqual(
                    left["geometry"]["coordinates"][-1], right["geometry"]["coordinates"][0]
                )

            # Endpoints are rewired through generated split nodes.
            self.assertEqual(parts[0]["properties"]["_u_id"], "n-start")
            self.assertEqual(parts[-1]["properties"]["_v_id"], "n-end")
            self.assertEqual(parts[0]["properties"]["_v_id"], parts[1]["properties"]["_u_id"])
            self.assertEqual(parts[1]["properties"]["_v_id"], parts[2]["properties"]["_u_id"])

    def test_split_line_nodes_are_created_at_the_cut(self):
        edges = self._feature_collection(
            properties={"_id": "e1", "_u_id": "n-start", "_v_id": "n-end"},
            coordinates=self._line_coordinates(5),
            geometry_type="LineString",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "cut.zip")
            self._write_zip(input_zip, {"edges.geojson": edges})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                max_geometry_vertices=3,
                validate_output=False,
            ).sanitize()

            edges_out = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            nodes_out = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            nodes = {
                feature["properties"]["_id"]: feature["geometry"]["coordinates"]
                for feature in nodes_out["features"]
            }

            # Every endpoint of every part resolves to a node at that vertex.
            for part in edges_out["features"]:
                coordinates = part["geometry"]["coordinates"]
                self.assertEqual(nodes[part["properties"]["_u_id"]], coordinates[0])
                self.assertEqual(nodes[part["properties"]["_v_id"]], coordinates[-1])

    def test_oversized_polygon_is_split_into_closed_rings(self):
        ring = [[index, index * 0.01] for index in range(6)]
        polygons = self._feature_collection(
            properties={"_id": "p1"},
            coordinates=[ring + [ring[0]]],
            geometry_type="Polygon",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "polygon.zip")
            self._write_zip(input_zip, {"polygons.geojson": polygons})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                max_geometry_vertices=4,
                validate_output=False,
            ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "polygons.geojson")
            parts = sanitized["features"]
            self.assertGreater(len(parts), 1)
            for part in parts:
                coordinates = part["geometry"]["coordinates"][0]
                with self.subTest(part=part["properties"]["_id"]):
                    self.assertEqual(coordinates[0], coordinates[-1], "ring must close")
                    self.assertLessEqual(len(coordinates) - 1, 4)
                    self.assertGreaterEqual(len(coordinates) - 1, 3)

    def test_geometry_at_the_limit_is_left_alone(self):
        edges = self._feature_collection(
            properties={"_id": "e1", "_u_id": "n1", "_v_id": "n2"},
            coordinates=self._line_coordinates(3),
            geometry_type="LineString",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "atlimit.zip")
            self._write_zip(input_zip, {"edges.geojson": edges})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                max_geometry_vertices=3,
                validate_output=False,
            ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            self.assertEqual(len(sanitized["features"]), 1)
            self.assertEqual(sanitized["features"][0]["properties"]["_id"], "e1")

    def test_polygon_with_holes_is_reported_rather_than_split(self):
        outer = [[index, 0] for index in range(6)]
        hole = [[1, 0.1], [2, 0.1], [2, 0.2], [1, 0.1]]
        polygons = self._feature_collection(
            properties={"_id": "p1"},
            coordinates=[outer + [outer[0]], hole],
            geometry_type="Polygon",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "holes.zip")
            self._write_zip(input_zip, {"polygons.geojson": polygons})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                max_geometry_vertices=4,
                validate_output=False,
            ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "polygons.geojson")
            self.assertEqual(len(sanitized["features"]), 1)
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(
                fixes["files"][0]["splitGeometries"][0]["fixType"],
                "oversized_geometry_not_split",
            )

    def test_points_are_never_split(self):
        points = self._feature_collection(properties={"_id": "p1"}, coordinates=[-122.1, 47.1])

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "points.zip")
            self._write_zip(input_zip, {"points.geojson": points})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                max_geometry_vertices=2,
                validate_output=False,
            ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "points.geojson")
            self.assertEqual(len(sanitized["features"]), 1)

    def test_max_geometry_vertices_defaults_and_validation(self):
        self.assertEqual(SanitizationConfig().max_geometry_vertices, 2000)
        self.assertEqual(DEFAULT_MAX_GEOMETRY_VERTICES, 2000)
        self.assertEqual(
            OSWSanitization(max_geometry_vertices=500).config.max_geometry_vertices, 500
        )
        with self.assertRaises(TypeError):
            SanitizationConfig(max_geometry_vertices=True)
        with self.assertRaises(ValueError):
            SanitizationConfig(max_geometry_vertices=1)

    def test_vertex_counting_matches_the_validator(self):
        # A closed ring's repeated vertex does not count, a LineString's do.
        self.assertEqual(
            OSWSanitization._geometry_vertex_count(
                {"type": "LineString", "coordinates": [[0, 0], [1, 1], [2, 2]]}
            ),
            3,
        )
        self.assertEqual(
            OSWSanitization._geometry_vertex_count(
                {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [2, 2], [0, 0]]]}
            ),
            3,
        )
        self.assertEqual(
            OSWSanitization._geometry_vertex_count({"type": "Point", "coordinates": [0, 0]}), 0
        )

    def test_coordinates_within_precision_are_untouched(self):
        payload = self._feature_collection(properties={"_id": "n1"}, coordinates=[-122.5, 47.0])

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "short.zip")
            self._write_zip(input_zip, {"nodes.geojson": payload})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(sanitized["features"][0]["geometry"]["coordinates"], [-122.5, 47.0])
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                self.assertEqual(json.load(fixes_file)["files"], [])

    def test_configured_precision_drives_rounding(self):
        payload = self._feature_collection(
            properties={"_id": "n1"}, coordinates=[-122.126, 47.124]
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "precision.zip")
            self._write_zip(input_zip, {"nodes.geojson": payload})

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                config=SanitizationConfig(validate_output=False, coordinate_precision=2),
            ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(
                sanitized["features"][0]["geometry"]["coordinates"], [-122.13, 47.12]
            )

    def test_identical_duplicate_node_ids_are_dropped(self):
        node = {
            "type": "Feature",
            "properties": {"_id": "n1", "highway": "crossing"},
            "geometry": {"type": "Point", "coordinates": [-122.123456789, 47.1]},
        }
        near_identical = json.loads(json.dumps(node))
        # Differs only beyond the precision limit, so rounding makes them equal.
        near_identical["geometry"]["coordinates"] = [-122.1234567891, 47.1]
        nodes = {"type": "FeatureCollection", "features": [node, near_identical]}

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "dupes.zip")
            self._write_zip(input_zip, {"nodes.geojson": nodes})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(len(sanitized["features"]), 1)
            self.assertEqual(sanitized["features"][0]["properties"]["_id"], "n1")
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(
                fixes["files"][0]["removedNodes"][0]["fixType"], "duplicate_node_removed"
            )

    def test_conflicting_duplicate_node_ids_are_reassigned(self):
        nodes = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"_id": "n1", "highway": "crossing"},
                    "geometry": {"type": "Point", "coordinates": [-122.1, 47.1]},
                },
                {
                    "type": "Feature",
                    "properties": {"_id": "n1", "highway": "stop"},
                    "geometry": {"type": "Point", "coordinates": [-122.2, 47.2]},
                },
                # Already taken, so the reassignment has to skip past it.
                {
                    "type": "Feature",
                    "properties": {"_id": "n1-1"},
                    "geometry": {"type": "Point", "coordinates": [-122.3, 47.3]},
                },
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "conflict.zip")
            self._write_zip(input_zip, {"nodes.geojson": nodes})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            node_ids = [feature["properties"]["_id"] for feature in sanitized["features"]]
            self.assertEqual(node_ids, ["n1", "n1-2", "n1-1"])
            self.assertEqual(len(node_ids), len(set(node_ids)))
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(
                fixes["files"][0]["reassignedNodeIds"][0],
                {
                    "featureIndex": 1,
                    "previousId": "n1",
                    "featureId": "n1-2",
                    "fixType": "duplicate_node_id_reassigned",
                    "action": "updated_feature",
                },
            )

    def test_duplicate_nodes_collapse_and_references_follow(self):
        nodes = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"_id": node_id, "highway": "crossing"},
                    "geometry": {"type": "Point", "coordinates": [-122.1, 47.1]},
                }
                for node_id in ("n1", "n2")
            ],
        }
        edges = self._feature_collection(
            properties={"_id": "e1", "_u_id": "n2", "_v_id": "n2"},
            coordinates=[[-122.1, 47.1], [-122.1, 47.1]],
            geometry_type="LineString",
        )
        zones = self._feature_collection(
            properties={"_id": "z1", "_w_id": ["n2", "n1"]},
            coordinates=[[[-122.1, 47.1], [-122.2, 47.2], [-122.1, 47.1]]],
            geometry_type="Polygon",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "collapse.zip")
            self._write_zip(
                input_zip,
                {"nodes.geojson": nodes, "edges.geojson": edges, "zones.geojson": zones},
            )

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized_nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(
                [feature["properties"]["_id"] for feature in sanitized_nodes["features"]], ["n1"]
            )

            # Every reference to the collapsed n2 now points at the survivor.
            sanitized_edges = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            edge_properties = sanitized_edges["features"][0]["properties"]
            self.assertEqual((edge_properties["_u_id"], edge_properties["_v_id"]), ("n1", "n1"))
            sanitized_zones = self._read_geojson_from_zip(result.updated_dataset_zip, "zones.geojson")
            self.assertEqual(sanitized_zones["features"][0]["properties"]["_w_id"], ["n1", "n1"])

            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            entries = {entry["filename"]: entry for entry in fixes["files"]}
            self.assertEqual(
                entries["nodes.geojson"]["collapsedNodes"][0],
                {
                    "featureIndex": 1,
                    "featureId": "n2",
                    "collapsedInto": "n1",
                    "fixType": "duplicate_node_collapsed",
                    "action": "removed_feature",
                },
            )
            self.assertEqual(len(entries["edges.geojson"]["updatedReferences"]), 2)
            self.assertEqual(
                entries["zones.geojson"]["updatedReferences"][0]["fixType"],
                "collapsed_node_reference_updated",
            )

    def test_nodes_differing_in_tags_are_not_collapsed(self):
        nodes = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"_id": "n1", "highway": "crossing"},
                    "geometry": {"type": "Point", "coordinates": [-122.1, 47.1]},
                },
                # Same place, different tags: a distinct thing, so it stays.
                {
                    "type": "Feature",
                    "properties": {"_id": "n2", "highway": "stop"},
                    "geometry": {"type": "Point", "coordinates": [-122.1, 47.1]},
                },
                # Same tags, different place.
                {
                    "type": "Feature",
                    "properties": {"_id": "n3", "highway": "crossing"},
                    "geometry": {"type": "Point", "coordinates": [-122.2, 47.2]},
                },
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "distinct.zip")
            self._write_zip(input_zip, {"nodes.geojson": nodes})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(
                [feature["properties"]["_id"] for feature in sanitized["features"]],
                ["n1", "n2", "n3"],
            )

    def test_nodes_equal_only_after_rounding_are_collapsed(self):
        nodes = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"_id": "n1"},
                    "geometry": {"type": "Point", "coordinates": [-122.123456789, 47.1]},
                },
                {
                    "type": "Feature",
                    "properties": {"_id": "n2"},
                    "geometry": {"type": "Point", "coordinates": [-122.1234567891, 47.1]},
                },
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "rounded_collapse.zip")
            self._write_zip(input_zip, {"nodes.geojson": nodes})

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            self.assertEqual(
                [feature["properties"]["_id"] for feature in sanitized["features"]], ["n1"]
            )

    def test_unsupported_files_are_removed_and_logged(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = os.path.join(temp_dir, "output")

            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "unsupported_files.zip"),
                output_dir=output_dir,
                validate_output=False,
            ).sanitize()

            with zipfile.ZipFile(result.updated_dataset_zip, "r") as zip_file:
                self.assertNotIn("readme.txt", zip_file.namelist())
                self.assertNotIn("notes.geojson", zip_file.namelist())
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(
                {entry["filename"] for entry in fixes["removedFiles"]},
                {"readme.txt", "notes.geojson"},
            )

    def test_config_validation_matches_validator_names(self):
        with self.assertRaises(TypeError):
            SanitizationConfig(coordinate_precision=True)
        with self.assertRaises(ValueError):
            SanitizationConfig(coordinate_precision=-1)

    def test_constructor_rejects_invalid_config_type(self):
        with self.assertRaises(TypeError):
            OSWSanitization(config={})

    def test_result_to_dict(self):
        result = SanitizationResult(
            success=True,
            message="ok",
            updated_dataset_zip="osw_data.zip",
            fixes_json="fixes.json",
        )

        self.assertEqual(
            result.to_dict(),
            {
                "success": True,
                "message": "ok",
                "updated_dataset_zip": "osw_data.zip",
                "fixes_json": "fixes.json",
            },
        )

    def test_missing_input_and_output_paths_fail_cleanly(self):
        missing_input = OSWSanitization(output_dir="/tmp/out", validate_output=False).sanitize()
        missing_output = OSWSanitization(input_path=str(ASSETS_DIR / "zero_length_edge.zip"), validate_output=False).sanitize()
        nonexistent = OSWSanitization(input_path="/missing/input.zip", output_dir="/tmp/out", validate_output=False).sanitize()

        self.assertFalse(missing_input.success)
        self.assertIn("Input dataset path is missing", missing_input.message)
        self.assertFalse(missing_output.success)
        self.assertIn("Output directory path is missing", missing_output.message)
        self.assertFalse(nonexistent.success)
        self.assertIn("Input dataset not found", nonexistent.message)

    def test_non_zip_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            geojson_path = os.path.join(temp_dir, "edges.geojson")
            with open(geojson_path, "w", encoding="utf-8") as geojson_file:
                json.dump(
                    self._feature_collection({"_id": "edge-1"}, [-122.1, 47.1]),
                    geojson_file,
                )

            result = OSWSanitization(
                input_path=geojson_path,
                output_dir=os.path.join(temp_dir, "output"),
                validate_output=False,
            ).sanitize()

            self.assertFalse(result.success)
            self.assertIn("must be a .zip file", result.message)
            self.assertFalse(os.path.exists(os.path.join(temp_dir, "output")))

    def test_corrupt_zip_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fake_zip = os.path.join(temp_dir, "dataset.zip")
            with open(fake_zip, "wb") as fake_zip_file:
                fake_zip_file.write(b"not a zip archive")

            result = OSWSanitization(
                input_path=fake_zip,
                output_dir=os.path.join(temp_dir, "output"),
                validate_output=False,
            ).sanitize()

            self.assertFalse(result.success)
            self.assertIn("not a valid zip archive", result.message)

    def test_uppercase_zip_extension_is_accepted(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "DATASET.ZIP")
            self._write_zip(
                input_zip,
                {"edges.geojson": self._feature_collection({"_id": "edge-1"}, [-122.1, 47.1])},
            )

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                validate_output=False,
            ).sanitize()

            self.assertTrue(result.success)

    def test_nested_single_dataset_directory_is_flattened(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "nested_dataset.zip"),
                output_dir=os.path.join(temp_dir, "output"),
                validate_output=False,
            ).sanitize()

            self.assertTrue(result.success)
            with zipfile.ZipFile(result.updated_dataset_zip, "r") as zip_file:
                self.assertIn("edges.geojson", zip_file.namelist())

    def test_non_finite_coordinate_fails_with_located_message(self):
        payload = self._feature_collection(
            properties={"_id": "bad-coordinate"},
            coordinates=[float("inf"), 47.0],
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "bad.zip")
            self._write_zip(input_zip, {"edges.geojson": payload})

            result = OSWSanitization(input_path=input_zip, output_dir=os.path.join(temp_dir, "output"), validate_output=False).sanitize()

            self.assertFalse(result.success)
            self.assertIn("edges.geojson", result.message)
            self.assertIn("Infinity", result.message)

    def test_non_finite_property_fails_with_located_message(self):
        payload = self._feature_collection(
            properties={"_id": "bad-property", "speed": float("inf")},
            coordinates=[-122.1, 47.1],
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "bad.zip")
            self._write_zip(input_zip, {"edges.geojson": payload})

            result = OSWSanitization(input_path=input_zip, output_dir=os.path.join(temp_dir, "output"), validate_output=False).sanitize()

            self.assertFalse(result.success)
            self.assertIn("speed", result.message)
            self.assertIn("Infinity", result.message)

    def test_dataset_validation_error_type_is_exported(self):
        self.assertTrue(issubclass(DatasetValidationError, Exception))

    def test_macos_sidecar_files_are_skipped(self):
        payload = self._feature_collection(
            properties={"_id": "edge-1"},
            coordinates=[[-122.1, 47.1], [-122.2, 47.2]],
            geometry_type="LineString",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "macos.zip")
            output_dir = os.path.join(temp_dir, "output")
            self._write_zip(
                input_zip,
                {
                    "edges.geojson": payload,
                    ".DS_Store": "junk",
                    "._edges.geojson": "resource fork",
                    "__MACOSX/._edges.geojson": "resource fork",
                },
            )

            result = OSWSanitization(input_path=input_zip, output_dir=output_dir, validate_output=False).sanitize()

            self.assertTrue(result.success)
            with zipfile.ZipFile(result.updated_dataset_zip, "r") as zip_file:
                names = zip_file.namelist()
            self.assertIn("edges.geojson", names)
            self.assertNotIn(".DS_Store", names)
            self.assertNotIn("._edges.geojson", names)
            self.assertNotIn("__MACOSX/._edges.geojson", names)

            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            removed = {entry["filename"]: entry["fixType"] for entry in fixes["removedFiles"]}
            self.assertEqual(
                removed,
                {
                    ".DS_Store": "macos_metadata_removed",
                    "._edges.geojson": "macos_metadata_removed",
                    os.path.join("__MACOSX", "._edges.geojson"): "macos_metadata_removed",
                },
            )
            self.assertEqual(result.message, "Dataset was sanitized for OSW compliance.")

    def test_supported_filename_forms_are_kept(self):
        payload = self._feature_collection(
            properties={"_id": "edge-1"},
            coordinates=[[-122.1, 47.1], [-122.2, 47.2]],
            geometry_type="LineString",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "general.zip")
            self._write_zip(
                input_zip,
                {
                    "edges.geojson": payload,
                    "seattle.points.geojson": payload,
                    "Seattle.Zones.geojson": payload,
                    # The .OSW.geojson forms are no longer accepted by
                    # python-osw-validation 0.5.2, so they are removed.
                    "lines.OSW.geojson": payload,
                    "seattle.polygons.OSW.geojson": payload,
                    "buildings.geojson": payload,
                },
            )

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"),
               validate_output=False,
           ).sanitize()

            with zipfile.ZipFile(result.updated_dataset_zip, "r") as zip_file:
                names = set(zip_file.namelist())
            self.assertEqual(
                names,
                {
                    "edges.geojson",
                    "seattle.points.geojson",
                    "Seattle.Zones.geojson",
                },
            )
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            self.assertEqual(
                {
                    entry["filename"]: entry["fixType"]
                    for entry in fixes["removedFiles"]
                },
                {
                    "lines.OSW.geojson": "unsupported_file_removed",
                    "seattle.polygons.OSW.geojson": "unsupported_file_removed",
                    "buildings.geojson": "unsupported_file_removed",
                },
            )

    def test_dataset_assets_sanitize_as_documented(self):
        """End-to-end sweep over the committed six-file OSW datasets."""
        expectations = {
            "passed": (True, "No changes were needed. The dataset is already clean."),
            "failure": (False, "non-finite coordinate"),
            "missing_references": (True, "Dataset was sanitized for OSW compliance."),
            "unresolvable_references": (False, "not a valid OSW dataset"),
            "precision_and_duplicates": (True, "Dataset was sanitized for OSW compliance."),
            "collapsible_nodes": (True, "Dataset was sanitized for OSW compliance."),
            "misplaced_references": (False, "does not match node"),
            "rounding_modes": (True, "Coordinates were standardized for consistency."),
            "null_and_nan_tags": (True, "Invalid or empty values were removed from the dataset."),
            "oversized_geometry": (True, "Dataset was sanitized for OSW compliance."),
            "cleanup": (True, "Dataset was sanitized for OSW compliance."),
            "passed_osw_04": (True, "No changes were needed. The dataset is already clean."),
            "fixable_osw_04": (True, "Dataset was sanitized for OSW compliance."),
            "missing_nodes_osw_04": (True, "Dataset was sanitized for OSW compliance."),
            "oversized_geometry_osw_04": (True, "Dataset was sanitized for OSW compliance."),
            "mixed_schema_versions": (False, "0.3 in lines.geojson; 0.4 in edges.geojson"),
            "osw_04_values_in_03": (False, "edges.geojson (feature 0)"),
            "unknown_schema_version": (False, "$schema"),
        }

        for name, (expected_success, expected_message) in expectations.items():
            with self.subTest(dataset=name):
                with tempfile.TemporaryDirectory() as temp_dir:
                    result = OSWSanitization(
                        input_path=str(ASSETS_DIR / f"{name}.zip"),
                        output_dir=os.path.join(temp_dir, "output"),
                    ).sanitize()

                    self.assertEqual(result.success, expected_success, result.message)
                    if expected_message:
                        self.assertIn(expected_message, result.message)
                    if not expected_success:
                        continue

                    self.assertEqual(
                        set(self._dataset_names(result.updated_dataset_zip)),
                        {
                            "edges.geojson",
                            "lines.geojson",
                            "nodes.geojson",
                            "points.geojson",
                            "polygons.geojson",
                            "zones.geojson",
                        },
                    )
                    nodes = self._read_geojson_from_zip(
                        result.updated_dataset_zip, "nodes.geojson"
                    )

                    node_ids = [
                        feature["properties"]["_id"] for feature in nodes["features"]
                    ]
                    self.assertEqual(len(node_ids), len(set(node_ids)))

    def test_missing_reference_asset_creates_a_node_per_dangling_reference(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "missing_references.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            created = {
                feature["properties"]["_id"]: feature["geometry"]["coordinates"]
                for feature in nodes["features"]
            }
            self.assertIn("node-3-missing", created)
            self.assertIn("zone-2-missing-4", created)

            edges = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            for edge in edges["features"]:
                coordinates = edge["geometry"]["coordinates"]
                self.assertEqual(created[edge["properties"]["_u_id"]], coordinates[0])
                self.assertEqual(created[edge["properties"]["_v_id"]], coordinates[-1])

    def test_precision_asset_rounds_and_uniquifies(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "precision_and_duplicates.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            node_ids = [feature["properties"]["_id"] for feature in nodes["features"]]
            self.assertIn("node-2-1", node_ids)
            self.assertEqual(node_ids.count("node-dup"), 1)

            for feature in nodes["features"]:
                for value in feature["geometry"]["coordinates"]:
                    with self.subTest(value=value):
                        _, _, fraction = str(value).partition(".")
                        self.assertLessEqual(len(fraction), 7)

    def test_collapsible_asset_collapses_twins_and_repoints_references(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "collapsible_nodes.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
            node_ids = {feature["properties"]["_id"] for feature in nodes["features"]}
            self.assertNotIn("node-1-twin", node_ids)
            self.assertNotIn("zone-1-w1-twin", node_ids)
            # Same place as node-2 but differently tagged, so it survives.
            self.assertIn("node-2-lookalike", node_ids)

            edges = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            self.assertEqual(edges["features"][0]["properties"]["_u_id"], "node-1")
            zones = self._read_geojson_from_zip(result.updated_dataset_zip, "zones.geojson")
            self.assertEqual(zones["features"][0]["properties"]["_w_id"][0], "zone-1-w1")

    def test_assets_leave_no_dangling_references(self):
        for name in ("passed", "missing_references", "precision_and_duplicates", "collapsible_nodes"):
            with self.subTest(dataset=name):
                with tempfile.TemporaryDirectory() as temp_dir:
                    result = OSWSanitization(
                        input_path=str(ASSETS_DIR / f"{name}.zip"),
                        output_dir=os.path.join(temp_dir, "output"),
                    ).sanitize()

                    nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
                    node_ids = {feature["properties"]["_id"] for feature in nodes["features"]}
                    edges = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
                    zones = self._read_geojson_from_zip(result.updated_dataset_zip, "zones.geojson")

                    for edge in edges["features"]:
                        self.assertIn(edge["properties"]["_u_id"], node_ids)
                        self.assertIn(edge["properties"]["_v_id"], node_ids)
                    for zone in zones["features"]:
                        for reference_id in zone["properties"].get("_w_id", []):
                            self.assertIn(reference_id, node_ids)

    def test_verification_reports_an_intact_graph(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "passed.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                verification = json.load(fixes_file)["verification"]

            self.assertTrue(verification["graphIntact"])
            self.assertEqual(verification["nodeCount"], 12)
            # 3 edges with two endpoints each, plus 8 zone ring references.
            self.assertEqual(verification["referenceCount"], 14)
            self.assertEqual(verification["danglingReferences"], [])
            self.assertEqual(verification["misplacedReferences"], [])

    def test_verification_reports_unplaceable_references_as_dangling(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "unresolvable_references.zip"),
                output_dir=os.path.join(temp_dir, "output"),
                validate_output=False,
            ).sanitize()

            # Reported, not fatal by the sanitizer's own passes: it already
            # said it could not place these, so sanitization still completes.
            self.assertTrue(result.success)
            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                verification = json.load(fixes_file)["verification"]

            self.assertFalse(verification["graphIntact"])
            self.assertEqual(
                {entry["referenceId"] for entry in verification["danglingReferences"]},
                {"zone-1-mismatch-1", "zone-1-mismatch-2"},
            )

    def test_verification_reports_nodes_away_from_their_vertex(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "misplaced_references.zip"),
                output_dir=os.path.join(temp_dir, "output"),
                validate_output=False,
            ).sanitize()

            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                verification = json.load(fixes_file)["verification"]

            # The references resolve, so the graph is intact; they just do not
            # sit where the geometry says.
            self.assertTrue(verification["graphIntact"])
            self.assertEqual(
                [
                    (entry["property"], entry["referenceId"], entry["finding"])
                    for entry in verification["misplacedReferences"]
                ],
                [
                    ("_v_id", "node-2", "node_away_from_referencing_vertex"),
                    ("_v_id", "node-4", "node_away_from_referencing_vertex"),
                ],
            )

    def test_verification_fails_on_a_reference_the_sanitizer_should_have_fixed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            edges_path = os.path.join(temp_dir, "edges.geojson")
            nodes_path = os.path.join(temp_dir, "nodes.geojson")
            with open(edges_path, "w", encoding="utf-8") as edges_file:
                json.dump(
                    self._feature_collection(
                        properties={"_id": "e1", "_u_id": "n1", "_v_id": "gone"},
                        coordinates=[[-122.1, 47.1], [-122.2, 47.2]],
                        geometry_type="LineString",
                    ),
                    edges_file,
                )
            with open(nodes_path, "w", encoding="utf-8") as nodes_file:
                json.dump(
                    self._feature_collection(properties={"_id": "n1"}, coordinates=[-122.1, 47.1]),
                    nodes_file,
                )

            # A dangling reference nothing reported as unplaceable means a
            # preceding pass broke the graph.
            with self.assertRaises(DatasetValidationError) as raised:
                OSWSanitization._verify_node_references(
                    {"edges": [edges_path], "nodes": [nodes_path]},
                    {"jobId": "", "files": [], "removedFiles": []},
                )

            self.assertIn("no longer exists", str(raised.exception))

    def test_rounding_modes_asset_diverges_between_the_two_modes(self):
        results = {}
        for mode in (ROUND, TRUNCATE):
            with tempfile.TemporaryDirectory() as temp_dir:
                result = OSWSanitization(
                    input_path=str(ASSETS_DIR / "rounding_modes.zip"),
                    output_dir=os.path.join(temp_dir, "output"),
                    config=SanitizationConfig(coordinate_rounding=mode),
                ).sanitize()

                nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")
                with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                    verification = json.load(fixes_file)["verification"]
                results[mode] = (
                    {
                        feature["properties"]["_id"]: feature["geometry"]["coordinates"]
                        for feature in nodes["features"]
                    },
                    verification,
                )

        rounded, truncated = results[ROUND][0], results[TRUNCATE][0]
        # Every one of these coordinates was picked so the modes disagree.
        for node_id in ("node-1", "node-2", "node-3", "node-4"):
            with self.subTest(node=node_id):
                self.assertNotEqual(rounded[node_id], truncated[node_id])

        # 47.65724765 is an exact half: it rounds away from zero, and truncates
        # toward it.
        self.assertEqual(rounded["node-4"][1], 47.6572477)
        self.assertEqual(truncated["node-4"][1], 47.6572476)

        # Nodes and edge endpoints share their source values, so either mode
        # moves them together and the graph survives intact.
        for mode in (ROUND, TRUNCATE):
            with self.subTest(mode=mode):
                self.assertTrue(results[mode][1]["graphIntact"])
                self.assertEqual(results[mode][1]["misplacedReferences"], [])

    def test_null_and_nan_tags_asset_strips_only_the_broken_values(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "null_and_nan_tags.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            self.assertTrue(result.success)
            edges = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            first, second, third = (feature["properties"] for feature in edges["features"])

            # null and NaN tags are gone.
            for tag in ("width", "surface", "incline"):
                with self.subTest(tag=tag):
                    self.assertNotIn(tag, first)

            # Strings that only look null survive verbatim.
            self.assertEqual(second["name"], "None")
            self.assertEqual(second["description"], "null")
            zones = self._read_geojson_from_zip(result.updated_dataset_zip, "zones.geojson")
            self.assertEqual(zones["features"][1]["properties"]["name"], "nan")
            self.assertEqual(zones["features"][1]["properties"]["description"], "n/a")

            # Falsy but meaningful values survive.
            self.assertEqual(third["width"], 0)
            self.assertEqual(third["incline"], 0.0)
            self.assertEqual(third["name"], "")

    def test_broken_tags_are_stripped_from_every_dataset_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "null_and_nan_tags.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            for filename in self._dataset_names(result.updated_dataset_zip):
                payload = self._read_geojson_from_zip(result.updated_dataset_zip, filename)
                for feature in payload["features"]:
                    for tag, value in (feature["properties"] or {}).items():
                        with self.subTest(filename=filename, tag=tag):
                            self.assertIsNotNone(value)
                            if isinstance(value, float):
                                self.assertFalse(math.isnan(value))

            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                fixes = json.load(fixes_file)
            removed = {
                entry["filename"]: {tag["tag"] for tag in entry.get("removedTags", [])}
                for entry in fixes["files"]
            }
            self.assertEqual(removed["edges.geojson"], {"width", "surface", "incline"})
            self.assertEqual(removed["nodes.geojson"], {"tactile_paving"})
            self.assertEqual(removed["points.geojson"], {"amenity"})

    def test_fixes_json_is_strict_json_even_when_nan_was_removed(self):
        def reject_constant(token):
            raise AssertionError(f"fixes.json contains the non-standard token {token}")

        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "null_and_nan_tags.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            with open(result.fixes_json, "r", encoding="utf-8") as fixes_file:
                raw = fixes_file.read()

            # A bare NaN token parses in Python but breaks strict readers.
            fixes = json.loads(raw, parse_constant=reject_constant)
            values = {
                tag["tag"]: tag["value"]
                for entry in fixes["files"]
                for tag in entry.get("removedTags", [])
            }
            self.assertEqual(values["incline"], "NaN")
            self.assertIsNone(values["width"])

    def test_valid_dataset_produces_the_osw_data_bundle(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = os.path.join(temp_dir, "output")
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "passed.zip"), output_dir=output_dir
            ).sanitize()

            self.assertTrue(result.success, result.message)
            self.assertEqual(os.path.basename(result.updated_dataset_zip), "osw_data.zip")
            self.assertTrue(os.path.isfile(result.updated_dataset_zip))
            self.assertTrue(os.path.isfile(result.fixes_json))
            self.assertTrue(os.path.isfile(os.path.join(output_dir, "validation_issues.json")))

            with zipfile.ZipFile(result.updated_dataset_zip, "r") as bundle:
                self.assertEqual(
                    set(bundle.namelist()),
                    {"passed.zip", "fixes.json", "validation_issues.json"},
                )
                # The bundled copies are the real artifacts, not placeholders.
                # A dataset that validates has nothing to report.
                self.assertEqual(
                    json.loads(bundle.read("validation_issues.json")), {"issues": []}
                )
                self.assertIn("verification", json.loads(bundle.read("fixes.json")))
                with tempfile.TemporaryDirectory() as unpacked:
                    bundle.extract("passed.zip", unpacked)
                    with zipfile.ZipFile(os.path.join(unpacked, "passed.zip")) as dataset:
                        self.assertIn("edges.geojson", dataset.namelist())

    def test_invalid_sanitized_dataset_returns_the_validator_issues(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = os.path.join(temp_dir, "output")
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "unresolvable_references.zip"),
                output_dir=output_dir,
            ).sanitize()

            self.assertFalse(result.success)
            self.assertIn("Sanitized dataset is not a valid OSW dataset", result.message)
            self.assertIn("_u_id", result.message)

            # The bundle is still published, so the caller can read what to fix.
            self.assertEqual(os.path.basename(result.updated_dataset_zip), "osw_data.zip")
            with zipfile.ZipFile(result.updated_dataset_zip, "r") as bundle:
                self.assertEqual(
                    set(bundle.namelist()),
                    {"unresolvable_references.zip", "fixes.json", "validation_issues.json"},
                )
                issues = json.loads(bundle.read("validation_issues.json"))["issues"]

            self.assertTrue(issues)
            self.assertEqual(issues[0]["filename"], "edges.geojson")
            self.assertIn("_u_id", json.dumps(issues[0]))

    def test_rounding_that_detaches_an_endpoint_fails_validation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "misplaced_references.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            # The validator enforces that an edge endpoint sits on its node,
            # which the sanitizer only reports under misplacedReferences.
            self.assertFalse(result.success)
            self.assertIn("does not match node", result.message)
            # Still bundled, with the issues describing what to fix.
            with zipfile.ZipFile(result.updated_dataset_zip, "r") as bundle:
                self.assertTrue(json.loads(bundle.read("validation_issues.json"))["issues"])

    def test_tree_leaf_type_mixed_fails_validation(self):
        # python-osw-validation 0.5.1 dropped "mixed" from the points schema's
        # leaf_type enum. The sanitizer leaves the tag alone, so validation
        # of the output rejects it.
        with zipfile.ZipFile(ASSETS_DIR / "passed.zip", "r") as source:
            files = {name: json.loads(source.read(name)) for name in source.namelist()}

        for leaf_type, expect_success in (("broadleaved", True), ("mixed", False)):
            with self.subTest(leaf_type=leaf_type), tempfile.TemporaryDirectory() as temp_dir:
                dataset = json.loads(json.dumps(files))
                dataset["points.geojson"]["features"].append(
                    {
                        "type": "Feature",
                        "properties": {
                            "_id": "point-tree",
                            "natural": "tree",
                            "leaf_type": leaf_type,
                        },
                        "geometry": {
                            "type": "Point",
                            "coordinates": [-122.3120001, 47.6570001],
                        },
                    }
                )
                input_zip = os.path.join(temp_dir, "trees.zip")
                self._write_zip(input_zip, dataset)

                result = OSWSanitization(
                    input_path=input_zip, output_dir=os.path.join(temp_dir, "output")
                ).sanitize()

                self.assertEqual(result.success, expect_success, result.message)
                if not expect_success:
                    self.assertIn("Sanitized dataset is not a valid OSW dataset", result.message)
                    with zipfile.ZipFile(result.updated_dataset_zip, "r") as bundle:
                        issues = json.loads(bundle.read("validation_issues.json"))["issues"]
                    self.assertTrue(
                        any(issue["filename"] == "points.geojson" for issue in issues), issues
                    )
                    self.assertIn("mixed", json.dumps(issues))

    def test_validation_issue_formatting(self):
        self.assertEqual(
            format_issues(
                [
                    {"filename": "edges.geojson", "feature_index": 2, "error_message": ["bad tag"]},
                    {"filename": "nodes.geojson", "error_message": "no index"},
                    {"feature_index": 4, "error_message": ["no filename"]},
                    {"error_message": ["bare"]},
                    "plain string issue",
                ]
            ),
            [
                "edges.geojson (feature 2): bad tag",
                "nodes.geojson: no index",
                "feature 4: no filename",
                "bare",
                "plain string issue",
            ],
        )
        # Repeats collapse, so one broken tag is not reported many times.
        self.assertEqual(
            format_issues([{"error_message": ["same"]}, {"error_message": ["same"]}]),
            ["same"],
        )

    def test_validation_error_message_without_issues(self):
        error = SanitizedDatasetValidationError([])

        self.assertIn("Sanitized dataset is not a valid OSW dataset", str(error))
        self.assertEqual(error.issues, [])

    def test_validation_can_be_switched_off(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = os.path.join(temp_dir, "output")
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "unresolvable_references.zip"),
                output_dir=output_dir,
                validate_output=False,
            ).sanitize()

            # A dataset the validator would reject still sanitizes, and no
            # bundle is published because nothing vouched for it: the result
            # points at the sanitized dataset zip itself.
            self.assertTrue(result.success)
            self.assertEqual(
                os.path.basename(result.updated_dataset_zip), "unresolvable_references.zip"
            )
            self.assertTrue(os.path.isfile(result.fixes_json))
            self.assertFalse(os.path.exists(os.path.join(output_dir, "osw_data.zip")))
            self.assertFalse(
                os.path.exists(os.path.join(output_dir, "validation_issues.json"))
            )

    def test_validate_output_defaults_on_and_is_type_checked(self):
        self.assertTrue(SanitizationConfig().validate_output)
        self.assertTrue(DEFAULT_VALIDATE_OUTPUT)
        with self.assertRaises(TypeError):
            SanitizationConfig(validate_output="yes")

    def test_oversized_geometry_asset_splits_at_the_default_limit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = OSWSanitization(
                input_path=str(ASSETS_DIR / "oversized_geometry.zip"),
                output_dir=os.path.join(temp_dir, "output"),
            ).sanitize()

            self.assertTrue(result.success, result.message)
            edges = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            polygons = self._read_geojson_from_zip(result.updated_dataset_zip, "polygons.geojson")
            nodes = self._read_geojson_from_zip(result.updated_dataset_zip, "nodes.geojson")

            # 2500 vertices at the default limit of 2000 becomes two evenly
            # sized parts sharing the vertex they were cut at — not 2000 + 501,
            # because a short tail collapses into a degenerate sliver.
            self.assertEqual(
                [len(f["geometry"]["coordinates"]) for f in edges["features"]], [1251, 1250]
            )
            self.assertEqual(
                [len(f["geometry"]["coordinates"][0]) - 1 for f in polygons["features"]],
                [1251, 1250],
            )

            node_ids = {f["properties"]["_id"] for f in nodes["features"]}
            self.assertIn("edge-long-split-node-1", node_ids)
            first, second = edges["features"]
            self.assertEqual(first["properties"]["_v_id"], "edge-long-split-node-1")
            self.assertEqual(second["properties"]["_u_id"], "edge-long-split-node-1")

    def test_split_parts_are_evenly_sized(self):
        """A short tail of a smooth curve degenerates once rounded."""
        self.assertEqual(OSWSanitization._chunk_bounds(2500, 2000), [(0, 1251), (1250, 2500)])
        self.assertEqual(OSWSanitization._chunk_bounds(7, 3), [(0, 3), (2, 5), (4, 7)])
        for vertex_count, limit in ((2500, 2000), (2500, 500), (7, 3), (10, 4), (2001, 2000)):
            with self.subTest(vertices=vertex_count, limit=limit):
                bounds = OSWSanitization._chunk_bounds(vertex_count, limit)
                sizes = [end - start for start, end in bounds]
                self.assertTrue(all(size <= limit for size in sizes), sizes)
                # Consecutive spans overlap by exactly the shared vertex, and
                # together they cover the whole run.
                self.assertEqual(bounds[0][0], 0)
                self.assertEqual(bounds[-1][1], vertex_count)
                for left, right in zip(bounds, bounds[1:]):
                    self.assertEqual(left[1] - 1, right[0])
                self.assertLessEqual(max(sizes) - min(sizes), 1)

    def test_supported_filenames_match_the_osw_validator(self):
        self.assertEqual(
            set(OSWSanitization.OSW_DATASET_KEYS), set(validator.OSW_DATASET_FILES)
        )
        for filename in (
            "edges.geojson",
            "nodes.OSW.geojson",
            "seattle.points.geojson",
            "seattle.zones.OSW.geojson",
            "opensidewalks.polygons.geojson",
            "buildings.geojson",
            "readme.txt",
        ):
            with self.subTest(filename=filename):
                self.assertEqual(
                    OSWSanitization._dataset_key_for_filename(filename),
                    validator.dataset_key_for_filename(filename),
                )

    def test_cp1252_encoded_geojson_uses_inmemory_fallback(self):
        payload = self._feature_collection(
            properties={"_id": "edge-1", "name": "Bench \u00a2"},
            coordinates=[-122.1234567, 47.1234567],
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "cp1252.zip")
            output_dir = os.path.join(temp_dir, "output")
            geojson_text = json.dumps(payload, ensure_ascii=False).encode("cp1252")
            with zipfile.ZipFile(input_zip, "w", zipfile.ZIP_DEFLATED) as zip_file:
                zip_file.writestr("edges.geojson", geojson_text)

            result = OSWSanitization(input_path=input_zip, output_dir=output_dir, validate_output=False).sanitize()

            sanitized = self._read_geojson_from_zip(result.updated_dataset_zip, "edges.geojson")
            self.assertEqual(sanitized["features"][0]["properties"]["name"], "Bench \u00a2")

    def test_message_variants(self):
        no_change = {
            "removed_values": False,
            "precision_updates": False,
            "removed_files": False,
        }
        precision = {**no_change, "precision_updates": True}
        removed = {**no_change, "removed_values": True}
        both = {**precision, "removed_values": True}
        compliance = {**no_change, "removed_files": True}

        self.assertEqual(
            OSWSanitization._build_message(no_change),
            "No changes were needed. The dataset is already clean.",
        )
        self.assertEqual(
            OSWSanitization._build_message(precision),
            "Coordinates were standardized for consistency.",
        )
        self.assertEqual(
            OSWSanitization._build_message(removed),
            "Invalid or empty values were removed from the dataset.",
        )
        self.assertEqual(
            OSWSanitization._build_message(both),
            "Dataset was cleaned and coordinates were standardized.",
        )
        self.assertEqual(
            OSWSanitization._build_message(compliance),
            "Dataset was sanitized for OSW compliance.",
        )

    def test_private_helpers_cover_edge_branches(self):
        self.assertEqual(OSWSanitization._feature_id({"properties": {"_id": ""}}, 3), 3)
        self.assertEqual(OSWSanitization._dataset_key_for_filename("city.edges.geojson"), "edges")
        self.assertIsNone(OSWSanitization._dataset_key_for_filename("city.edges.OSW.geojson"))
        self.assertIsNone(OSWSanitization._dataset_key_for_filename("city.buildings.geojson"))
        self.assertEqual(OSWSanitization._describe_non_finite(float("nan")), "NaN")
        self.assertEqual(OSWSanitization._sanitize_coordinates("raw", 0, "coordinates", [], SanitizationConfig()), "raw")

    def test_load_geojson_payload_raises_after_decode_failures(self):
        with patch(
            "builtins.open",
            side_effect=UnicodeDecodeError("utf-8", b"", 0, 1, "bad encoding"),
        ):
            with self.assertRaises(UnicodeDecodeError):
                OSWSanitization._load_geojson_payload("/fake/path.geojson")

    @staticmethod
    def _feature_collection(properties, coordinates, geometry_type="Point"):
        return {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": properties,
                    "geometry": {
                        "type": geometry_type,
                        "coordinates": coordinates,
                    },
                }
            ],
        }

    @staticmethod
    def _line_coordinates(count):
        return [[index, index * 0.01] for index in range(count)]

    @staticmethod
    def _write_zip(zip_path, files):
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for filename, payload in files.items():
                if isinstance(payload, str):
                    zip_file.writestr(filename, payload)
                else:
                    zip_file.writestr(filename, json.dumps(payload, allow_nan=True))

    @staticmethod
    def _dataset_names(zip_path):
        """Names inside the sanitized dataset zip, unwrapping osw_data.zip."""
        with zipfile.ZipFile(zip_path, "r") as zip_file:
            names = zip_file.namelist()
            inner = [name for name in names if name.endswith(".zip")]
            if not inner:
                return names
            with tempfile.TemporaryDirectory() as temp_dir:
                zip_file.extract(inner[0], temp_dir)
                with zipfile.ZipFile(os.path.join(temp_dir, inner[0])) as dataset:
                    return dataset.namelist()

    @staticmethod
    def _read_geojson_from_zip(zip_path, filename):
        with zipfile.ZipFile(zip_path, "r") as zip_file:
            names = zip_file.namelist()
            if filename not in names:
                # A validated run publishes osw_data.zip, with the dataset zip
                # inside it next to the two reports.
                inner = next(name for name in names if name.endswith(".zip"))
                with tempfile.TemporaryDirectory() as temp_dir:
                    zip_file.extract(inner, temp_dir)
                    with zipfile.ZipFile(os.path.join(temp_dir, inner)) as dataset:
                        with dataset.open(filename) as geojson_file:
                            return json.load(geojson_file)
            with zip_file.open(filename) as geojson_file:
                return json.load(geojson_file)



class TestOSWSchemaVersions(unittest.TestCase):
    SCHEMA_URI = "https://sidewalks.washington.edu/opensidewalks/{}/schema.json"

    def _load(self, asset):
        with zipfile.ZipFile(ASSETS_DIR / asset, "r") as source:
            return {name: json.loads(source.read(name)) for name in source.namelist()}

    def _sanitize(self, files, **options):
        """Returns the result, the sanitized files, and the validation issues."""
        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "dataset.zip")
            with zipfile.ZipFile(input_zip, "w", zipfile.ZIP_DEFLATED) as zip_file:
                for name, payload in files.items():
                    zip_file.writestr(name, json.dumps(payload))

            result = OSWSanitization(
                input_path=input_zip, output_dir=os.path.join(temp_dir, "output"), **options
            ).sanitize()
            self.assertIsNotNone(result.updated_dataset_zip, result.message)

            with zipfile.ZipFile(result.updated_dataset_zip, "r") as bundle:
                issues = json.loads(bundle.read("validation_issues.json"))["issues"]
                with bundle.open("dataset.zip") as inner, zipfile.ZipFile(inner) as dataset:
                    sanitized = {
                        name: json.loads(dataset.read(name)) for name in dataset.namelist()
                    }
            return result, sanitized, issues

    def _declare(self, files, version, names=None):
        for name in names or files:
            files[name]["$schema"] = self.SCHEMA_URI.format(version)
        return files

    def test_osw_04_dataset_passes_unchanged(self):
        files = self._load("passed_osw_04.zip")

        result, sanitized, issues = self._sanitize(files)

        self.assertTrue(result.success, result.message)
        self.assertEqual(issues, [])
        self.assertEqual(sanitized, files)

    def test_02_and_03_datasets_still_pass(self):
        # 0.2 has no wood polygons, so the 0.2 run goes without them.
        for version in ("0.2", "0.3"):
            with self.subTest(version=version):
                files = self._declare(self._load("passed.zip"), version)
                if version == "0.2":
                    polygons = files["polygons.geojson"]
                    polygons["features"] = [
                        polygon
                        for polygon in polygons["features"]
                        if polygon["properties"].get("natural") != "wood"
                    ]

                result, sanitized, issues = self._sanitize(files)

                self.assertTrue(result.success, result.message)
                self.assertEqual(issues, [])
                self.assertEqual(sanitized, files)

    def test_splitting_an_04_edge_keeps_its_tags_on_every_part(self):
        files = self._load("passed_osw_04.zip")
        edge = files["edges.geojson"]["features"][0]
        (start_x, start_y), (end_x, end_y) = edge["geometry"]["coordinates"]
        edge["geometry"]["coordinates"] = [
            [
                round(start_x + (end_x - start_x) * index / 8, 7),
                round(start_y + (end_y - start_y) * index / 8, 7),
            ]
            for index in range(9)
        ]

        result, sanitized, _ = self._sanitize(files, max_geometry_vertices=5)

        self.assertTrue(result.success, result.message)
        self.assertEqual(
            sanitized["edges.geojson"]["$schema"], self.SCHEMA_URI.format("0.4")
        )
        parts = [
            feature["properties"]
            for feature in sanitized["edges.geojson"]["features"]
            if feature["properties"]["_id"].startswith("edge-1-part-")
        ]
        self.assertEqual(len(parts), 2)
        references = ("_id", "_u_id", "_v_id")
        expected = {
            key: value for key, value in edge["properties"].items() if key not in references
        }
        for part in parts:
            self.assertEqual(
                {key: value for key, value in part.items() if key not in references}, expected
            )

    def test_fixable_04_asset_loses_only_its_broken_values(self):
        files = self._load("fixable_osw_04.zip")
        # What the asset was derived from, so the two differ only by the fixes.
        expected = self._load("passed_osw_04.zip")
        edges = expected["edges.geojson"]["features"]
        del edges[0]["properties"]["bike_lane:left:width"]
        del edges[0]["properties"]["paved_shoulder:right:width"]
        del edges[1]["properties"]["cross_slope"]
        edges[2]["properties"]["cross_slope"] = 0
        expected["points.geojson"]["features"][0]["geometry"]["coordinates"] = [
            -122.3126104,
            47.6568012,
        ]

        result, sanitized, issues = self._sanitize(files)

        self.assertTrue(result.success, result.message)
        self.assertEqual(issues, [])
        self.assertEqual(sanitized, expected)

    def test_oversized_04_asset_splits_at_the_default_limit(self):
        result, sanitized, _ = self._sanitize(self._load("oversized_geometry_osw_04.zip"))

        self.assertTrue(result.success, result.message)
        parts = sanitized["edges.geojson"]["features"]
        self.assertEqual(
            [len(part["geometry"]["coordinates"]) for part in parts], [1251, 1250]
        )
        for part in parts:
            self.assertEqual(part["properties"]["bike_lane:left"], "yes")
            self.assertEqual(part["properties"]["sidewalk:right"], "separate")

    def test_created_nodes_file_declares_the_04_schema(self):
        files = self._load("missing_nodes_osw_04.zip")
        self.assertNotIn("nodes.geojson", files)

        result, sanitized, _ = self._sanitize(files)

        self.assertTrue(result.success, result.message)
        self.assertEqual(
            sanitized["nodes.geojson"]["$schema"], self.SCHEMA_URI.format("0.4")
        )

    def test_mixing_04_with_an_older_version_fails_validation(self):
        for version in ("0.2", "0.3"):
            with self.subTest(version=version):
                files = self._declare(
                    self._load("passed_osw_04.zip"), version, ["lines.geojson"]
                )

                result, _, issues = self._sanitize(files)

                self.assertFalse(result.success)
                expected = f"{version} in lines.geojson; 0.4 in edges.geojson"
                self.assertIn(expected, result.message)
                self.assertIn(expected, json.dumps(issues))

    def test_04_only_values_fail_in_an_03_dataset(self):
        files = self._declare(self._load("passed_osw_04.zip"), "0.3")

        result, _, issues = self._sanitize(files)

        self.assertFalse(result.success)
        self.assertIn("edges.geojson", {issue["filename"] for issue in issues})

    def test_missing_or_unknown_schema_version_fails_validation(self):
        missing = self._load("passed_osw_04.zip")
        for payload in missing.values():
            del payload["$schema"]
        unknown = self._declare(self._load("passed_osw_04.zip"), "9.9")

        for label, files in (("missing", missing), ("unknown", unknown)):
            with self.subTest(schema=label):
                result, _, issues = self._sanitize(files)

                self.assertFalse(result.success)
                self.assertIn("$schema", result.message)
                self.assertTrue(issues)


class TestPackageVersion(unittest.TestCase):
    """The publish workflow reads version.py, so the three must not drift."""

    def test_version_sources_agree(self):
        repo_root = Path(__file__).resolve().parent.parent
        # Read the one field by hand: tomllib is 3.11+, and this suite runs on
        # 3.10 too.
        with open(repo_root / "pyproject.toml", "r", encoding="utf-8") as pyproject_file:
            match = re.search(r'^version = "([^"]+)"', pyproject_file.read(), re.MULTILINE)
        self.assertIsNotNone(match, "pyproject.toml has no version")
        pyproject_version = match.group(1)

        namespace = {}
        with open(repo_root / "version.py", "r", encoding="utf-8") as version_file:
            exec(version_file.read(), namespace)

        self.assertEqual(pyproject_version, namespace["version"])
        self.assertEqual(pyproject_version, osw_sanitizer_version)

    def test_version_is_documented_in_the_changelog(self):
        repo_root = Path(__file__).resolve().parent.parent
        with open(repo_root / "CHANGELOG.md", "r", encoding="utf-8") as changelog_file:
            changelog = changelog_file.read()

        self.assertIn(f"## {osw_sanitizer_version}", changelog)


class TestSanitizationConfig(unittest.TestCase):
    def test_built_in_defaults(self):
        config_defaults = SanitizationConfig()

        self.assertEqual(config_defaults.coordinate_precision, 7)
        self.assertEqual(config_defaults.coordinate_rounding, ROUND)
        self.assertEqual(DEFAULT_COORDINATE_PRECISION, 7)
        self.assertEqual(DEFAULT_COORDINATE_ROUNDING, ROUND)

    def test_config_is_immutable(self):
        with self.assertRaises(Exception):
            SanitizationConfig().coordinate_precision = 3

    def test_config_reaches_the_sanitizer(self):
        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"_id": "n1"},
                    "geometry": {"type": "Point", "coordinates": [-122.126, 47.124]},
                }
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            input_zip = os.path.join(temp_dir, "config.zip")
            with zipfile.ZipFile(input_zip, "w", zipfile.ZIP_DEFLATED) as zip_file:
                zip_file.writestr("nodes.geojson", json.dumps(payload))

            result = OSWSanitization(
                input_path=input_zip,
                output_dir=os.path.join(temp_dir, "output"),
                config=SanitizationConfig(validate_output=False, coordinate_precision=2, coordinate_rounding=TRUNCATE),
            ).sanitize()

            with zipfile.ZipFile(result.updated_dataset_zip, "r") as zip_file:
                sanitized = json.loads(zip_file.read("nodes.geojson"))
            self.assertEqual(
                sanitized["features"][0]["geometry"]["coordinates"], [-122.12, 47.12]
            )


if __name__ == "__main__":
    unittest.main()
