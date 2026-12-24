# Changelog

## 0.3.0 - 2026-12-24

- Added support for OSW schema 0.4 by bumping `python-osw-validation` from
  `0.5.2` to `0.6.0`. Datasets declaring OSW 0.2, 0.3, or 0.4 are now supported,
  and 0.2 and 0.3 datasets keep working as before.
- Output validation follows the validator's version rules:
  - Each file is validated against the version its `$schema` declares. A missing
    or unknown version is checked against 0.4 and fails with a `$schema` error.
  - A dataset mixing 0.4 files with 0.2 or 0.3 files fails validation. The
    sanitizer never changes a `$schema`, so it reports the mix rather than
    repairing it.
- Added test datasets for OSW 0.4 (`passed_osw_04`, `fixable_osw_04`,
  `missing_nodes_osw_04`, `oversized_geometry_osw_04`) and for the version rules
  (`mixed_schema_versions`, `osw_04_values_in_03`, `unknown_schema_version`),
  with tests covering all three schema versions.

## 0.2.2 - 2026-12-22

### Breaking

- Bumped `python-osw-validation` from `0.5.0` to `0.5.2`. Supported filenames
  still come from the validator, so the sanitizer follows its changes:
  - The `<key>.OSW.geojson` and `*.<key>.OSW.geojson` filename forms are no
    longer supported. Such files are now dropped from the output and recorded
    under `removedFiles` with `fixType: unsupported_file_removed`. Rename them to
    `<key>.geojson` or `*.<key>.geojson` to keep them.
  - The points schema no longer allows `leaf_type: "mixed"`; the allowed values
    are `broadleaved`, `leafless`, and `needleleaved`. The sanitizer does not
    change `leaf_type`, so a dataset carrying `"mixed"` now fails output
    validation.
- Updated the filename tests for the removed `.OSW.geojson` forms, and added a
  test that a tree point with `leaf_type: "mixed"` fails output validation.

## 0.2.1 - 2026-08-12

- Added configurable `max_geometry_vertices`, default `2000`, matching the OSW validator. Line and polygon features in `edges`, `lines`, `polygons`, and `zones` carrying more vertices are split into consecutive `<id>-part-<n>` parts within the limit.
- Added geometry splitting behavior:
  - Cutting lines into runs that share the vertex they were cut at, so no vertex is lost.
  - Turning each cut in an edge into a `<id>-split-node-<n>`, rewiring `_u_id` and `_v_id` through it, with the nodes materialized by the reference pass at the coordinates those ids imply.
  - Cutting polygon rings into runs, each closed back on itself into its own ring of at least three vertices.
  - Sizing parts evenly rather than packing them to the limit, so 2500 vertices at a limit of 2000 becomes 1251 + 1250. Packing leaves a short tail, and a few vertices off a smooth curve collapse into a degenerate sliver once coordinates are rounded.
  - Leaving a polygon with interior rings unsplit, since no split carries its holes, and reporting it instead.
  - Counting vertices the way the validator counts them: every LineString coordinate, and every ring vertex except the repeated closing one.
- Added `fixes.json` reporting for split geometries under `splitGeometries`, with `oversized_geometry_split` and `oversized_geometry_not_split` fix types.
- Added `DEFAULT_MAX_GEOMETRY_VERTICES` to the package API and a `max_geometry_vertices` constructor argument on `OSWSanitization`.
- Added an `oversized_geometry` test dataset, a 2500-vertex edge and a 2500-vertex ring, both split at the default limit.
- Updated output validation to run with the sanitizer's own settings rather than `coordinate_precision` alone, passing `max_geometry_vertices` through and allowing zero-length lines, so output is judged by the limits that produced it.
- Fixed a `nodes.geojson` created for a dataset that arrived without one carrying no `$schema`, which the validator rejected. It now inherits the `$schema` the dataset's own files declare.

## 0.2.0 - 2026-08-06

Configuration is now code-only, geometry splitting and zero-length-edge removal
are gone, and sanitization ends by validating its own output.

