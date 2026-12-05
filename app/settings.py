"""Environment parsing only. Nothing else reads os.environ."""
import os
from dataclasses import dataclass
from urllib.parse import quote


def _int(name: str, default: int, minimum: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(value, minimum)


def _hosts(name: str) -> frozenset[str]:
    raw = os.environ.get(name, "")
    return frozenset(h.strip().lower().rstrip(".") for h in raw.split(",") if h.strip())


@dataclass(frozen=True)
class Settings:
    order_hold_seconds: int
    webhook_retry_base_seconds: int
    webhook_allowed_hosts: frozenset[str]
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    enable_docs: bool

    @property
    def psycopg_dsn(self) -> str:
        return (
            f"postgresql://{quote(self.db_user, safe='')}:{quote(self.db_password, safe='')}"
            f"@{self.db_host}:{self.db_port}/{quote(self.db_name, safe='')}"
        )

    @property
    def sqlalchemy_url(self) -> str:
        return self.psycopg_dsn.replace("postgresql://", "postgresql+psycopg://", 1)


def load() -> Settings:
    return Settings(
        order_hold_seconds=_int("ORDER_HOLD_SECONDS", 600, 1),
        webhook_retry_base_seconds=_int("WEBHOOK_RETRY_BASE_SECONDS", 2, 0),
        webhook_allowed_hosts=_hosts("WEBHOOK_ALLOWED_HOSTS"),
        db_host=os.environ.get("DB_HOST", "db"),
        db_port=_int("DB_PORT", 5432, 1),
        db_name=os.environ.get("DB_NAME", "gatehouse"),
        db_user=os.environ.get("DB_USER", "gatehouse"),
        db_password=os.environ.get("DB_PASSWORD", ""),
        enable_docs=os.environ.get("ENABLE_DOCS", "0") == "1",
    )


settings = load()
