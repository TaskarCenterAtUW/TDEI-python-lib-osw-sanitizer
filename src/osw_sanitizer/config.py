from dataclasses import dataclass


ROUND = "round"
TRUNCATE = "truncate"
COORDINATE_ROUNDING_MODES = (ROUND, TRUNCATE)

DEFAULT_COORDINATE_PRECISION = 7
DEFAULT_COORDINATE_ROUNDING = ROUND
DEFAULT_VALIDATE_OUTPUT = True


@dataclass(frozen=True)
class SanitizationConfig:
    """User-configurable sanitization behavior."""

    coordinate_precision: int = DEFAULT_COORDINATE_PRECISION
    # "round" moves a too-long coordinate to the nearest value at the
    # configured precision, halves away from zero; "truncate" drops the extra
    # digits, always moving toward zero.
    coordinate_rounding: str = DEFAULT_COORDINATE_ROUNDING
    # When true, the sanitized dataset is validated with python-osw-validation
    # and the osw_data.zip bundle is published. Turn it off to sanitize without
    # judging the result against the OSW schema.
    validate_output: bool = DEFAULT_VALIDATE_OUTPUT

    def __post_init__(self) -> None:
        if isinstance(self.coordinate_precision, bool) or not isinstance(
            self.coordinate_precision, int
        ):
            raise TypeError("coordinate_precision must be an integer.")
        if self.coordinate_precision < 0:
            raise ValueError("coordinate_precision must be zero or greater.")
        if not isinstance(self.coordinate_rounding, str):
            raise TypeError("coordinate_rounding must be a string.")
        if self.coordinate_rounding not in COORDINATE_ROUNDING_MODES:
            raise ValueError(
                f"coordinate_rounding must be one of {COORDINATE_ROUNDING_MODES}."
            )
        if not isinstance(self.validate_output, bool):
            raise TypeError("validate_output must be a boolean.")