### Breaking

Upgrading from `0.1.x` needs attention if you:

- **Pass `max_geometry_vertices` or `allow_zero_length_lines`** to
  `SanitizationConfig` or `OSWSanitization` — both are removed and now raise
  `TypeError`. Drop the arguments; edges are never split and zero-length edges
  are always preserved.
- **Depend on coordinates being truncated** — they are rounded now, so a
  coordinate can differ from `0.1.x` output in its last digit. Pass
  `coordinate_rounding="truncate"` to keep the old values.
- **Read `splitEdges` or `removedEdges` from `fixes.json`** — neither is
  emitted any more.
- **Consume `updated_dataset_zip` as the dataset** — it now points at
  `osw_data.zip`, which contains the sanitized dataset ZIP alongside
  `fixes.json` and `validation_issues.json`. Unwrap one level, or pass
  `validate_output=False` to get the dataset ZIP directly as before.
- **Treat a `success=False` run as having produced nothing** — a
  validator-rejected dataset still publishes `osw_data.zip`, with the issues in
  `validation_issues.json`.

### Added

- Node reference reconciliation across files. `_u_id` / `_v_id` (edges) and
  `_w_id` (zones) that no node declares get a node created with that exact
  `_id`, at the coordinate the reference implies, logged as
  `addedNodeReferences` / `addedNodes`. A nodes file is created when the dataset
  has none. References whose coordinate cannot be determined are logged under
  `unresolvedReferences` instead of being guessed at.
- Unique node id enforcement. An `_id` repeated on an identical node is dropped
  (`duplicate_node_removed`); on a differing node it is reassigned the next free
  `<id>-<n>` (`duplicate_node_id_reassigned`). The first claimant keeps the id,
  so existing references stay valid.
- Duplicate node collapsing. Nodes sharing coordinates and tags (ignoring
  `_id`) collapse into the first of them (`collapsedNodes`), and references to
  a collapsed node are repointed at the survivor (`updatedReferences`).
  Comparison runs after rounding, so nodes differing only below the precision
  limit collapse as well; nodes at the same place with different tags stay.
- A graph verification pass writing a `verification` block into `fixes.json`:
  `graphIntact`, `nodeCount`, `referenceCount`, `danglingReferences`, and
  `misplacedReferences`. A dangling reference not previously reported as
  unplaceable raises `DatasetValidationError` rather than shipping a broken
  dataset.
- Output validation with `python-osw-validation`, run after sanitization. Both
  outcomes publish `osw_data.zip` — bundling the sanitized dataset ZIP,
  `fixes.json`, and `validation_issues.json` — and `updated_dataset_zip` points
  at that bundle. A dataset that validates gets `success=True` and an empty
  issues file; a rejected one gets `success=False`, the validator's issues
  rendered into the message, and those same issues in
  `validation_issues.json`. The new `osw_sanitizer.validation` module exports
  `SanitizedDatasetValidationError`, `validate_dataset`, and `format_issues`.
- The `coordinate_rounding` config option, `"round"` (default) or `"truncate"`,
  with `ROUND`, `TRUNCATE`, `COORDINATE_ROUNDING_MODES`, and
  `DEFAULT_COORDINATE_ROUNDING` exported. `precisionUpdates` entries record the
  mode used.
- The `validate_output` config option (default `True`) to sanitize without the
  validation gate or the bundle.
- ZIP-only input checks, run before any output directory is created: inputs
  without a `.zip` extension fail with `Input dataset must be a .zip file`, and
  `.zip` inputs that are not archives with `Input dataset is not a valid zip
  archive`.
- macOS packaging metadata removals are now logged. `__MACOSX/` entries, `._*`
  resource forks, and `.DS_Store` are recorded under `removedFiles` with
  `fixType: macos_metadata_removed` instead of being dropped silently.
- `python-osw-validation==0.5.0` as a dependency, and as the source of truth for
  supported dataset filenames: keys come from `OSW_DATASET_FILES` and matching
  delegates to `dataset_key_for_filename`, covering `<key>.geojson`,
  `*.<key>.geojson`, `<key>.OSW.geojson`, and `*.<key>.OSW.geojson`.
