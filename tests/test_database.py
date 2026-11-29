from __future__ import annotations

import asyncio
import sqlite3
from datetime import timedelta

import pytest

from marriagebot.backup import backup_database
from marriagebot.database import Database
from marriagebot.domain import resolve_gift, utcnow
from marriagebot.errors import (
    AlreadyMarried,
    GiftLimitReached,
    NoPendingProposal,
    NotMarriageMember,
    NotProposalProposer,
    NotProposalTarget,
    ProposalConflict,
    ProposalExpired,
)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(tmp_path):
    return Database(tmp_path / "marriage.db")


def make_marriage(db: Database, a: str = "alice", b: str = "bob", server: str = "server"):
    proposal = run(
        db.create_proposal(
            server_id=server,
            channel_id="channel",
            proposer_id=a,
            proposer_name=a.title(),
            target_id=b,
            target_name=b.title(),
        )
    )
    result = run(db.resolve_proposal(proposal.id, b, "accept"))
    assert result.marriage is not None
    return result.marriage


def test_schema_is_created_and_reopen_is_safe(db):
    assert db.path.exists()
    Database(db.path)  # idempotent initialization

    with sqlite3.connect(db.path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert {"marriages", "proposals", "daily_claims", "gifts", "schema_meta"} <= tables


def test_proposal_accept_creates_marriage(db):
    proposal = run(
        db.create_proposal(
            server_id="server",
            channel_id="channel",
            proposer_id="alice",
            proposer_name="Alice",
            target_id="bob",
            target_name="Bob",
        )
    )
    assert proposal.status == "pending"
    assert proposal.message_id is None

    result = run(db.resolve_proposal(proposal.id, "bob", "accept"))
    assert result.proposal.status == "accepted"
    assert result.marriage is not None
    assert result.marriage.partner_a == "alice"
    assert result.marriage.partner_b == "bob"
    assert result.marriage.affection == 0

    active = run(db.get_active_marriage("server", "alice"))
    assert active is not None
    assert active.id == result.marriage.id
    assert active.spouse_of("alice") == "bob"
    assert active.spouse_of("bob") == "alice"


def test_only_target_can_answer(db):
    proposal = run(
        db.create_proposal(
            server_id="server",
            channel_id="channel",
            proposer_id="alice",
            proposer_name="Alice",
            target_id="bob",
            target_name="Bob",
        )
    )
    with pytest.raises(NotProposalTarget):
        run(db.resolve_proposal(proposal.id, "carol", "accept"))

    still_pending = run(db.get_proposal(proposal.id))
    assert still_pending is not None
    assert still_pending.status == "pending"


def test_only_proposer_can_cancel(db):
    proposal = run(
        db.create_proposal(
            server_id="server",
            channel_id="channel",
            proposer_id="alice",
            proposer_name="Alice",
            target_id="bob",
            target_name="Bob",
        )
    )
    with pytest.raises(NotProposalProposer):
        run(db.resolve_proposal(proposal.id, "bob", "cancel"))

    still_pending = run(db.get_proposal(proposal.id))
    assert still_pending is not None
    assert still_pending.status == "pending"

    cancelled = run(db.resolve_proposal(proposal.id, "alice", "cancel"))
    assert cancelled.proposal.status == "cancelled"
    assert cancelled.marriage is None


def test_self_proposal_is_rejected(db):
    with pytest.raises(ProposalConflict):
        run(
            db.create_proposal(
                server_id="server",
                channel_id="channel",
                proposer_id="alice",
                proposer_name="Alice",
                target_id="alice",
                target_name="Alice",
            )
        )


def test_duplicate_and_competing_proposals_are_blocked(db):
    first = run(
        db.create_proposal(
            server_id="server",
            channel_id="channel",
            proposer_id="alice",
            proposer_name="Alice",
            target_id="bob",
            target_name="Bob",
        )
    )

    with pytest.raises(ProposalConflict):
        run(
            db.create_proposal(
                server_id="server",
                channel_id="channel",
                proposer_id="alice",
                proposer_name="Alice",
                target_id="carol",
                target_name="Carol",
            )
        )

    with pytest.raises(ProposalConflict):
        run(
            db.create_proposal(
                server_id="server",
                channel_id="channel",
                proposer_id="carol",
                proposer_name="Carol",
                target_id="bob",
                target_name="Bob",
            )
        )

    # A user with an incoming pending proposal cannot start an outgoing one.
    with pytest.raises(ProposalConflict):
        run(
            db.create_proposal(
                server_id="server",
                channel_id="channel",
                proposer_id="bob",
                proposer_name="Bob",
                target_id="carol",
                target_name="Carol",
            )
        )

    cancelled = run(db.cancel_pending_proposal("server", "alice"))
    assert cancelled.id == first.id
    assert cancelled.status == "cancelled"

    replacement = run(
        db.create_proposal(
            server_id="server",
            channel_id="channel",
            proposer_id="carol",
            proposer_name="Carol",
            target_id="bob",
            target_name="Bob",
        )
    )
    assert replacement.status == "pending"


def test_cancel_without_a_pending_proposal_is_rejected(db):
    with pytest.raises(NoPendingProposal):
        run(db.cancel_pending_proposal("server", "alice"))


def test_expired_proposal_cannot_be_accepted(db):
    proposal = run(
        db.create_proposal(
            server_id="server",
            channel_id="channel",
            proposer_id="alice",
            proposer_name="Alice",
            target_id="bob",
            target_name="Bob",
            ttl_seconds=0,
        )
    )
    with pytest.raises(ProposalExpired):
        run(db.resolve_proposal(proposal.id, "bob", "accept"))

    expired = run(db.get_proposal(proposal.id))
    assert expired is not None
    assert expired.status == "expired"
    assert run(db.get_active_marriage("server", "alice")) is None


def test_declining_proposal_creates_no_marriage(db):
    proposal = run(
        db.create_proposal(
            server_id="server",
            channel_id="channel",
            proposer_id="alice",
            proposer_name="Alice",
            target_id="bob",
            target_name="Bob",
        )
    )
    result = run(db.resolve_proposal(proposal.id, "bob", "decline"))
    assert result.proposal.status == "declined"
    assert result.marriage is None
    assert run(db.get_active_marriage("server", "alice")) is None


def test_monogamy_is_enforced_across_proposals(db):
    marriage = make_marriage(db)

    with pytest.raises(AlreadyMarried):
        run(
            db.create_proposal(
                server_id="server",
                channel_id="channel",
                proposer_id="alice",
                proposer_name="Alice",
                target_id="carol",
                target_name="Carol",
            )
        )

    with pytest.raises(AlreadyMarried):
        run(
            db.create_proposal(
                server_id="server",
                channel_id="channel",
                proposer_id="carol",
                proposer_name="Carol",
                target_id="bob",
                target_name="Bob",
            )
        )

    assert run(db.get_active_marriage("server", "bob")).id == marriage.id


def test_database_trigger_blocks_cross_column_overlap(db):
    make_marriage(db, "alice", "bob")

    conn = sqlite3.connect(db.path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO marriages (
                    id, server_id, partner_a, partner_b,
                    partner_a_name, partner_b_name, status,
                    married_at, ended_at, ended_by, affection, gifts
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, NULL, NULL, 0, 0)
                """,
                (
                    "manual-marriage",
                    "server",
                    "bob",
                    "carol",
                    "Bob",
                    "Carol",
                    utcnow().isoformat(),
                ),
            )
    finally:
        conn.close()


def test_divorce_archives_history_and_allows_remarriage(db):
    marriage = make_marriage(db)
    divorced = run(db.divorce(marriage.id, "alice"))

    assert divorced.status == "divorced"
    assert divorced.ended_by == "alice"
    assert divorced.ended_at is not None
    assert run(db.get_active_marriage("server", "alice")) is None

    history = run(db.get_marriage_by_id(marriage.id))
    assert history is not None
    assert history.status == "divorced"

    replacement = make_marriage(db, "alice", "carol")
    assert replacement.status == "active"
    assert replacement.spouse_of("alice") == "carol"


def test_only_spouses_can_divorce(db):
    marriage = make_marriage(db)
    with pytest.raises(NotMarriageMember):
        run(db.divorce(marriage.id, "carol"))

    active = run(db.get_marriage_by_id(marriage.id))
    assert active is not None
    assert active.status == "active"


def test_marriages_are_isolated_per_server(db):
    first = make_marriage(db, "alice", "bob", server="server-a")
    second = make_marriage(db, "alice", "carol", server="server-b")

    assert run(db.get_active_marriage("server-a", "alice")).id == first.id
    assert run(db.get_active_marriage("server-b", "alice")).id == second.id
    assert first.id != second.id


def test_daily_claim_streak_and_same_day_rejection(db):
    marriage = make_marriage(db)
    day_one = utcnow()

    first = run(db.claim_daily("server", "alice", now=day_one))
    assert first.claimed is True
    assert first.points == 10
    assert first.streak == 1
    assert first.marriage.affection == 10

    duplicate = run(db.claim_daily("server", "alice", now=day_one))
    assert duplicate.claimed is False
    assert duplicate.points == 0
    assert duplicate.streak == 1
    assert duplicate.marriage.affection == 10

    second = run(db.claim_daily("server", "alice", now=day_one + timedelta(days=1)))
    assert second.claimed is True
    assert second.streak == 2
    assert second.points == 12

    third = run(db.claim_daily("server", "alice", now=day_one + timedelta(days=2)))
    assert third.streak == 3
    assert third.points == 14

    after_gap = run(db.claim_daily("server", "alice", now=day_one + timedelta(days=4)))
    assert after_gap.streak == 1
    assert after_gap.points == 10

    updated = run(db.get_marriage_by_id(marriage.id))
    assert updated is not None
    assert updated.affection == 10 + 12 + 14 + 10


def test_gift_limit_and_affection(db):
    marriage = make_marriage(db)
    gift = resolve_gift("rose")
    assert gift is not None
    now = utcnow()

    first = run(db.send_gift("server", "alice", gift, now=now))
    assert first.gift.points == 5
    assert first.remaining_today == 2
    assert first.marriage.affection == 5

    run(db.send_gift("server", "alice", gift, now=now))
    third = run(db.send_gift("server", "alice", gift, now=now))
    assert third.remaining_today == 0
    assert third.marriage.gifts == 3

    with pytest.raises(GiftLimitReached):
        run(db.send_gift("server", "alice", gift, now=now))

    next_day = run(db.send_gift("server", "alice", gift, now=now + timedelta(days=1)))
    assert next_day.remaining_today == 2

    updated = run(db.get_marriage_by_id(marriage.id))
    assert updated is not None
    assert updated.affection == 20
    assert updated.gifts == 4


def test_leaderboard_is_server_scoped_and_sorted(db):
    first = make_marriage(db, "alice", "bob", server="server-a")
    second = make_marriage(db, "carol", "dave", server="server-a")
    make_marriage(db, "erin", "frank", server="server-b")

    gift = resolve_gift("ring")
    assert gift is not None
    run(db.send_gift("server-a", "alice", gift))
    run(db.send_gift("server-a", "carol", resolve_gift("rose")))

    rows = run(db.leaderboard("server-a"))
    assert [row.id for row in rows] == [first.id, second.id]

    other = run(db.leaderboard("server-b"))
    assert len(other) == 1
    assert other[0].partner_a == "erin"


def test_backup_contains_committed_data(db, tmp_path):
    make_marriage(db)
    backup = backup_database(db.path, tmp_path / "backups" / "copy.db")
    assert backup.exists()

    with sqlite3.connect(backup) as conn:
        count = conn.execute("SELECT COUNT(*) FROM marriages").fetchone()[0]
    assert count == 1
