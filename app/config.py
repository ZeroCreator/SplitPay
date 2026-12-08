import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    access_password: str
    secret_key: str
    database_path: Path
    cookie_secure: bool = False

    @classmethod
    def from_environment(cls) -> "Settings":
        access_password = os.environ.get("SPLITPAY_ACCESS_PASSWORD", "")
        secret_key = os.environ.get("SPLITPAY_SECRET_KEY", "")
        if not access_password or not secret_key:
            raise RuntimeError(
                "Укажите SPLITPAY_ACCESS_PASSWORD и SPLITPAY_SECRET_KEY перед запуском."
            )
        if any(
            value.startswith("<") and value.endswith(">")
            for value in (access_password, secret_key)
        ):
            raise RuntimeError(
                "Замените примеры значений в настройках на собственные секреты."
            )
        if len(access_password) < 12:
            raise RuntimeError(
                "SPLITPAY_ACCESS_PASSWORD должен содержать не менее 12 символов."
            )
        if len(secret_key) < 32 or secret_key == access_password:
            raise RuntimeError(
                "SPLITPAY_SECRET_KEY должен быть отдельным секретом длиной не менее 32 символов."
            )

        return cls(
            access_password=access_password,
            secret_key=secret_key,
            database_path=Path(
                os.environ.get("SPLITPAY_DATABASE_PATH", "data/splitpay.sqlite3")
            ),
            cookie_secure=os.environ.get("SPLITPAY_COOKIE_SECURE", "false").lower()
            == "true",
        )
