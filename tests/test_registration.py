from __future__ import annotations

from pyyapper import MockBot

from marriagebot.database import Database
from marriagebot.features import register_features

EXPECTED_COMMANDS = {
    "marry",
    "marrycancel",
    "divorce",
    "marriage",
    "daily",
    "gift",
    "compatibility",
    "anniversary",
    "leaderboard",
}


def test_commands_buttons_and_events_register(tmp_path):
    bot = MockBot()
    db = Database(tmp_path / "marriage.db")
    feature = register_features(bot, db)

    assert EXPECTED_COMMANDS <= set(bot.commands)
    assert len(bot.buttons) == 2
    assert "ready" in bot.handlers
    assert "command_error" in bot.handlers
    assert "error" in bot.handlers

    # Registering twice must not duplicate handlers.
    feature.register()
    assert len(bot.buttons) == 2


def test_every_registered_command_has_a_description(tmp_path):
    bot = MockBot()
    db = Database(tmp_path / "marriage.db")
    register_features(bot, db)

    for name in EXPECTED_COMMANDS:
        description = bot.commands[name]["description"]
        assert description
        assert len(description) <= 100