- `tests/dataset_builder.py`, the committed generator for the six-file OSW test
  datasets, with its zips checked into `tests/assets`: `passed`, `failure`,
  `missing_references`, `unresolvable_references`, `precision_and_duplicates`,
  `collapsible_nodes`, `misplaced_references`, `rounding_modes`,
  `null_and_nan_tags`, `cleanup`, plus the invalid inputs. The datasets are OSW
  0.3 schema-valid: every file carries `$schema` and tags come from the
  schema's own vocabularies.

### Changed

- Coordinate precision handling now rounds, half away from zero, instead of
  truncating. `-122.123456789` becomes `-122.1234568` rather than
  `-122.1234567`. Pass `coordinate_rounding="truncate"` for the old behavior.

### Removed

- `DEFAULT_MAX_GEOMETRY_VERTICES`, the `max_geometry_vertices` config option,
  and all oversized-edge splitting: features are never split, and `fixes.json`
  no longer emits `splitEdges`. `tests/assets/oversized_edge.zip` is gone.
- `DEFAULT_ALLOW_ZERO_LENGTH_LINES`, the `allow_zero_length_lines` config
  option, and zero-length edge removal: those edges are always preserved, and
  `fixes.json` no longer emits `removedEdges`.
- Environment and `.env` configuration. Options are passed in code only, and
  `python-dotenv` is no longer a dependency.

### Fixed

- `fixes.json` emitted a bare `NaN` token for a removed NaN tag, which made the
  file unparseable by strict JSON readers. The value is logged as the string
  `"NaN"`, and the writer uses `allow_nan=False` so it cannot regress.

## 0.1.1

- Bumped package version for PyPI republish after initial `0.1.0` release.
- Made `pyproject.toml` the single hardcoded version source.

## 0.1.0

- Added [#4091](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/4091): initial `osw-sanitizer` Python package.
- Added public package API:
  - `OSWSanitization`
  - `SanitizationConfig`
  - `SanitizationResult`
  - `SanitizationProcessor` compatibility alias.
- Added configurable sanitizer behavior:
  - `coordinate_precision`, default `7`.
  - `max_geometry_vertices`, default `2000`.
  - `allow_zero_length_lines`, default `False`.
- Added OSW dataset sanitization support for:
  - Removing JSON `null` and numeric `NaN` property values.
  - Preserving string null-like values such as `"None"`, `"null"`, `"nan"`, `"n/a"`, and `"na"`.
  - Truncating coordinates to the configured precision.
  - Removing unsupported non-OSW files from sanitized output.
  - Removing zero-length edge `LineString` features when `allow_zero_length_lines=False`.
  - Preserving zero-length edge `LineString` features when `allow_zero_length_lines=True`.
  - Splitting edge `LineString` features exceeding `max_geometry_vertices`.
  - Generating intermediate split nodes when needed.
  - Rewiring `_u_id` and `_v_id` references for split edges.
- Added `fixes.json` reporting for:
  - Removed tags.
  - Coordinate precision updates.
  - Unsupported file removals.
  - Removed zero-length edges.
  - Split oversized edges.
  - Generated split nodes.
- Added package setup files:
  - `pyproject.toml`
  - `setup.py`
  - `requirements.txt`
  - `MANIFEST.in`
  - `version.py`
- Added package metadata, MIT license, typed package marker, and GitHub Actions unit test workflow.
- Expanded package documentation with API usage, configuration, supported files, output artifacts, and development instructions.
- Added unit tests for package API and sanitizer behavior.
- Added sample dataset ZIPs under `tests/assets`.
- Added coverage configuration with a 90% minimum threshold.
- Updated GitHub Actions to run tests with coverage enforcement.
- Updated GitHub Actions to upload timestamped test result logs to Azure Blob Storage.
- Added TestPyPI and production PyPI publishing workflows.
- Added README badges and explicit unit test / coverage commands.
