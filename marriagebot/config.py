"""Configuration for the marriage bot.

The bot intentionally keeps configuration small and environment-driven so the
same code works locally and in a container.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DB = _PROJECT_ROOT / "data" / "marriage.db"


def _load_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE lines without overwriting real environment vars."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _load_env_files() -> None:
    # A .env beside the project is the normal case. Also check the current
    # directory so running the bot from elsewhere still works.
    seen: set[Path] = set()
    for candidate in (Path.cwd() / ".env", _PROJECT_ROOT / ".env"):
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        if resolved in seen:
            continue
        seen.add(resolved)
        _load_dotenv(candidate)


@dataclass(frozen=True)
class Settings:
    token: str
    db_path: Path
    prefixes: tuple[str, ...]
    log_level: str

    @classmethod
    def from_env(cls) -> Settings:
        _load_env_files()
        token = (os.environ.get("YAPPER_BOT_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()

        raw_db = os.environ.get("MARRIAGE_DB_PATH", "").strip()
        db_path = Path(raw_db).expanduser() if raw_db else _DEFAULT_DB
        if not db_path.is_absolute():
            db_path = (Path.cwd() / db_path).resolve()

        raw_prefixes = os.environ.get("MARRIAGE_PREFIXES", "/,!")
        prefixes = tuple(part.strip() for part in raw_prefixes.split(",") if part.strip()) or (
            "/",
            "!",
        )

        log_level = os.environ.get("MARRIAGE_LOG_LEVEL", "INFO").strip().upper() or "INFO"
        if log_level not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            log_level = "INFO"

        return cls(token=token, db_path=db_path, prefixes=prefixes, log_level=log_level)

    def __repr__(self) -> str:  # never print the token
        return (
            f"Settings(db_path={str(self.db_path)!r}, prefixes={self.prefixes!r}, "
            f"log_level={self.log_level!r}, token=<redacted>)"
        )
