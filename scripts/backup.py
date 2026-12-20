"""Consistent SQLite snapshot, including committed WAL data."""

import argparse
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import make_url

from app.config.settings import Settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    url = make_url(Settings().database_url)
    if (
        url.get_backend_name() != "sqlite"
        or not url.database
        or url.database == ":memory:"
    ):
        parser.error("Для PostgreSQL используйте pg_dump.")
    source = Path(url.database).resolve()
    if not source.is_file():
        parser.error("SQLite база отсутствует.")
    args.directory.mkdir(parents=True, exist_ok=True)
    target = args.directory / f"studio-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.db"
    target.touch(mode=0o600, exist_ok=False)
    try:
        with (
            sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db,
            sqlite3.connect(target) as backup,
        ):
            db.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Backup integrity check failed")
    except Exception:
        target.unlink(missing_ok=True)
        raise
    print(target)


if __name__ == "__main__":
    main()
