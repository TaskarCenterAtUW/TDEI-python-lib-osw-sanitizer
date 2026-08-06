from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class SanitizationResult:
    success: bool
    message: str
    # After a validated run this is osw_data.zip, which bundles the sanitized
    # dataset zip, fixes.json, and validation_issues.json. With
    # validate_output=False it is the sanitized dataset zip itself.
    updated_dataset_zip: Optional[str] = None
    fixes_json: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
