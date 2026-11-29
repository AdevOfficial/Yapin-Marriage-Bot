"""SQLite persistence for the marriage bot.

All writes use short ``BEGIN IMMEDIATE`` transactions. The synchronous sqlite3
calls are wrapped in ``asyncio.to_thread`` by the public async methods so the
bot's event loop is never blocked by disk I/O.
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .domain import (
    DAILY_BASE_POINTS,
    DAILY_MAX_STREAK_BONUS_DAYS,
    DAILY_STREAK_BONUS,
    GIFTS_PER_DAY,
    PROPOSAL_TTL_MINUTES,
    Gift,
    next_utc_midnight,
    parse_iso,
    to_iso,
    utc_day,
    utcnow,
)
from .errors import (
    AlreadyMarried,
    GiftLimitReached,
    NoMarriage,
    NoPendingProposal,
    NotMarriageMember,
    NotProposalProposer,
    NotProposalTarget,
    ProposalConflict,
    ProposalExpired,
    ProposalInactive,
    ProposalNotFound,
)

UTC = timezone.utc


@dataclass(frozen=True)
class Marriage:
    id: str
    server_id: str
    partner_a: str
    partner_b: str
    partner_a_name: str
    partner_b_name: str
    status: str
    married_at: str
    ended_at: str | None
    ended_by: str | None
    affection: int
    gifts: int

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Marriage:
        return cls(
            id=row["id"],
            server_id=row["server_id"],
            partner_a=row["partner_a"],
            partner_b=row["partner_b"],
            partner_a_name=row["partner_a_name"] or "Someone",
            partner_b_name=row["partner_b_name"] or "Someone",
            status=row["status"],
            married_at=row["married_at"],
            ended_at=row["ended_at"],
            ended_by=row["ended_by"],
            affection=int(row["affection"] or 0),
            gifts=int(row["gifts"] or 0),
        )

    def spouse_of(self, user_id: str) -> str | None:
        if user_id == self.partner_a:
            return self.partner_b
        if user_id == self.partner_b:
            return self.partner_a
        return None

    def includes(self, user_id: str) -> bool:
        return user_id in (self.partner_a, self.partner_b)


@dataclass(frozen=True)
class Proposal:
    id: str
    server_id: str
    channel_id: str
    message_id: str | None
    proposer_id: str
    proposer_name: str
    target_id: str
    target_name: str
    status: str
    created_at: str
    expires_at: str
    responded_at: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Proposal:
        return cls(
            id=row["id"],
            server_id=row["server_id"],
            channel_id=row["channel_id"],
            message_id=row["message_id"],
            proposer_id=row["proposer_id"],
            proposer_name=row["proposer_name"] or "Someone",
            target_id=row["target_id"],
            target_name=row["target_name"] or "Someone",
            status=row["status"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            responded_at=row["responded_at"],
        )


@dataclass(frozen=True)
class DailyClaim:
    marriage_id: str
    user_id: str
    last_claim_date: str
    streak: int

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> DailyClaim:
        return cls(
            marriage_id=row["marriage_id"],
            user_id=row["user_id"],
            last_claim_date=row["last_claim_date"],
            streak=int(row["streak"] or 1),
        )


@dataclass(frozen=True)
class ProposalResult:
    proposal: Proposal
    marriage: Marriage | None


@dataclass(frozen=True)
class DailyResult:
    claimed: bool
    points: int
    streak: int
    marriage: Marriage
    next_claim_at: str


@dataclass(frozen=True)
class GiftResult:
    gift: Gift
    recipient_id: str
    marriage: Marriage
    remaining_today: int


_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS marriages (
    id TEXT PRIMARY KEY,
    server_id TEXT NOT NULL,
    partner_a TEXT NOT NULL,
    partner_b TEXT NOT NULL,
    partner_a_name TEXT,
    partner_b_name TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'divorced')),
    married_at TEXT NOT NULL,
    ended_at TEXT,
    ended_by TEXT,
    affection INTEGER NOT NULL DEFAULT 0 CHECK (affection >= 0),
    gifts INTEGER NOT NULL DEFAULT 0 CHECK (gifts >= 0),
    CHECK (partner_a <> partner_b)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_marriages_active_a
    ON marriages(server_id, partner_a) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS ux_marriages_active_b
    ON marriages(server_id, partner_b) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_marriages_server_active
    ON marriages(server_id, status, affection DESC, married_at ASC);

CREATE TRIGGER IF NOT EXISTS trg_marriages_no_overlap_insert
BEFORE INSERT ON marriages
WHEN NEW.status = 'active'
 AND EXISTS (
    SELECT 1 FROM marriages m
    WHERE m.server_id = NEW.server_id
      AND m.status = 'active'
      AND (
          m.partner_a IN (NEW.partner_a, NEW.partner_b)
          OR m.partner_b IN (NEW.partner_a, NEW.partner_b)
      )
 )
BEGIN
    SELECT RAISE(ABORT, 'active_marriage_exists');
END;

CREATE TRIGGER IF NOT EXISTS trg_marriages_no_overlap_update
BEFORE UPDATE OF status, server_id, partner_a, partner_b ON marriages
WHEN NEW.status = 'active'
 AND EXISTS (
    SELECT 1 FROM marriages m
    WHERE m.id <> NEW.id
      AND m.server_id = NEW.server_id
      AND m.status = 'active'
      AND (
          m.partner_a IN (NEW.partner_a, NEW.partner_b)
          OR m.partner_b IN (NEW.partner_a, NEW.partner_b)
      )
 )
BEGIN
    SELECT RAISE(ABORT, 'active_marriage_exists');
END;

CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    server_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    message_id TEXT,
    proposer_id TEXT NOT NULL,
    proposer_name TEXT,
    target_id TEXT NOT NULL,
    target_name TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'accepted', 'declined', 'cancelled', 'expired')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    responded_at TEXT,
    CHECK (proposer_id <> target_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_proposals_pending_proposer
    ON proposals(server_id, proposer_id) WHERE status = 'pending';
CREATE UNIQUE INDEX IF NOT EXISTS ux_proposals_pending_target
    ON proposals(server_id, target_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_proposals_pending_expiry
    ON proposals(status, expires_at);

CREATE TABLE IF NOT EXISTS daily_claims (
    marriage_id TEXT NOT NULL REFERENCES marriages(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    last_claim_date TEXT NOT NULL,
    streak INTEGER NOT NULL DEFAULT 1 CHECK (streak > 0),
    PRIMARY KEY (marriage_id, user_id)
);

CREATE TABLE IF NOT EXISTS gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    marriage_id TEXT NOT NULL REFERENCES marriages(id) ON DELETE CASCADE,
    sender_id TEXT NOT NULL,
    recipient_id TEXT NOT NULL,
    gift_key TEXT NOT NULL,
    gift_label TEXT NOT NULL,
    points INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gifts_marriage_day
    ON gifts(marriage_id, created_at);
CREATE INDEX IF NOT EXISTS idx_gifts_sender_day
    ON gifts(sender_id, created_at);
"""


