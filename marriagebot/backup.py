"""Create a consistent backup of the bot's SQLite database."""

from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings


def backup_database(source: str | Path, destination: str | Path) -> Path:
    source_path = Path(source).expanduser()
    destination_path = Path(destination).expanduser()
    if not source_path.is_file():
        raise FileNotFoundError(f"Database not found: {source_path}")

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(source_path))
    dst = sqlite3.connect(str(destination_path))
    try:
        with dst:
            src.backup(dst)
    finally:
        src.close()
        dst.close()
    return destination_path


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(description="Back up the marriage bot database.")
    parser.add_argument(
        "--db",
        default=str(settings.db_path),
        help="Path to the source database (default: configured database).",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Destination file (default: <db-folder>/backups/<name>-<timestamp>.db).",
    )
    args = parser.parse_args(argv)

    source = Path(args.db).expanduser()
    if args.out:
        destination = Path(args.out).expanduser()
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        destination = source.parent / "backups" / f"{source.stem}-{stamp}.db"

    try:
        result = backup_database(source, destination)
    except Exception as exc:  # noqa: BLE001 - CLI should report, not traceback
        print(f"Backup failed: {exc}")
        return 1
    print(f"Backup written to {result}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
