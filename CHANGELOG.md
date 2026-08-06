# Changelog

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