class Database:
    """Thin, transaction-safe wrapper around the bot's SQLite file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    # ------------------------------------------------------------------ #
    # Connection helpers
    # ------------------------------------------------------------------ #
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            if str(self.path) != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', '1')"
            )
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _active_marriage(conn: sqlite3.Connection, server_id: str, user_id: str) -> Marriage | None:
        row = conn.execute(
            """
            SELECT * FROM marriages
            WHERE server_id = ? AND status = 'active'
              AND (partner_a = ? OR partner_b = ?)
            LIMIT 1
            """,
            (server_id, user_id, user_id),
        ).fetchone()
        return Marriage.from_row(row) if row else None

    @staticmethod
    def _proposal_by_id(conn: sqlite3.Connection, proposal_id: str) -> Proposal | None:
        row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        return Proposal.from_row(row) if row else None

    @staticmethod
    def _expire_pending(
        conn: sqlite3.Connection, now_iso: str, server_id: str | None = None
    ) -> int:
        if server_id is None:
            cur = conn.execute(
                """
                UPDATE proposals
                SET status = 'expired', responded_at = ?
                WHERE status = 'pending' AND expires_at <= ?
                """,
                (now_iso, now_iso),
            )
        else:
            cur = conn.execute(
                """
                UPDATE proposals
                SET status = 'expired', responded_at = ?
                WHERE server_id = ? AND status = 'pending' AND expires_at <= ?
                """,
                (now_iso, server_id, now_iso),
            )
        return int(cur.rowcount or 0)

    @staticmethod
    def _utc(value: datetime | None) -> datetime:
        if value is None:
            return utcnow()
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    async def get_active_marriage(self, server_id: str, user_id: str) -> Marriage | None:
        return await asyncio.to_thread(self._get_active_marriage_sync, server_id, user_id)

    def _get_active_marriage_sync(self, server_id: str, user_id: str) -> Marriage | None:
        with self._read() as conn:
            return self._active_marriage(conn, server_id, user_id)

    async def get_marriage_by_id(self, marriage_id: str) -> Marriage | None:
        return await asyncio.to_thread(self._get_marriage_by_id_sync, marriage_id)

    def _get_marriage_by_id_sync(self, marriage_id: str) -> Marriage | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM marriages WHERE id = ?", (marriage_id,)).fetchone()
            return Marriage.from_row(row) if row else None

    async def get_proposal(self, proposal_id: str) -> Proposal | None:
        return await asyncio.to_thread(self._get_proposal_sync, proposal_id)

    def _get_proposal_sync(self, proposal_id: str) -> Proposal | None:
        with self._read() as conn:
            return self._proposal_by_id(conn, proposal_id)

    async def get_daily_claim(self, marriage_id: str, user_id: str) -> DailyClaim | None:
        return await asyncio.to_thread(self._get_daily_claim_sync, marriage_id, user_id)

    def _get_daily_claim_sync(self, marriage_id: str, user_id: str) -> DailyClaim | None:
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM daily_claims WHERE marriage_id = ? AND user_id = ?",
                (marriage_id, user_id),
            ).fetchone()
            return DailyClaim.from_row(row) if row else None

    async def leaderboard(self, server_id: str, limit: int = 10) -> list[Marriage]:
        return await asyncio.to_thread(self._leaderboard_sync, server_id, limit)

    def _leaderboard_sync(self, server_id: str, limit: int = 10) -> list[Marriage]:
        safe_limit = max(1, min(int(limit), 50))
        with self._read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM marriages
                WHERE server_id = ? AND status = 'active'
                ORDER BY affection DESC, married_at ASC
                LIMIT ?
                """,
                (server_id, safe_limit),
            ).fetchall()
            return [Marriage.from_row(row) for row in rows]

    # ------------------------------------------------------------------ #
    # Proposals
    # ------------------------------------------------------------------ #
    async def create_proposal(
        self,
        *,
        server_id: str,
        channel_id: str,
        proposer_id: str,
        proposer_name: str,
        target_id: str,
        target_name: str,
        ttl_seconds: int = PROPOSAL_TTL_MINUTES * 60,
        now: datetime | None = None,
    ) -> Proposal:
        return await asyncio.to_thread(
            self._create_proposal_sync,
            server_id=server_id,
            channel_id=channel_id,
            proposer_id=proposer_id,
            proposer_name=proposer_name,
            target_id=target_id,
            target_name=target_name,
            ttl_seconds=ttl_seconds,
            now=now,
        )

    def _create_proposal_sync(
        self,
        *,
        server_id: str,
        channel_id: str,
        proposer_id: str,
        proposer_name: str,
        target_id: str,
        target_name: str,
        ttl_seconds: int = PROPOSAL_TTL_MINUTES * 60,
        now: datetime | None = None,
    ) -> Proposal:
        if not server_id or not channel_id:
            raise ProposalConflict("I need a server and channel to create a proposal.")
        if proposer_id == target_id:
            raise ProposalConflict("You cannot propose to yourself.")

        current = self._utc(now)
        now_iso = to_iso(current)
        expires_at = to_iso(current + timedelta(seconds=max(0, int(ttl_seconds))))
        proposal_id = uuid.uuid4().hex

        try:
            with self._tx() as conn:
                self._expire_pending(conn, now_iso, server_id)
                if self._active_marriage(conn, server_id, proposer_id):
                    raise AlreadyMarried("You are already married in this server.")
                if self._active_marriage(conn, server_id, target_id):
                    raise AlreadyMarried("That person is already married in this server.")

                existing = conn.execute(
                    """
                    SELECT id FROM proposals
                    WHERE server_id = ? AND status = 'pending'
                      AND (proposer_id IN (?, ?) OR target_id IN (?, ?))
                    LIMIT 1
                    """,
                    (server_id, proposer_id, target_id, proposer_id, target_id),
                ).fetchone()
                if existing:
                    raise ProposalConflict(
                        "You or that person already has a pending proposal in this server."
                    )

                conn.execute(
                    """
                    INSERT INTO proposals (
                        id, server_id, channel_id, message_id,
                        proposer_id, proposer_name, target_id, target_name,
                        status, created_at, expires_at, responded_at
                    ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, 'pending', ?, ?, NULL)
                    """,
                    (
                        proposal_id,
                        server_id,
                        channel_id,
                        proposer_id,
                        proposer_name,
                        target_id,
                        target_name,
                        now_iso,
                        expires_at,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM proposals WHERE id = ?", (proposal_id,)
                ).fetchone()
                return Proposal.from_row(row)
        except sqlite3.IntegrityError as exc:
            raise ProposalConflict(
                "A pending proposal already exists for one of those users."
            ) from exc

    async def set_proposal_message(self, proposal_id: str, message_id: str) -> bool:
        return await asyncio.to_thread(self._set_proposal_message_sync, proposal_id, message_id)

    def _set_proposal_message_sync(self, proposal_id: str, message_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE proposals SET message_id = ? WHERE id = ?",
                (message_id, proposal_id),
            )
            return bool(cur.rowcount)

    async def abandon_proposal(self, proposal_id: str) -> bool:
        return await asyncio.to_thread(self._abandon_proposal_sync, proposal_id)

    def _abandon_proposal_sync(self, proposal_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                """
                UPDATE proposals
                SET status = 'cancelled', responded_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (to_iso(utcnow()), proposal_id),
            )
            return bool(cur.rowcount)

    async def cancel_pending_proposal(self, server_id: str, proposer_id: str) -> Proposal:
        return await asyncio.to_thread(self._cancel_pending_proposal_sync, server_id, proposer_id)

    def _cancel_pending_proposal_sync(self, server_id: str, proposer_id: str) -> Proposal:
        current = utcnow()
        now_iso = to_iso(current)
        with self._tx() as conn:
            self._expire_pending(conn, now_iso, server_id)
            row = conn.execute(
                """
                SELECT * FROM proposals
                WHERE server_id = ? AND proposer_id = ? AND status = 'pending'
                ORDER BY created_at DESC LIMIT 1
                """,
                (server_id, proposer_id),
            ).fetchone()
            if row is None:
                raise NoPendingProposal("You don't have a pending proposal in this server.")
            conn.execute(
                """
                UPDATE proposals
                SET status = 'cancelled', responded_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (now_iso, row["id"]),
            )
            updated = self._proposal_by_id(conn, row["id"])
            if updated is None:  # pragma: no cover - defensive
                raise ProposalNotFound("That proposal no longer exists.")
            return updated

    async def resolve_proposal(
        self, proposal_id: str, actor_id: str, action: str
    ) -> ProposalResult:
        return await asyncio.to_thread(self._resolve_proposal_sync, proposal_id, actor_id, action)

    def _resolve_proposal_sync(
        self, proposal_id: str, actor_id: str, action: str
    ) -> ProposalResult:
        normalized = str(action).lower()
        if normalized not in {"accept", "decline", "cancel"}:
            raise ValueError("action must be accept, decline, or cancel")

        current = utcnow()
        now_iso = to_iso(current)
        expired = False
        conflict: AlreadyMarried | None = None
        result: ProposalResult | None = None

        with self._tx() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
            if row is None:
                raise ProposalNotFound("That proposal no longer exists.")
            proposal = Proposal.from_row(row)

            if proposal.status != "pending":
                raise ProposalInactive("That proposal is no longer active.")

            if parse_iso(proposal.expires_at) <= current:
                conn.execute(
                    """
                    UPDATE proposals
                    SET status = 'expired', responded_at = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (now_iso, proposal_id),
                )
                expired = True
            elif normalized == "cancel":
                if actor_id != proposal.proposer_id:
                    raise NotProposalProposer("Only the proposer can cancel this proposal.")
                conn.execute(
                    """
                    UPDATE proposals
                    SET status = 'cancelled', responded_at = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (now_iso, proposal_id),
                )
                updated = self._proposal_by_id(conn, proposal_id)
                if updated is None:  # pragma: no cover - defensive
                    raise ProposalNotFound("That proposal no longer exists.")
                result = ProposalResult(updated, None)
            elif actor_id != proposal.target_id:
                raise NotProposalTarget("Only the person being proposed to can answer this.")
            elif normalized == "decline":
                conn.execute(
                    """
                    UPDATE proposals
                    SET status = 'declined', responded_at = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (now_iso, proposal_id),
                )
                updated = self._proposal_by_id(conn, proposal_id)
                if updated is None:  # pragma: no cover - defensive
                    raise ProposalNotFound("That proposal no longer exists.")
                result = ProposalResult(updated, None)
            else:
                already = self._active_marriage(
                    conn, proposal.server_id, proposal.proposer_id
                ) or self._active_marriage(conn, proposal.server_id, proposal.target_id)
                if already is not None:
                    conn.execute(
                        """
                        UPDATE proposals
                        SET status = 'cancelled', responded_at = ?
                        WHERE id = ? AND status = 'pending'
                        """,
                        (now_iso, proposal_id),
                    )
                    conflict = AlreadyMarried("One of you is already married in this server.")
                else:
                    marriage_id = uuid.uuid4().hex
                    try:
                        conn.execute(
                            """
                            INSERT INTO marriages (
                                id, server_id, partner_a, partner_b,
                                partner_a_name, partner_b_name, status,
                                married_at, ended_at, ended_by, affection, gifts
                            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, NULL, NULL, 0, 0)
                            """,
                            (
                                marriage_id,
                                proposal.server_id,
                                proposal.proposer_id,
                                proposal.target_id,
                                proposal.proposer_name,
                                proposal.target_name,
                                now_iso,
                            ),
                        )
                    except sqlite3.IntegrityError:
                        conn.execute(
                            """
                            UPDATE proposals
                            SET status = 'cancelled', responded_at = ?
                            WHERE id = ? AND status = 'pending'
                            """,
                            (now_iso, proposal_id),
                        )
                        conflict = AlreadyMarried("One of you is already married in this server.")
                    else:
                        conn.execute(
                            """
                            UPDATE proposals
                            SET status = 'accepted', responded_at = ?
                            WHERE id = ? AND status = 'pending'
                            """,
                            (now_iso, proposal_id),
                        )
                        updated = self._proposal_by_id(conn, proposal_id)
                        marriage_row = conn.execute(
                            "SELECT * FROM marriages WHERE id = ?", (marriage_id,)
                        ).fetchone()
                        if updated is None or marriage_row is None:  # pragma: no cover
                            raise ProposalNotFound("The marriage could not be created.")
                        result = ProposalResult(updated, Marriage.from_row(marriage_row))

        if expired:
            raise ProposalExpired("That proposal has expired.")
        if conflict is not None:
            raise conflict
        if result is None:  # pragma: no cover - defensive
            raise ProposalInactive("That proposal is no longer active.")
        return result

    async def expire_proposals(
        self, server_id: str | None = None, now: datetime | None = None
    ) -> int:
        return await asyncio.to_thread(self._expire_proposals_sync, server_id, now)

    def _expire_proposals_sync(
        self, server_id: str | None = None, now: datetime | None = None
    ) -> int:
        current = self._utc(now)
        with self._tx() as conn:
            return self._expire_pending(conn, to_iso(current), server_id)

    # ------------------------------------------------------------------ #
    # Marriage lifecycle
    # ------------------------------------------------------------------ #
    async def divorce(
        self, marriage_id: str, actor_id: str, now: datetime | None = None
    ) -> Marriage:
        return await asyncio.to_thread(self._divorce_sync, marriage_id, actor_id, now)

    def _divorce_sync(
        self, marriage_id: str, actor_id: str, now: datetime | None = None
    ) -> Marriage:
        current = self._utc(now)
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM marriages WHERE id = ?", (marriage_id,)).fetchone()
            if row is None:
                raise NoMarriage("That marriage no longer exists.")
            marriage = Marriage.from_row(row)
            if marriage.status != "active":
                raise NoMarriage("That marriage is already over.")
            if not marriage.includes(actor_id):
                raise NotMarriageMember("You are not part of that marriage.")

            conn.execute(
                """
                UPDATE marriages
                SET status = 'divorced', ended_at = ?, ended_by = ?
                WHERE id = ? AND status = 'active'
                """,
                (to_iso(current), actor_id, marriage_id),
            )
            updated = conn.execute(
                "SELECT * FROM marriages WHERE id = ?", (marriage_id,)
            ).fetchone()
            if updated is None:  # pragma: no cover - defensive
                raise NoMarriage("That marriage no longer exists.")
            return Marriage.from_row(updated)

    # ------------------------------------------------------------------ #
    # Daily affection and gifts
    # ------------------------------------------------------------------ #
    async def claim_daily(
        self, server_id: str, user_id: str, now: datetime | None = None
    ) -> DailyResult:
        return await asyncio.to_thread(self._claim_daily_sync, server_id, user_id, now)

    def _claim_daily_sync(
        self, server_id: str, user_id: str, now: datetime | None = None
    ) -> DailyResult:
        current = self._utc(now)
        today = utc_day(current)
        yesterday = (current.date() - timedelta(days=1)).isoformat()
        next_claim = to_iso(next_utc_midnight(current))

        with self._tx() as conn:
            marriage = self._active_marriage(conn, server_id, user_id)
            if marriage is None:
                raise NoMarriage("You are not married in this server yet.")

            row = conn.execute(
                "SELECT * FROM daily_claims WHERE marriage_id = ? AND user_id = ?",
                (marriage.id, user_id),
            ).fetchone()
            if row is not None and row["last_claim_date"] == today:
                return DailyResult(
                    claimed=False,
                    points=0,
                    streak=int(row["streak"]),
                    marriage=marriage,
                    next_claim_at=next_claim,
                )

            previous_streak = (
                int(row["streak"]) if row is not None and row["last_claim_date"] == yesterday else 0
            )
            streak = previous_streak + 1 if previous_streak else 1
            bonus_days = min(streak - 1, DAILY_MAX_STREAK_BONUS_DAYS)
            points = DAILY_BASE_POINTS + bonus_days * DAILY_STREAK_BONUS

            conn.execute(
                """
                INSERT INTO daily_claims (marriage_id, user_id, last_claim_date, streak)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(marriage_id, user_id) DO UPDATE SET
                    last_claim_date = excluded.last_claim_date,
                    streak = excluded.streak
                """,
                (marriage.id, user_id, today, streak),
            )
            conn.execute(
                "UPDATE marriages SET affection = affection + ? WHERE id = ?",
                (points, marriage.id),
            )
            updated = conn.execute(
                "SELECT * FROM marriages WHERE id = ?", (marriage.id,)
            ).fetchone()
            if updated is None:  # pragma: no cover - defensive
                raise NoMarriage("That marriage no longer exists.")
            return DailyResult(
                claimed=True,
                points=points,
                streak=streak,
                marriage=Marriage.from_row(updated),
                next_claim_at=next_claim,
            )

    async def send_gift(
        self,
        server_id: str,
        sender_id: str,
        gift: Gift,
        now: datetime | None = None,
    ) -> GiftResult:
        return await asyncio.to_thread(self._send_gift_sync, server_id, sender_id, gift, now)

    def _send_gift_sync(
        self,
        server_id: str,
        sender_id: str,
        gift: Gift,
        now: datetime | None = None,
    ) -> GiftResult:
        current = self._utc(now)
        today = utc_day(current)
        now_iso = to_iso(current)

        with self._tx() as conn:
            marriage = self._active_marriage(conn, server_id, sender_id)
            if marriage is None:
                raise NoMarriage("You are not married in this server yet.")
            recipient_id = marriage.spouse_of(sender_id)
            if recipient_id is None:
                raise NotMarriageMember("You are not part of that marriage.")

            count_row = conn.execute(
                """
                SELECT COUNT(*) AS n FROM gifts
                WHERE marriage_id = ? AND sender_id = ?
                  AND substr(created_at, 1, 10) = ?
                """,
                (marriage.id, sender_id, today),
            ).fetchone()
            sent_today = int(count_row["n"] if count_row else 0)
            if sent_today >= GIFTS_PER_DAY:
                raise GiftLimitReached(
                    f"You've already sent {GIFTS_PER_DAY} gifts today. Try again after 00:00 UTC."
                )

            conn.execute(
                """
                INSERT INTO gifts (
                    marriage_id, sender_id, recipient_id,
                    gift_key, gift_label, points, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    marriage.id,
                    sender_id,
                    recipient_id,
                    gift.key,
                    gift.label,
                    gift.points,
                    now_iso,
                ),
            )
            conn.execute(
                """
                UPDATE marriages
                SET affection = affection + ?, gifts = gifts + 1
                WHERE id = ?
                """,
                (gift.points, marriage.id),
            )
            updated = conn.execute(
                "SELECT * FROM marriages WHERE id = ?", (marriage.id,)
            ).fetchone()
            if updated is None:  # pragma: no cover - defensive
                raise NoMarriage("That marriage no longer exists.")
            return GiftResult(
                gift=gift,
                recipient_id=recipient_id,
                marriage=Marriage.from_row(updated),
                remaining_today=max(0, GIFTS_PER_DAY - (sent_today + 1)),
            )
