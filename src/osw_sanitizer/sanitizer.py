import copy
import gc
import json
import math
import os
import shutil
import zipfile
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

import ijson
from python_osw_validation import (
    OSW_DATASET_FILES,
    VERTEX_LIMIT_DATASETS,
    dataset_key_for_filename,
)

from .config import ROUND, SanitizationConfig
from .result import SanitizationResult
from .validation import SanitizedDatasetValidationError, validate_dataset


class DatasetValidationError(Exception):
    """
    Raised when a dataset contains a value that cannot be sanitized into valid
    GeoJSON (e.g. a NaN/Infinity coordinate, or a non-finite property value).
    Carries a human-readable location so the failure message points at the
    offending file, feature, and field.
    """


class OSWSanitization:
    GEOJSON_ENCODINGS = ("utf-8", "utf-8-sig", "cp1252", "latin-1")
    # Supported dataset keys and filename forms are owned by
    # python-osw-validation so the sanitizer keeps exactly the files the
    # validator accepts:
    #   <key>.geojson, *.<key>.geojson,
    #   <key>.OSW.geojson, *.<key>.OSW.geojson
    OSW_DATASET_KEYS = tuple(OSW_DATASET_FILES.keys())

    def __init__(
        self,
        input_path: Optional[str] = None,
        output_dir: Optional[str] = None,
        config: Optional[SanitizationConfig] = None,
        coordinate_precision: Optional[int] = None,
        coordinate_rounding: Optional[str] = None,
        max_geometry_vertices: Optional[int] = None,
        validate_output: Optional[bool] = None,
    ) -> None:
        if config is not None and not isinstance(config, SanitizationConfig):
            raise TypeError("config must be a SanitizationConfig instance.")
        if config is None:
            default_config = SanitizationConfig()
            config = SanitizationConfig(
                coordinate_precision=(
                    default_config.coordinate_precision
                    if coordinate_precision is None
                    else coordinate_precision
                ),
                coordinate_rounding=(
                    default_config.coordinate_rounding
                    if coordinate_rounding is None
                    else coordinate_rounding
                ),
                max_geometry_vertices=(
                    default_config.max_geometry_vertices
                    if max_geometry_vertices is None
                    else max_geometry_vertices
                ),
                validate_output=(
                    default_config.validate_output
                    if validate_output is None
                    else validate_output
                ),
            )
        self.input_path = input_path
        self.output_dir = output_dir
        self.config = config

    def sanitize(self) -> SanitizationResult:
        return self._sanitize_dataset(self.input_path, self.output_dir, self.config)

    @classmethod
    def sanitize_dataset(
        cls,
        input_zip_path: str,
        output_dir: str,
        config: Optional[SanitizationConfig] = None,
    ) -> Dict[str, Any]:
        return cls._sanitize_dataset(input_zip_path, output_dir, config or SanitizationConfig()).to_dict()

    @classmethod
    def _sanitize_dataset(
        cls,
        input_zip_path: Optional[str],
        output_dir: Optional[str],
        config: SanitizationConfig,
    ) -> SanitizationResult:
        """
        Sanitize a dataset zip and create a sanitized zip plus a fixes json.
        """
        try:
            if not input_zip_path:
                return cls._failure("Input dataset path is missing")
            if not output_dir:
                return cls._failure("Output directory path is missing")

            if not os.path.isfile(input_zip_path):
                return cls._failure(f"Input dataset not found at path: {input_zip_path}")

            # The sanitizer only accepts OSW dataset ZIP archives. Reject anything
            # else up front so callers get a clear message instead of a
            # BadZipFile surfacing as a generic failure.
            if not input_zip_path.lower().endswith(".zip"):
                return cls._failure(
                    f"Input dataset must be a .zip file: {input_zip_path}"
                )
            if not zipfile.is_zipfile(input_zip_path):
                return cls._failure(
                    f"Input dataset is not a valid zip archive: {input_zip_path}"
                )

            os.makedirs(output_dir, exist_ok=True)
            extraction_dir = os.path.join(output_dir, "extracted")
            sanitized_root_dir = os.path.join(output_dir, "sanitized")
            os.makedirs(extraction_dir, exist_ok=True)
            os.makedirs(sanitized_root_dir, exist_ok=True)

            with zipfile.ZipFile(input_zip_path, "r") as zip_file:
                zip_file.extractall(extraction_dir)

            dataset_root = cls._resolve_dataset_root(extraction_dir)
            fixes: Dict[str, Any] = {
                "jobId": "",
                "files": [],
                "removedFiles": [],
            }
            change_summary = {
                "removed_values": False,
                "precision_updates": False,
                "removed_files": False,
                "added_nodes": False,
                "updated_nodes": False,
                "collapsed_nodes": False,
                "split_geometries": False,
            }
            sanitized_files: Dict[Any, List[str]] = {}

            for current_root, _, files in os.walk(dataset_root):
                relative_root = os.path.relpath(current_root, dataset_root)
                skipped_root = cls._should_skip_relative_path(relative_root)
                sanitized_root = sanitized_root_dir if relative_root == "." else os.path.join(sanitized_root_dir, relative_root)
                if not skipped_root:
                    os.makedirs(sanitized_root, exist_ok=True)

                for filename in sorted(files, key=cls._filename_sort_key):
                    relative_filename = filename if relative_root == "." else os.path.join(relative_root, filename)
                    if skipped_root or cls._should_skip_filename(filename):
                        # macOS packs __MACOSX/, ._ resource forks, and
                        # .DS_Store into zips. They are never part of the
                        # dataset, so drop and log them.
                        fixes["removedFiles"].append(
                            {
                                "filename": relative_filename,
                                "fixType": "macos_metadata_removed",
                                "action": "removed_from_sanitized_output",
                            }
                        )
                        change_summary["removed_files"] = True
                        continue
                    source_path = os.path.join(current_root, filename)
                    target_path = os.path.join(sanitized_root, filename)
                    if not cls._is_supported_osw_filename(filename):
                        fixes["removedFiles"].append(
                            {
                                "filename": relative_filename,
                                "fixType": "unsupported_file_removed",
                                "action": "removed_from_sanitized_output",
                            }
                        )
                        change_summary["removed_files"] = True
                        continue
                    if filename.lower().endswith(".geojson"):
                        file_metadata = cls._sanitize_geojson_file(source_path, target_path, config)
                        sanitized_files.setdefault(
                            cls._dataset_key_for_filename(filename), []
                        ).append(target_path)
                        # Only record files that actually changed; skipping
                        # untouched files keeps fixes.json free of empty entries.
                        removed_tags = file_metadata["removedTags"]
                        precision_updates = file_metadata["precisionUpdates"]
                        split_geometries = file_metadata["splitGeometries"]
                        if removed_tags:
                            change_summary["removed_values"] = True
                        if precision_updates:
                            change_summary["precision_updates"] = True
                        if split_geometries:
                            change_summary["split_geometries"] = True
                        if removed_tags or precision_updates or split_geometries:
                            file_entry: Dict[str, Any] = {"filename": file_metadata["filename"]}
                            if removed_tags:
                                file_entry["removedTags"] = removed_tags
                            if precision_updates:
                                file_entry["precisionUpdates"] = precision_updates
                            if split_geometries:
                                file_entry["splitGeometries"] = split_geometries
                            fixes["files"].append(file_entry)
                    else:
                        shutil.copy2(source_path, target_path)

            # Cross-file pass: every _u_id / _v_id / _w_id must resolve to a
            # node. Missing ones are created in the nodes file, so this can add
            # more nodes than the input carried.
            cls._reconcile_node_references(
                sanitized_root_dir, sanitized_files, fixes, change_summary
            )

            # Duplicate node geometry is allowed, duplicate node ids are not.
            cls._enforce_unique_node_ids(sanitized_files, fixes, change_summary)

            # Nodes describing the same place and tags collapse into one, and
            # every reference to a collapsed node follows the survivor.
            cls._collapse_duplicate_nodes(sanitized_files, fixes, change_summary)

            # Last word: the graph has to be intact after all of the above.
            cls._verify_node_references(sanitized_files, fixes)

            fixes_json_path = os.path.join(output_dir, "fixes.json")
            with open(fixes_json_path, "w", encoding="utf-8") as fixes_file:
                json.dump(fixes, fixes_file, indent=2, ensure_ascii=True, allow_nan=False)

            input_filename = os.path.basename(input_zip_path)
            sanitized_dataset_zip = os.path.join(output_dir, input_filename)
            cls._create_zip_from_directory(sanitized_root_dir, sanitized_dataset_zip)

            if not config.validate_output:
                return SanitizationResult(
                    success=True,
                    message=cls._build_message(change_summary),
                    updated_dataset_zip=sanitized_dataset_zip,
                    fixes_json=fixes_json_path,
                )

            # The bundle is published either way: on success validation_issues
            # is empty, and on failure it carries the issues the caller needs
            # to fix the dataset. Only the result's success and message differ.
            try:
                issues = validate_dataset(sanitized_dataset_zip, config)
                validation_error = None
            except SanitizedDatasetValidationError as exc:
                issues = exc.issues
                validation_error = str(exc)

            validation_issues_path = os.path.join(output_dir, "validation_issues.json")
            with open(validation_issues_path, "w", encoding="utf-8") as issues_file:
                json.dump(
                    {"issues": issues}, issues_file, indent=2, ensure_ascii=True, allow_nan=False
                )

            # The published artifact is the bundle: the sanitized dataset zip
            # travels inside it alongside both reports.
            osw_data_zip = os.path.join(output_dir, "osw_data.zip")
            cls._create_zip_from_files(
                osw_data_zip,
                [sanitized_dataset_zip, fixes_json_path, validation_issues_path],
            )

            return SanitizationResult(
                success=validation_error is None,
                message=validation_error or cls._build_message(change_summary),
                updated_dataset_zip=osw_data_zip,
                fixes_json=fixes_json_path,
            )
        except DatasetValidationError as exc:
            return cls._failure(str(exc))
        except Exception as exc:
            return cls._failure(f"Sanitization failed: {exc}")

    @classmethod
    def _reconcile_node_references(
        cls,
        sanitized_root_dir: str,
        sanitized_files: Dict[Any, List[str]],
        fixes: Dict[str, Any],
        change_summary: Dict[str, bool],
    ) -> None:
        """
        Make every node reference resolvable. Edges carry `_u_id` / `_v_id`
        (the first and last vertex of the LineString); zones carry a `_w_id`
        array (one id per ring vertex). A reference that no node declares is
        not repointed: the referenced id is authoritative, so a node with that
        exact `_id` is created at the coordinate the reference implies.
        """
        node_paths = sanitized_files.get("nodes", [])
        referencing_paths = [
            (path, roles)
            for key, roles in (("edges", ("_u_id", "_v_id")), ("zones", ("_w_id",)))
            for path in sanitized_files.get(key, [])
        ]
        if not referencing_paths:
            return

        node_ids = cls._collect_node_ids(node_paths)
        generated_nodes: List[Dict[str, Any]] = []

        for path, roles in referencing_paths:
            added, unresolved = cls._add_missing_referenced_nodes(
                path, roles, node_ids, generated_nodes
            )
            if added or unresolved:
                entry = cls._fixes_entry(fixes, os.path.basename(path))
                if added:
                    entry.setdefault("addedNodeReferences", []).extend(added)
                if unresolved:
                    entry.setdefault("unresolvedReferences", []).extend(unresolved)

        if not generated_nodes:
            return

        change_summary["added_nodes"] = True
        if node_paths:
            nodes_path = node_paths[0]
            cls._append_features(nodes_path, generated_nodes)
        else:
            nodes_path = os.path.join(sanitized_root_dir, "nodes.geojson")
            cls._write_feature_collection(
                nodes_path, generated_nodes, cls._dataset_schema(sanitized_files)
            )
            sanitized_files.setdefault("nodes", []).append(nodes_path)

        cls._fixes_entry(fixes, os.path.basename(nodes_path)).setdefault(
            "addedNodes", []
        ).extend(
            {
                "featureId": node["properties"]["_id"],
                "fixType": "missing_node_created",
                "action": "added_feature",
            }
            for node in generated_nodes
        )

    @classmethod
    def _enforce_unique_node_ids(
        cls,
        sanitized_files: Dict[Any, List[str]],
        fixes: Dict[str, Any],
        change_summary: Dict[str, bool],
    ) -> None:
        """
        Duplicate node geometry is allowed; duplicate `_id`s are not, since a
        reference has to name exactly one node. A repeated `_id` on an
        identical node is dropped, and on a differing node is reassigned a
        free id — the first node to claim an id keeps it, so every existing
        reference stays pointed at the same node.
        """
        node_paths = sanitized_files.get("nodes", [])
        if not node_paths:
            return

        used_ids = set(cls._collect_node_ids(node_paths))
        fingerprints: Dict[str, str] = {}

        for path in node_paths:
            removed: List[Dict[str, Any]] = []
            reassigned: List[Dict[str, Any]] = []

            def transform(feature: Dict[str, Any], feature_index: int) -> List[Dict[str, Any]]:
                properties = feature.get("properties") or {}
                node_id = properties.get("_id")
                if not isinstance(node_id, str) or not node_id:
                    return [feature]

                fingerprint = cls._feature_fingerprint(feature)
                if node_id not in fingerprints:
                    fingerprints[node_id] = fingerprint
                    return [feature]

                if fingerprints[node_id] == fingerprint:
                    removed.append(
                        {
                            "featureIndex": feature_index,
                            "featureId": node_id,
                            "fixType": "duplicate_node_removed",
                            "action": "removed_feature",
                        }
                    )
                    return []

                replacement_id = cls._unique_node_id(node_id, used_ids)
                used_ids.add(replacement_id)
                fingerprints[replacement_id] = fingerprint
                properties["_id"] = replacement_id
                feature["properties"] = properties
                reassigned.append(
                    {
                        "featureIndex": feature_index,
                        "previousId": node_id,
                        "featureId": replacement_id,
                        "fixType": "duplicate_node_id_reassigned",
                        "action": "updated_feature",
                    }
                )
                return [feature]

            cls._stream_transform_geojson(path, transform)

            if removed or reassigned:
                change_summary["updated_nodes"] = True
                entry = cls._fixes_entry(fixes, os.path.basename(path))
                if removed:
                    entry.setdefault("removedNodes", []).extend(removed)
                if reassigned:
                    entry.setdefault("reassignedNodeIds", []).extend(reassigned)

    @classmethod
    def _verify_node_references(
        cls,
        sanitized_files: Dict[Any, List[str]],
        fixes: Dict[str, Any],
    ) -> None:
        """
        Final check that the network graph is intact: every `_u_id` / `_v_id` /
        `_w_id` resolves to a node that still exists after the nodes were
        created, re-ided, and collapsed.

        A reference the sanitizer already reported as unplaceable stays a
        finding. Any other dangling reference means a preceding pass broke the
        graph, which fails the run rather than shipping a broken dataset.
        """
        node_coordinates = cls._collect_node_ids(sanitized_files.get("nodes", []))
        node_ids = set(node_coordinates)
        unplaceable = cls._unplaceable_reference_ids(fixes)

        reference_count = 0
        dangling: List[Dict[str, Any]] = []
        misplaced: List[Dict[str, Any]] = []

        for key, roles in (("edges", ("_u_id", "_v_id")), ("zones", ("_w_id",))):
            for path in sanitized_files.get(key, []):
                filename = os.path.basename(path)
                for feature_index, feature in cls._iter_features(path):
                    for role in roles:
                        for reference_id, coordinate in cls._reference_coordinates(feature, role):
                            if not isinstance(reference_id, str) or not reference_id:
                                continue
                            reference_count += 1
                            if reference_id not in node_ids:
                                if reference_id not in unplaceable:
                                    raise DatasetValidationError(
                                        f"{filename}: feature {feature_index} property "
                                        f"'{role}' points at node '{reference_id}', which "
                                        f"no longer exists"
                                    )
                                dangling.append(
                                    {
                                        "filename": filename,
                                        "featureIndex": feature_index,
                                        "property": role,
                                        "referenceId": reference_id,
                                        "finding": "reference_not_resolvable",
                                    }
                                )
                                continue
                            if coordinate is not None and not cls._same_coordinate(
                                node_coordinates.get(reference_id), coordinate
                            ):
                                misplaced.append(
                                    {
                                        "filename": filename,
                                        "featureIndex": feature_index,
                                        "property": role,
                                        "referenceId": reference_id,
                                        "finding": "node_away_from_referencing_vertex",
                                    }
                                )

        fixes["verification"] = {
            "nodeCount": len(node_ids),
            "referenceCount": reference_count,
            "graphIntact": not dangling,
            "danglingReferences": dangling,
            "misplacedReferences": misplaced,
        }

    @staticmethod
    def _unplaceable_reference_ids(fixes: Dict[str, Any]) -> Any:
        unplaceable = set()
        for entry in fixes["files"]:
            for unresolved in entry.get("unresolvedReferences", []):
                reference_id = unresolved.get("referenceId")
                if isinstance(reference_id, str) and reference_id:
                    unplaceable.add(reference_id)
        return unplaceable

    @staticmethod
    def _same_coordinate(left: Any, right: Any) -> bool:
        if not isinstance(left, list) or not isinstance(right, list):
            return False
        if len(left) < 2 or len(right) < 2:
            return False
        return all(
            Decimal(str(left_value)) == Decimal(str(right_value))
            for left_value, right_value in zip(left[:2], right[:2])
        )

    @classmethod
    def _collapse_duplicate_nodes(
        cls,
        sanitized_files: Dict[Any, List[str]],
        fixes: Dict[str, Any],
        change_summary: Dict[str, bool],
    ) -> None:
        """
        Nodes that share their coordinates and tags describe the same place, so
        they are collapsed into the first one to appear. Every reference to a
        collapsed node is repointed at the survivor.
        """
        node_paths = sanitized_files.get("nodes", [])
        if not node_paths:
            return

        survivors: Dict[str, str] = {}
        collapsed: Dict[str, str] = {}
        for path in node_paths:
            for _, feature in cls._iter_features(path):
                node_id = (feature.get("properties") or {}).get("_id")
                if not isinstance(node_id, str) or not node_id:
                    continue
                fingerprint = cls._node_fingerprint(feature)
                survivor_id = survivors.setdefault(fingerprint, node_id)
                if survivor_id != node_id:
                    collapsed[node_id] = survivor_id

        if not collapsed:
            return

        change_summary["collapsed_nodes"] = True
        for path in node_paths:
            removed: List[Dict[str, Any]] = []

            def transform(feature: Dict[str, Any], feature_index: int) -> List[Dict[str, Any]]:
                node_id = (feature.get("properties") or {}).get("_id")
                if node_id not in collapsed:
                    return [feature]
                removed.append(
                    {
                        "featureIndex": feature_index,
                        "featureId": node_id,
                        "collapsedInto": collapsed[node_id],
                        "fixType": "duplicate_node_collapsed",
                        "action": "removed_feature",
                    }
                )
                return []

            cls._stream_transform_geojson(path, transform)
            if removed:
                cls._fixes_entry(fixes, os.path.basename(path)).setdefault(
                    "collapsedNodes", []
                ).extend(removed)

        cls._repoint_references(sanitized_files, collapsed, fixes)

    @classmethod
    def _repoint_references(
        cls,
        sanitized_files: Dict[Any, List[str]],
        collapsed: Dict[str, str],
        fixes: Dict[str, Any],
    ) -> None:
        for key, roles in (("edges", ("_u_id", "_v_id")), ("zones", ("_w_id",))):
            for path in sanitized_files.get(key, []):
                updated: List[Dict[str, Any]] = []

                def transform(feature: Dict[str, Any], feature_index: int) -> List[Dict[str, Any]]:
                    properties = feature.get("properties") or {}
                    for role in roles:
                        value = properties.get(role)
                        if isinstance(value, str) and value in collapsed:
                            properties[role] = collapsed[value]
                            updated.append(
                                cls._reference_update_log(
                                    feature, feature_index, role, value, collapsed[value]
                                )
                            )
                        elif isinstance(value, list):
                            for index, reference_id in enumerate(value):
                                if isinstance(reference_id, str) and reference_id in collapsed:
                                    value[index] = collapsed[reference_id]
                                    updated.append(
                                        cls._reference_update_log(
                                            feature,
                                            feature_index,
                                            role,
                                            reference_id,
                                            collapsed[reference_id],
                                        )
                                    )
                    return [feature]

                cls._stream_transform_geojson(path, transform)
                if updated:
                    cls._fixes_entry(fixes, os.path.basename(path)).setdefault(
                        "updatedReferences", []
                    ).extend(updated)

    @classmethod
    def _reference_update_log(
        cls,
        feature: Dict[str, Any],
        feature_index: int,
        role: str,
        previous_id: str,
        replacement_id: str,
    ) -> Dict[str, Any]:
        return {
            "featureIndex": feature_index,
            "featureId": cls._feature_id(feature, feature_index),
            "property": role,
            "previousReferenceId": previous_id,
            "referenceId": replacement_id,
            "fixType": "collapsed_node_reference_updated",
            "action": "updated_feature",
        }

    @classmethod
    def _node_fingerprint(cls, feature: Dict[str, Any]) -> str:
        """Identity of a node's place and tags, ignoring its `_id`."""
        properties = {
            key: value
            for key, value in (feature.get("properties") or {}).items()
            if key != "_id"
        }
        return cls._feature_fingerprint({"properties": properties, "geometry": feature.get("geometry")})

    @staticmethod
    def _unique_node_id(node_id: str, used_ids: Any) -> str:
        suffix = 1
        candidate = f"{node_id}-{suffix}"
        while candidate in used_ids:
            suffix += 1
            candidate = f"{node_id}-{suffix}"
        return candidate

    @classmethod
    def _feature_fingerprint(cls, feature: Dict[str, Any]) -> str:
        """Canonical text for a feature, so identical nodes compare equal."""
        return json.dumps(
            {
                "properties": feature.get("properties") or {},
                "geometry": feature.get("geometry") or {},
            },
            sort_keys=True,
            ensure_ascii=True,
            default=lambda value: format(value, "f") if isinstance(value, Decimal) else str(value),
        )

    @classmethod
    def _collect_node_ids(cls, node_paths: List[str]) -> Dict[str, Any]:
        node_ids: Dict[str, Any] = {}
        for path in node_paths:
            for _, feature in cls._iter_features(path):
                node_id = (feature.get("properties") or {}).get("_id")
                if isinstance(node_id, str) and node_id:
                    node_ids.setdefault(node_id, cls._point_coordinates(feature))
        return node_ids

    @classmethod
    def _add_missing_referenced_nodes(
        cls,
        path: str,
        roles: Any,
        node_ids: Dict[str, Any],
        generated_nodes: List[Dict[str, Any]],
    ) -> Any:
        """
        Rewrite ``path`` in place, creating a node for every dangling
        reference. Returns the created and unresolvable reference logs.
        """
        added: List[Dict[str, Any]] = []
        unresolved: List[Dict[str, Any]] = []

        def transform(feature: Dict[str, Any], feature_index: int) -> List[Dict[str, Any]]:
            properties = feature.get("properties") or {}
            for role in roles:
                references = cls._reference_coordinates(feature, role)
                for reference_id, coordinate in references:
                    if not isinstance(reference_id, str) or not reference_id:
                        unresolved.append(
                            {
                                "featureIndex": feature_index,
                                "featureId": cls._feature_id(feature, feature_index),
                                "property": role,
                                "fixType": "reference_id_missing",
                                "action": "left_unchanged",
                            }
                        )
                        continue
                    if reference_id in node_ids:
                        continue
                    if coordinate is None:
                        unresolved.append(
                            {
                                "featureIndex": feature_index,
                                "featureId": cls._feature_id(feature, feature_index),
                                "property": role,
                                "referenceId": reference_id,
                                "fixType": "reference_coordinate_unknown",
                                "action": "left_unchanged",
                            }
                        )
                        continue
                    node_ids[reference_id] = coordinate
                    generated_nodes.append(cls._node_feature(reference_id, coordinate))
                    added.append(
                        {
                            "featureIndex": feature_index,
                            "featureId": cls._feature_id(feature, feature_index),
                            "property": role,
                            "referenceId": reference_id,
                            "fixType": "missing_node_created",
                            "action": "added_node",
                        }
                    )
            del properties
            return [feature]

        cls._stream_transform_geojson(path, transform)
        return added, unresolved

    @classmethod
    def _reference_coordinates(cls, feature: Dict[str, Any], role: str) -> List[Any]:
        """
        Pair each reference id with the coordinate a created node would take:
        `_u_id` / `_v_id` are the first and last vertex of the edge, and the
        n-th `_w_id` is the n-th vertex of the zone's outer ring.
        """
        properties = feature.get("properties") or {}
        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates")

        if role in ("_u_id", "_v_id"):
            if role not in properties:
                return []
            vertices = coordinates if cls._is_vertex_list(coordinates) else None
            if not vertices:
                return [(properties.get(role), None)]
            return [(properties.get(role), vertices[0] if role == "_u_id" else vertices[-1])]

        if role == "_w_id":
            reference_ids = properties.get(role)
            if not isinstance(reference_ids, list):
                return []
            vertices = cls._ring_vertices(coordinates)
            # A closed ring repeats its first vertex; ids are per distinct
            # vertex, so only an exact count match can be trusted for mapping.
            if vertices and len(vertices) > 1 and vertices[0] == vertices[-1]:
                vertices = vertices[:-1]
            if len(vertices) != len(reference_ids):
                vertices = []
            return [
                (reference_id, vertices[index] if vertices else None)
                for index, reference_id in enumerate(reference_ids)
            ]

        return []

    @classmethod
    def _ring_vertices(cls, coordinates: Any) -> List[Any]:
        if not isinstance(coordinates, list) or not coordinates:
            return []
        if cls._is_vertex_list(coordinates):
            return coordinates
        return cls._ring_vertices(coordinates[0])

    @staticmethod
    def _is_vertex_list(coordinates: Any) -> bool:
        return (
            isinstance(coordinates, list)
            and bool(coordinates)
            and all(OSWSanitization._is_coordinate(item) for item in coordinates)
        )

    @staticmethod
    def _is_coordinate(value: Any) -> bool:
        return (
            isinstance(value, list)
            and len(value) >= 2
            and all(isinstance(item, (int, float, Decimal)) for item in value[:2])
        )

    @staticmethod
    def _point_coordinates(feature: Dict[str, Any]) -> Any:
        geometry = feature.get("geometry") or {}
        return geometry.get("coordinates")

    @staticmethod
    def _node_feature(node_id: str, coordinate: Any) -> Dict[str, Any]:
        return {
            "type": "Feature",
            "properties": {"_id": node_id},
            "geometry": {"type": "Point", "coordinates": list(coordinate)},
        }

    @staticmethod
    def _fixes_entry(fixes: Dict[str, Any], filename: str) -> Dict[str, Any]:
        for entry in fixes["files"]:
            if entry["filename"] == filename:
                return entry
        entry = {"filename": filename}
        fixes["files"].append(entry)
        return entry

    @classmethod
    def _sanitize_geojson_file(
        cls,
        source_path: str,
        target_path: str,
        config: SanitizationConfig,
    ) -> Dict[str, Any]:
        file_metadata = {
            "filename": os.path.basename(source_path),
            "removedTags": [],
            "precisionUpdates": [],
            "splitGeometries": [],
        }

        try:
            try:
                cls._stream_sanitize_geojson(source_path, target_path, file_metadata, config)
            except (UnicodeDecodeError, ijson.JSONError):
                # Fallback for non-UTF-8 encodings (e.g. cp1252) or files ijson
                # cannot stream (e.g. literal NaN tokens). Pay the memory cost
                # rather than failing. Output is reopened with "w" so any partial
                # streamed content is truncated and fully rewritten.
                file_metadata["removedTags"].clear()
                file_metadata["precisionUpdates"].clear()
                file_metadata["splitGeometries"].clear()
                cls._inmemory_sanitize_geojson(source_path, target_path, file_metadata, config)
        except DatasetValidationError as exc:
            # Prefix the offending filename so the failure message identifies
            # exactly where the invalid value lives.
            raise DatasetValidationError(f"{file_metadata['filename']}: {exc}") from exc

        gc.collect()
        return file_metadata

    @classmethod
    def _stream_sanitize_geojson(
        cls,
        source_path: str,
        target_path: str,
        file_metadata: Dict[str, Any],
        config: SanitizationConfig,
    ) -> None:
        """
        Stream-parse the input geojson and stream-write the sanitized output so
        peak memory stays bounded by the size of the largest single feature
        rather than the entire FeatureCollection.
        """
        with open(source_path, "rb") as source_file, open(
            target_path, "w", encoding="utf-8"
        ) as sanitized_geojson:
            events = iter(ijson.parse(source_file, use_float=True))
            sanitized_geojson.write("{")

            prefix, event, value = next(events)
            if event != "start_map":
                raise ijson.JSONError("Top-level geojson is not an object")

            first_top_key = True
            feature_index = -1

            for prefix, event, value in events:
                if event == "end_map" and prefix == "":
                    break
                if event != "map_key" or prefix != "":
                    raise ijson.JSONError(f"Unexpected event at root: {event}")

                key = value
                if not first_top_key:
                    sanitized_geojson.write(",")
                first_top_key = False
                sanitized_geojson.write(json.dumps(key, ensure_ascii=True))
                sanitized_geojson.write(":")

                if key == "features":
                    array_event = next(events)
                    if array_event[1] != "start_array":
                        raise ijson.JSONError("'features' is not an array")
                    sanitized_geojson.write("[")
                    first_feature = True

                    for prefix, event, value in events:
                        if event == "end_array":
                            break
                        feature = cls._build_value_from_events(events, prefix, event, value)
                        feature_index += 1
                        sanitized_features = cls._sanitize_feature(
                            feature, feature_index, file_metadata, config
                        )

                        for sanitized_feature in sanitized_features:
                            if not first_feature:
                                sanitized_geojson.write(",")
                            first_feature = False
                            cls._stream_json_with_decimal(sanitized_feature, sanitized_geojson)
                        del feature

                    sanitized_geojson.write("]")
                else:
                    prefix, event, value = next(events)
                    built = cls._build_value_from_events(events, prefix, event, value)
                    cls._stream_json_with_decimal(built, sanitized_geojson)
                    del built

            sanitized_geojson.write("}")

    @classmethod
    def _build_value_from_events(cls, events, prefix: str, event: str, value: Any) -> Any:
        if event in ("null", "boolean", "integer", "double", "number", "string"):
            return value
        if event == "start_map":
            result: Dict[str, Any] = {}
            for prefix, event, value in events:
                if event == "end_map":
                    return result
                if event != "map_key":
                    raise ijson.JSONError(f"Unexpected event in map: {event}")
                key = value
                next_prefix, next_event, next_value = next(events)
                result[key] = cls._build_value_from_events(events, next_prefix, next_event, next_value)
            return result
        if event == "start_array":
            result_list: List[Any] = []
            for prefix, event, value in events:
                if event == "end_array":
                    return result_list
                result_list.append(cls._build_value_from_events(events, prefix, event, value))
            return result_list
        raise ijson.JSONError(f"Unexpected event: {event}")

    @classmethod
    def _sanitize_feature_inplace(
        cls,
        feature: Dict[str, Any],
        feature_index: int,
        file_metadata: Dict[str, Any],
        config: SanitizationConfig,
    ) -> None:
        properties = feature.get("properties") or {}
        sanitized_properties = {}
        for tag, value in properties.items():
            if cls._should_remove_value(value):
                file_metadata["removedTags"].append(
                    {
                        "featureIndex": feature_index,
                        "tag": tag,
                        # A bare NaN token would make fixes.json unparseable
                        # by strict JSON readers, so it is logged as text.
                        "value": cls._loggable_value(value),
                    }
                )
                continue
            if isinstance(value, float) and not math.isfinite(value):
                # NaN/None are removed above; a remaining non-finite value
                # (Infinity/-Infinity) cannot be serialized to valid JSON.
                raise DatasetValidationError(
                    f"feature {feature_index} property '{tag}' has a non-finite value "
                    f"({cls._describe_non_finite(value)})"
                )
            sanitized_properties[tag] = value
        feature["properties"] = sanitized_properties

        geometry = feature.get("geometry")
        if geometry and "coordinates" in geometry:
            geometry["coordinates"] = cls._sanitize_coordinates(
                geometry["coordinates"],
                feature_index,
                "coordinates",
                file_metadata["precisionUpdates"],
                config,
            )

    @classmethod
    def _inmemory_sanitize_geojson(
        cls,
        source_path: str,
        target_path: str,
        file_metadata: Dict[str, Any],
        config: SanitizationConfig,
    ) -> None:
        payload = cls._load_geojson_payload(source_path)
        features = payload.get("features", [])
        sanitized_features = []
        for feature_index, feature in enumerate(features):
            sanitized_features.extend(
                cls._sanitize_feature(feature, feature_index, file_metadata, config)
            )
        payload["features"] = sanitized_features
        with open(target_path, "w", encoding="utf-8") as sanitized_geojson:
            cls._stream_json_with_decimal(payload, sanitized_geojson)
        del payload

    @classmethod
    def _sanitize_feature(
        cls,
        feature: Dict[str, Any],
        feature_index: int,
        file_metadata: Dict[str, Any],
        config: SanitizationConfig,
    ) -> List[Dict[str, Any]]:
        cls._sanitize_feature_inplace(feature, feature_index, file_metadata, config)
        return cls._split_oversized_geometry(feature, feature_index, file_metadata, config)

    @classmethod
    def _split_oversized_geometry(
        cls,
        feature: Dict[str, Any],
        feature_index: int,
        file_metadata: Dict[str, Any],
        config: SanitizationConfig,
    ) -> List[Dict[str, Any]]:
        """
        Break a line or polygon carrying more vertices than the limit into
        consecutive parts, each within it. Parts share a boundary vertex, so a
        split line stays connected end to end.
        """
        dataset_key = cls._dataset_key_for_filename(file_metadata["filename"])
        if dataset_key not in VERTEX_LIMIT_DATASETS:
            return [feature]

        geometry = feature.get("geometry") or {}
        geometry_type = geometry.get("type")
        coordinates = geometry.get("coordinates")
        vertex_count = cls._geometry_vertex_count(geometry)
        if vertex_count <= config.max_geometry_vertices:
            return [feature]

        original_id = cls._feature_id(feature, feature_index)
        if geometry_type == "LineString":
            parts = cls._split_line(feature, coordinates, config.max_geometry_vertices)
        elif geometry_type == "Polygon":
            parts = cls._split_polygon(feature, coordinates, config.max_geometry_vertices)
        else:
            parts = []

        if not parts:
            # Multi-ring polygons and other geometry types have no split that
            # preserves what they describe, so they are reported untouched.
            file_metadata["splitGeometries"].append(
                {
                    "featureIndex": feature_index,
                    "featureId": original_id,
                    "vertexCount": vertex_count,
                    "maxGeometryVertices": config.max_geometry_vertices,
                    "fixType": "oversized_geometry_not_split",
                    "action": "left_unchanged",
                }
            )
            return [feature]

        split_node_ids = cls._set_split_ids(parts, feature, original_id, geometry_type)
        file_metadata["splitGeometries"].append(
            {
                "featureIndex": feature_index,
                "featureId": original_id,
                "vertexCount": vertex_count,
                "maxGeometryVertices": config.max_geometry_vertices,
                "partCount": len(parts),
                "partIds": [cls._feature_id(part, feature_index) for part in parts],
                "generatedNodeIds": split_node_ids,
                "fixType": "oversized_geometry_split",
                "action": "split_feature",
            }
        )
        return parts

    @staticmethod
    def _chunk_bounds(vertex_count: int, max_vertices: int) -> List[Any]:
        """
        Cut a run of vertices into consecutive spans that overlap by one, each
        within ``max_vertices``.

        The spans are evenly sized rather than greedily filled: packing each
        span to the limit leaves a tail of whatever remains, and a short tail
        of a smooth curve collapses into a degenerate sliver once coordinates
        are rounded.
        """
        span_count = -(-(vertex_count - 1) // (max_vertices - 1))
        edges = [
            round(index * (vertex_count - 1) / span_count) for index in range(span_count + 1)
        ]
        return [(edges[index], edges[index + 1] + 1) for index in range(span_count)]

    @classmethod
    def _split_line(
        cls, feature: Dict[str, Any], coordinates: Any, max_vertices: int
    ) -> List[Dict[str, Any]]:
        if not isinstance(coordinates, list) or len(coordinates) < 2:
            return []

        parts: List[Dict[str, Any]] = []
        # Consecutive parts share the vertex they were cut at, so the line
        # stays continuous across the cut.
        for start_index, end_index in cls._chunk_bounds(len(coordinates), max_vertices):
            part = copy.deepcopy(feature)
            part["geometry"]["coordinates"] = coordinates[start_index:end_index]
            parts.append(part)
        return parts

    @classmethod
    def _split_polygon(
        cls, feature: Dict[str, Any], coordinates: Any, max_vertices: int
    ) -> List[Dict[str, Any]]:
        if not isinstance(coordinates, list) or len(coordinates) != 1:
            # Holes cannot be carried into the parts, so a polygon with
            # interior rings is left alone.
            return []
        ring = coordinates[0]
        if not isinstance(ring, list) or len(ring) < 4:
            return []

        vertices = ring[:-1] if ring[0] == ring[-1] else list(ring)
        parts: List[Dict[str, Any]] = []
        for start_index, end_index in cls._chunk_bounds(len(vertices), max_vertices):
            chunk = vertices[start_index:end_index]
            if len(chunk) < 3:
                # Too few vertices to close into a ring: fold them into the
                # part before rather than emit a degenerate one.
                if parts:
                    previous = parts[-1]["geometry"]["coordinates"][0]
                    previous[-1:] = chunk + [previous[0]]
                continue
            part = copy.deepcopy(feature)
            part["geometry"]["coordinates"] = [chunk + [chunk[0]]]
            parts.append(part)
        return parts

    @classmethod
    def _set_split_ids(
        cls,
        parts: List[Dict[str, Any]],
        original_feature: Dict[str, Any],
        original_id: Any,
        geometry_type: str,
    ) -> List[str]:
        """
        Give every part its own `_id`, and for split edges rewire `_u_id` /
        `_v_id` through generated node ids. The nodes themselves are created by
        the reference reconciliation pass, at the coordinates these ids imply.
        """
        original_properties = original_feature.get("properties") or {}
        split_node_ids = [
            f"{original_id}-split-node-{number}" for number in range(1, len(parts))
        ]

        for index, part in enumerate(parts, start=1):
            properties = part.setdefault("properties", {})
            part_id = f"{original_id}-part-{index}"
            if "_id" in properties:
                properties["_id"] = part_id
            if "id" in part:
                part["id"] = part_id

        if geometry_type != "LineString":
            return []
        if "_u_id" not in original_properties and "_v_id" not in original_properties:
            return []

        for index, part in enumerate(parts):
            properties = part["properties"]
            if "_u_id" in original_properties:
                properties["_u_id"] = (
                    original_properties.get("_u_id") if index == 0 else split_node_ids[index - 1]
                )
            if "_v_id" in original_properties:
                properties["_v_id"] = (
                    original_properties.get("_v_id")
                    if index == len(parts) - 1
                    else split_node_ids[index]
                )
        return split_node_ids

    @classmethod
    def _geometry_vertex_count(cls, geometry: Dict[str, Any]) -> int:
        """Count vertices the way the OSW validator does."""
        geometry_type = (geometry or {}).get("type")
        coordinates = (geometry or {}).get("coordinates")
        if geometry_type == "LineString":
            return len(coordinates) if isinstance(coordinates, list) else 0
        if geometry_type == "Polygon":
            if not isinstance(coordinates, list):
                return 0
            return sum(cls._ring_vertex_count(ring) for ring in coordinates)
        return 0

    @staticmethod
    def _ring_vertex_count(ring: Any) -> int:
        if not isinstance(ring, list) or not ring:
            return 0
        if len(ring) > 1 and ring[0] == ring[-1]:
            return len(ring) - 1
        return len(ring)

    @classmethod
    def _sanitize_coordinates(
        cls,
        coordinates: Any,
        feature_index: int,
        coordinate_path: str,
        precision_updates: List[Dict[str, Any]],
        config: SanitizationConfig,
    ) -> Any:
        if isinstance(coordinates, list):
            sanitized_coordinates = []
            for index, item in enumerate(coordinates):
                child_path = f"{coordinate_path}[{index}]"
                sanitized_coordinates.append(
                    cls._sanitize_coordinates(item, feature_index, child_path, precision_updates, config)
                )
            return sanitized_coordinates

        if isinstance(coordinates, (int, float)):
            if isinstance(coordinates, float) and not math.isfinite(coordinates):
                raise DatasetValidationError(
                    f"feature {feature_index} has a non-finite coordinate "
                    f"({cls._describe_non_finite(coordinates)}) at {coordinate_path}"
                )
            normalized, changed, original_text, updated_text = cls._normalize_coordinate(
                float(coordinates), config.coordinate_precision, config.coordinate_rounding
            )
            if changed:
                precision_updates.append(
                    {
                        "featureIndex": feature_index,
                        "coordinatePath": coordinate_path,
                        "original": original_text,
                        "updated": updated_text,
                        "precision": config.coordinate_precision,
                        "rounding": config.coordinate_rounding,
                    }
                )
            return normalized

        return coordinates

    @classmethod
    def _normalize_coordinate(
        cls, value: float, precision: int = 7, rounding: str = ROUND
    ) -> Any:
        decimal_value = Decimal(str(value))
        original_text = format(decimal_value, "f")
        original_fraction = original_text.partition(".")[2]

        # Coordinates within the configured precision keep their original
        # precision; never pad with trailing zeros. Only longer fractions are
        # shortened, to bound file size: rounded to the nearest value with
        # halves away from zero, or truncated toward zero.
        if len(original_fraction) <= precision:
            return decimal_value, False, original_text, original_text

        shortened_decimal = decimal_value.quantize(
            Decimal(1).scaleb(-precision),
            rounding=ROUND_HALF_UP if rounding == ROUND else ROUND_DOWN,
        )
        normalized_decimal = cls._strip_trailing_zeros(shortened_decimal)
        updated_text = format(normalized_decimal, "f")
        return normalized_decimal, True, original_text, updated_text

    @staticmethod
    def _strip_trailing_zeros(value: Decimal) -> Decimal:
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return Decimal(text)

    @staticmethod
    def _feature_id(feature: Dict[str, Any], feature_index: int) -> Any:
        properties = feature.get("properties") or {}
        feature_id = properties.get("_id", feature.get("id", feature_index))
        return feature_index if feature_id in (None, "") else feature_id

    @classmethod
    def _should_remove_value(cls, value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, float) and math.isnan(value):
            return True
        return False

    @classmethod
    def _loggable_value(cls, value: Any) -> Any:
        if isinstance(value, float) and not math.isfinite(value):
            return cls._describe_non_finite(value)
        return value

    @staticmethod
    def _describe_non_finite(value: float) -> str:
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"

    @staticmethod
    def _resolve_dataset_root(extraction_dir: str) -> str:
        children = os.listdir(extraction_dir)
        if len(children) == 1:
            candidate = os.path.join(extraction_dir, children[0])
            if os.path.isdir(candidate):
                return candidate
        return extraction_dir

    @staticmethod
    def _create_zip_from_files(zip_path: str, file_paths: List[str]) -> None:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for file_path in file_paths:
                zip_file.write(file_path, os.path.basename(file_path))

    @staticmethod
    def _create_zip_from_directory(source_dir: str, zip_path: str) -> None:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for current_root, _, files in os.walk(source_dir):
                for filename in files:
                    file_path = os.path.join(current_root, filename)
                    arcname = os.path.relpath(file_path, source_dir)
                    zip_file.write(file_path, arcname)

    @staticmethod
    def _build_message(change_summary: Dict[str, bool]) -> str:
        removed_values = change_summary["removed_values"]
        precision_updates = change_summary["precision_updates"]
        other_updates = (
            change_summary.get("removed_files", False)
            or change_summary.get("added_nodes", False)
            or change_summary.get("updated_nodes", False)
            or change_summary.get("collapsed_nodes", False)
            or change_summary.get("split_geometries", False)
        )
        if other_updates:
            return "Dataset was sanitized for OSW compliance."
        if removed_values and precision_updates:
            return "Dataset was cleaned and coordinates were standardized."
        if precision_updates:
            return "Coordinates were standardized for consistency."
        if removed_values:
            return "Invalid or empty values were removed from the dataset."
        return "No changes were needed. The dataset is already clean."

    @staticmethod
    def _failure(message: str) -> SanitizationResult:
        return SanitizationResult(success=False, message=message)

    @staticmethod
    def _should_skip_filename(filename: str) -> bool:
        return filename.startswith("._") or filename == ".DS_Store"

    @staticmethod
    def _should_skip_relative_path(relative_path: str) -> bool:
        return relative_path == "__MACOSX" or relative_path.startswith("__MACOSX" + os.sep)

    @classmethod
    def _is_supported_osw_filename(cls, filename: str) -> bool:
        return cls._dataset_key_for_filename(filename) is not None

    @classmethod
    def _dataset_key_for_filename(cls, filename: str) -> Any:
        return dataset_key_for_filename(filename)

    @classmethod
    def _filename_sort_key(cls, filename: str) -> Any:
        dataset_key = cls._dataset_key_for_filename(filename)
        dataset_order = {key: order for order, key in enumerate(cls.OSW_DATASET_KEYS)}
        return (dataset_order.get(dataset_key, 99), filename)

    @classmethod
    def _iter_features(cls, path: str) -> Any:
        """
        Yield ``(index, feature)`` from a sanitized geojson without holding the
        whole FeatureCollection in memory. Numbers stay Decimal so coordinate
        text round-trips unchanged.
        """
        with open(path, "rb") as source_file:
            events = iter(ijson.parse(source_file))
            feature_index = -1
            for prefix, event, value in events:
                if event == "start_array" and prefix == "features":
                    for prefix, event, value in events:
                        if event == "end_array":
                            return
                        feature_index += 1
                        yield feature_index, cls._build_value_from_events(
                            events, prefix, event, value
                        )
                    return

    @classmethod
    def _stream_transform_geojson(
        cls, path: str, transform: Any, extra_features: Optional[List[Dict[str, Any]]] = None
    ) -> None:
        """
        Rewrite ``path`` feature by feature through ``transform``, which
        returns the features to keep, then append ``extra_features``. The
        output is staged next to the source and swapped in, so a failure
        mid-stream leaves the original intact.
        """
        staged_path = f"{path}.sanitizing"
        with open(path, "rb") as source_file, open(
            staged_path, "w", encoding="utf-8"
        ) as target_file:
            events = iter(ijson.parse(source_file))
            target_file.write("{")

            prefix, event, value = next(events)
            if event != "start_map":
                raise ijson.JSONError("Top-level geojson is not an object")

            first_top_key = True
            feature_index = -1
            for prefix, event, value in events:
                if event == "end_map" and prefix == "":
                    break
                if event != "map_key" or prefix != "":
                    raise ijson.JSONError(f"Unexpected event at root: {event}")

                key = value
                if not first_top_key:
                    target_file.write(",")
                first_top_key = False
                target_file.write(json.dumps(key, ensure_ascii=True))
                target_file.write(":")

                if key == "features":
                    if next(events)[1] != "start_array":
                        raise ijson.JSONError("'features' is not an array")
                    target_file.write("[")
                    first_feature = True
                    for prefix, event, value in events:
                        if event == "end_array":
                            break
                        feature = cls._build_value_from_events(events, prefix, event, value)
                        feature_index += 1
                        for transformed in transform(feature, feature_index):
                            if not first_feature:
                                target_file.write(",")
                            first_feature = False
                            cls._stream_json_with_decimal(transformed, target_file)
                        del feature
                    for extra_feature in extra_features or []:
                        if not first_feature:
                            target_file.write(",")
                        first_feature = False
                        cls._stream_json_with_decimal(extra_feature, target_file)
                    target_file.write("]")
                else:
                    prefix, event, value = next(events)
                    built = cls._build_value_from_events(events, prefix, event, value)
                    cls._stream_json_with_decimal(built, target_file)
                    del built

            target_file.write("}")

        os.replace(staged_path, path)
        gc.collect()

    @classmethod
    def _append_features(cls, path: str, features: List[Dict[str, Any]]) -> None:
        cls._stream_transform_geojson(
            path, lambda feature, index: [feature], extra_features=features
        )

    @classmethod
    def _write_feature_collection(
        cls, path: str, features: List[Dict[str, Any]], schema: Optional[str] = None
    ) -> None:
        payload: Dict[str, Any] = {}
        # A created file has to declare the same $schema as the dataset it
        # joins, or the validator rejects it.
        if schema:
            payload["$schema"] = schema
        payload["type"] = "FeatureCollection"
        payload["features"] = features
        with open(path, "w", encoding="utf-8") as target_file:
            cls._stream_json_with_decimal(payload, target_file)

    @classmethod
    def _dataset_schema(cls, sanitized_files: Dict[Any, List[str]]) -> Optional[str]:
        """The `$schema` the dataset's own files declare, if any."""
        for paths in sanitized_files.values():
            for path in paths:
                schema = cls._read_schema(path)
                if schema:
                    return schema
        return None

    @staticmethod
    def _read_schema(path: str) -> Optional[str]:
        try:
            with open(path, "rb") as source_file:
                for prefix, event, value in ijson.parse(source_file):
                    if prefix == "$schema" and event == "string":
                        return value
                    if prefix == "features" and event == "start_array":
                        break
        except (OSError, ijson.JSONError):
            return None
        return None

    @classmethod
    def _load_geojson_payload(cls, source_path: str) -> Dict[str, Any]:
        last_error = None
        for encoding in cls.GEOJSON_ENCODINGS:
            try:
                with open(source_path, "r", encoding=encoding) as geojson_file:
                    return json.load(geojson_file)
            except UnicodeDecodeError as exc:
                last_error = exc
                continue
        raise last_error or UnicodeDecodeError("utf-8", b"", 0, 1, "Unable to decode GeoJSON file")

    @classmethod
    def _stream_json_with_decimal(cls, value: Any, file_handle) -> None:
        """
        Serialize ``value`` directly to ``file_handle`` without materializing
        the whole JSON document as a Python string. This keeps peak memory
        bounded for large geojson payloads where the previous string-builder
        approach could allocate multiple gigabytes.
        """
        write = file_handle.write
        if isinstance(value, dict):
            write("{")
            first = True
            for key, item in value.items():
                if not first:
                    write(",")
                first = False
                write(json.dumps(key, ensure_ascii=True))
                write(":")
                cls._stream_json_with_decimal(item, file_handle)
            write("}")
            return
        if isinstance(value, list):
            write("[")
            first = True
            for item in value:
                if not first:
                    write(",")
                first = False
                cls._stream_json_with_decimal(item, file_handle)
            write("]")
            return
        if isinstance(value, Decimal):
            write(format(value, "f"))
            return
        write(json.dumps(value, ensure_ascii=True, allow_nan=False))


SanitizationProcessor = OSWSanitization
