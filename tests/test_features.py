from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

from pyyapper import MockBot, MockContext, MockInteraction

from marriagebot.database import Database
from marriagebot.features import register_features

AUTHOR = "111111111111111111"
TARGET = "222222222222222222"
SERVER = "333333333333333333"
CHANNEL = "444444444444444444"


def run(coro):
    return asyncio.run(coro)


def test_command_and_button_flow(tmp_path):
    bot = MockBot()
    db = Database(tmp_path / "marriage.db")
    feature = register_features(bot, db)

    marry_ctx = MockContext(
        bot,
        content=f"/marry {TARGET}",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.marry(marry_ctx))

    with sqlite3.connect(db.path) as conn:
        row = conn.execute(
            "SELECT id, status FROM proposals WHERE proposer_id = ?", (AUTHOR,)
        ).fetchone()
    assert row is not None
    proposal_id, status = row
    assert status == "pending"

    accept = MockInteraction(
        bot,
        custom_id=f"marry:{proposal_id}:accept",
        user_id=TARGET,
        server_id=SERVER,
        channel_id=CHANNEL,
        message_id="message-1",
    )
    run(feature.on_proposal_button(accept))

    marriage = run(db.get_active_marriage(SERVER, AUTHOR))
    assert marriage is not None
    assert marriage.spouse_of(AUTHOR) == TARGET

    # Exercise the read-only command surface after the marriage exists.
    run(feature.marriage_profile(marry_ctx))
    run(feature.daily(marry_ctx))
    run(feature.anniversary(marry_ctx))
    run(feature.leaderboard(marry_ctx))

    gift_ctx = MockContext(
        bot,
        content="/gift rose",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.gift(gift_ctx))

    compatibility_ctx = MockContext(
        bot,
        content=f"/compatibility {TARGET}",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.compatibility(compatibility_ctx))

    divorce_ctx = MockContext(
        bot,
        content="/divorce",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.divorce(divorce_ctx))

    confirm = MockInteraction(
        bot,
        custom_id=f"divorce:{marriage.id}:confirm",
        user_id=AUTHOR,
        server_id=SERVER,
        channel_id=CHANNEL,
        message_id="message-2",
    )
    run(feature.on_divorce_button(confirm))

    assert run(db.get_active_marriage(SERVER, AUTHOR)) is None
    archived = run(db.get_marriage_by_id(marriage.id))
    assert archived is not None
    assert archived.status == "divorced"


def test_wrong_user_cannot_accept_proposal(tmp_path):
    bot = MockBot()
    db = Database(tmp_path / "marriage.db")
    feature = register_features(bot, db)

    ctx = MockContext(
        bot,
        content=f"/marry {TARGET}",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.marry(ctx))

    with sqlite3.connect(db.path) as conn:
        proposal_id = conn.execute(
            "SELECT id FROM proposals WHERE proposer_id = ?", (AUTHOR,)
        ).fetchone()[0]

    wrong = MockInteraction(
        bot,
        custom_id=f"marry:{proposal_id}:accept",
        user_id="555555555555555555",
        server_id=SERVER,
        channel_id=CHANNEL,
        message_id="message-1",
    )
    run(feature.on_proposal_button(wrong))

    assert run(db.get_active_marriage(SERVER, AUTHOR)) is None
    proposal = run(db.get_proposal(proposal_id))
    assert proposal is not None
    assert proposal.status == "pending"


def test_proposal_button_rejects_wrong_server(tmp_path):
    bot = MockBot()
    db = Database(tmp_path / "marriage.db")
    feature = register_features(bot, db)

    ctx = MockContext(
        bot,
        content=f"/marry {TARGET}",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.marry(ctx))

    with sqlite3.connect(db.path) as conn:
        proposal_id = conn.execute(
            "SELECT id FROM proposals WHERE proposer_id = ?", (AUTHOR,)
        ).fetchone()[0]

    wrong_server = MockInteraction(
        bot,
        custom_id=f"marry:{proposal_id}:accept",
        user_id=TARGET,
        server_id="555555555555555555",
        channel_id=CHANNEL,
        message_id="message-1",
    )
    run(feature.on_proposal_button(wrong_server))

    proposal = run(db.get_proposal(proposal_id))
    assert proposal is not None
    assert proposal.status == "pending"
    assert run(db.get_active_marriage(SERVER, AUTHOR)) is None


def test_proposer_can_cancel_with_button(tmp_path):
    bot = MockBot()
    db = Database(tmp_path / "marriage.db")
    feature = register_features(bot, db)

    ctx = MockContext(
        bot,
        content=f"/marry {TARGET}",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.marry(ctx))

    with sqlite3.connect(db.path) as conn:
        proposal_id = conn.execute(
            "SELECT id FROM proposals WHERE proposer_id = ?", (AUTHOR,)
        ).fetchone()[0]

    cancel = MockInteraction(
        bot,
        custom_id=f"marry:{proposal_id}:cancel",
        user_id=AUTHOR,
        server_id=SERVER,
        channel_id=CHANNEL,
        message_id="message-1",
    )
    run(feature.on_proposal_button(cancel))

    proposal = run(db.get_proposal(proposal_id))
    assert proposal is not None
    assert proposal.status == "cancelled"
    assert run(db.get_active_marriage(SERVER, AUTHOR)) is None


def test_bot_cannot_be_the_target(tmp_path):
    bot = MockBot()
    bot.me = SimpleNamespace(id="999999999999999999")
    db = Database(tmp_path / "marriage.db")
    feature = register_features(bot, db)

    ctx = MockContext(
        bot,
        content=f"/marry <@{bot.me.id}>",
        author_id=AUTHOR,
        author="Alice",
        server_id=SERVER,
        channel_id=CHANNEL,
    )
    run(feature.marry(ctx))

    with sqlite3.connect(db.path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]
    assert count == 0


def test_divorce_cancel_keeps_marriage(tmp_path):
    bot = MockBot()
    db = Database(tmp_path / "marriage.db")
    feature = register_features(bot, db)

    proposal = run(
        db.create_proposal(
            server_id=SERVER,
            channel_id=CHANNEL,
            proposer_id=AUTHOR,
            proposer_name="Alice",
            target_id=TARGET,
            target_name="Bob",
        )
    )
    result = run(db.resolve_proposal(proposal.id, TARGET, "accept"))
    assert result.marriage is not None
    marriage_id = result.marriage.id

    cancel = MockInteraction(
        bot,
        custom_id=f"divorce:{marriage_id}:cancel",
        user_id=TARGET,
        server_id=SERVER,
        channel_id=CHANNEL,
        message_id="message-2",
    )
    run(feature.on_divorce_button(cancel))

    active = run(db.get_active_marriage(SERVER, AUTHOR))
    assert active is not None
    assert active.id == marriage_id
