"""Validation of the sanitized dataset, using python-osw-validation.

The sanitizer's own passes cannot tell whether the result satisfies the OSW
schema, so the sanitized zip is handed to the validator before it is published.
Issue shape follows the validator: ``{'filename', 'feature_index',
'error_message': [...]}``.
"""

from typing import Any, Dict, Iterable, List, Optional

from python_osw_validation import OSWValidation
from python_osw_validation.config import ValidationConfig

from .config import SanitizationConfig


DEFAULT_MAX_ISSUES = 20
INVALID_SANITIZED_DATASET_ERROR = "Sanitized dataset is not a valid OSW dataset."
UNKNOWN_VALIDATION_ERROR = "The OSW validator reported the dataset as invalid."


class SanitizedDatasetValidationError(Exception):
    """
    Raised when the sanitized dataset fails OSW validation. Carries the
    validator's per-feature issues so a caller can report them as they are.
    """

    def __init__(self, issues: Optional[Iterable[Any]] = None) -> None:
        self.issues: List[Any] = list(issues or [])
        self.messages: List[str] = format_issues(self.issues)
        super().__init__(format_validation_error(self.issues))


def validation_config(config: Optional[SanitizationConfig] = None) -> ValidationConfig:
    """
    Judge the output by the same settings it was sanitized with, so the
    validator holds the dataset to the limits that produced it.

    Zero-length lines are always preserved by the sanitizer, so the validator
    is told to allow them rather than relying on its default.
    """
    config = config or SanitizationConfig()
    return ValidationConfig(
        coordinate_precision=config.coordinate_precision,
        max_geometry_vertices=config.max_geometry_vertices,
        allow_zero_length_lines=True,
    )


def validate_dataset(
    zip_path: str,
    config: Optional[SanitizationConfig] = None,
    max_issues: int = DEFAULT_MAX_ISSUES,
) -> List[Any]:
    """
    Validate a sanitized dataset zip, returning the validator's issues.

    Raises:
        SanitizedDatasetValidationError: if the validator rejects the dataset.
    """
    result = OSWValidation(
        zipfile_path=str(zip_path), config=validation_config(config)
    ).validate(max_errors=max_issues)

    issues = list(result.issues or [])
    if not result.is_valid:
        raise SanitizedDatasetValidationError(
            issues or [{"error_message": message} for message in (result.errors or [])]
        )
    return issues


def format_issues(issues: Optional[Iterable[Any]]) -> List[str]:
    """Render validator issues as unique, human-readable lines."""
    lines: List[str] = []
    for issue in issues or []:
        location = _issue_location(issue) if isinstance(issue, dict) else ""
        for message in _issue_messages(issue):
            line = f"{location}: {message}" if location else message
            if line not in lines:
                lines.append(line)
    return lines


def format_validation_error(issues: Optional[Iterable[Any]]) -> str:
    lines = format_issues(issues)
    if not lines:
        return f"{INVALID_SANITIZED_DATASET_ERROR} {UNKNOWN_VALIDATION_ERROR}"
    details = "\n".join(f"- {line}" for line in lines)
    return f"{INVALID_SANITIZED_DATASET_ERROR}\n{details}"


def _issue_location(issue: Dict[str, Any]) -> str:
    filename = issue.get("filename")
    feature_index = issue.get("feature_index")
    if filename and feature_index is not None:
        return f"{filename} (feature {feature_index})"
    if filename:
        return str(filename)
    if feature_index is not None:
        return f"feature {feature_index}"
    return ""


def _issue_messages(issue: Any) -> List[str]:
    if not isinstance(issue, dict):
        return [str(issue)] if issue else []
    message = issue.get("error_message")
    if isinstance(message, str):
        return [message]
    if isinstance(message, (list, tuple)):
        return [str(item) for item in message if item]
    return []
