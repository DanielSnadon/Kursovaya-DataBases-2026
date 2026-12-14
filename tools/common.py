from pathlib import Path
import secrets
from contextlib import contextmanager

import psycopg
from psycopg import sql


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ("01_schema.sql", "02_migration.sql", "03_logic.sql", "04_reports.sql", "05_grants.sql")


def run_sql(connection, name):
    connection.execute((ROOT / "db" / name).read_text(encoding="utf-8"))


@contextmanager
def temporary_database(prefix):
    # Измерения и тесты работают в отдельной БД с уникальным именем.
    # Уже существующие базы и данные не затрагиваются.
    name = f"forge_{prefix}_{secrets.token_hex(5)}"
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield name
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
