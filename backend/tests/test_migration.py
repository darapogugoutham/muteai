"""The first Alembic revision creates and removes the four tables."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_initial_migration_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "muteai.db"
    url = f"sqlite+pysqlite:///{database}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))

    command.upgrade(config, "head")
    engine = create_engine(url)
    assert {"users", "jobs", "detected_intervals", "files"} <= set(
        inspect(engine).get_table_names()
    )
    command.check(config)

    command.downgrade(config, "base")
    assert not {"users", "jobs", "detected_intervals", "files"} & set(
        inspect(engine).get_table_names()
    )
    engine.dispose()
