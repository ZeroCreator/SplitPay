import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_path: Path
    auth_required: bool = False

    @classmethod
    def from_environment(cls) -> "Settings":
        auth_required_value = os.environ.get("SPLITPAY_AUTH_REQUIRED", "false").strip()
        if auth_required_value.casefold() not in {"true", "false"}:
            raise RuntimeError("SPLITPAY_AUTH_REQUIRED должен быть true или false.")

        return cls(
            database_path=Path(
                os.environ.get("SPLITPAY_DATABASE_PATH", "data/splitpay.sqlite3")
            ),
            auth_required=auth_required_value.casefold() == "true",
        )
