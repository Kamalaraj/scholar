import pytest

from app.core.config import Settings

NEON_POOLED = (
    "postgresql://u:p@ep-blue-1234-pooler.c-9.us-east-2.aws.neon.tech/neondb"
    "?channel_binding=require&sslmode=require"
)


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (NEON_POOLED, "postgresql+psycopg://" + NEON_POOLED.removeprefix("postgresql://")),
        ('"postgres://u:p@h/db"', "postgresql+psycopg://u:p@h/db"),
        ("postgresql+psycopg://u:p@h:5434/db", "postgresql+psycopg://u:p@h:5434/db"),
    ],
)
def test_database_url_uses_psycopg_driver(given: str, expected: str) -> None:
    """Neon and most hosts hand out postgresql:// URLs; SQLAlchemy would pick psycopg2."""
    assert Settings(database_url=given).database_url == expected


def test_migration_url_uses_neon_direct_host() -> None:
    """Alembic must bypass Neon's PgBouncer pooler (transaction mode)."""
    url = Settings(database_url=NEON_POOLED).migration_database_url
    assert url.startswith("postgresql+psycopg://u:p@ep-blue-1234.c-9.us-east-2.aws.neon.tech/")
    assert "-pooler" not in url
    assert url.endswith("?channel_binding=require&sslmode=require")


def test_migration_url_unchanged_without_pooler() -> None:
    local = "postgresql+psycopg://scholar:scholar@localhost:5434/scholar"
    assert Settings(database_url=local).migration_database_url == local
