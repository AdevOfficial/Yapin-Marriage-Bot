# Marriage Bot

A consent-first, multi-server marriage bot for [Yapin'](https://yapin.gg), built with [PyYapper](https://pypi.org/project/pyyapper/).

Every server has its own marriages, proposals, leaderboard, and relationship history. Data lives in a local SQLite database, so the bot works well in a small container with a persistent volume. No external database service is required.

## Features

- **Consent-based proposals** with Accept / Decline / Cancel buttons.
- **One active marriage per person per server**, enforced by SQLite constraints and transactions.
- **Divorce with confirmation**, preserving relationship history.
- **Marriage profiles** with spouse, days together, affection, gifts, and the next anniversary.
- **Daily affection** with a streak and UTC reset.
- **Free gift catalog** with a three-gifts-per-day limit.
- **Compatibility scores** that are stable and just for fun.
- **Anniversary countdowns**.
- **Per-server leaderboards** ranked by shared affection.
- **SQLite WAL mode**, atomic writes, and a backup command.
- **Docker-ready** with a named volume.

## Commands

Commands work with the configured prefixes (default `/` and `!`). User arguments can be a mention or a raw user ID.

| Command | Description |
|---|---|
| `/marry <@user or id>` | Send a marriage proposal that expires in 10 minutes |
| `/marrycancel` | Withdraw your pending proposal |
| `/divorce` | Open a confirmation card to end your marriage |
| `/marriage [@user or id]` | View a marriage profile; omit the user for your own |
| `/daily` | Claim daily affection once per UTC day |
| `/gift <gift>` | Send a catalog gift to your spouse |
| `/compatibility <@user or id>` | Get a fun compatibility score |
| `/anniversary` | See your anniversary countdown |
| `/leaderboard` | Show the server's top 10 marriages |

Run `/gift` with no gift name to see the catalog.

## Quick Start

Requires Python 3.10 or newer.

```bash
cd marriage-bot
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

Create your bot token in Yapin' under **Settings → Developer**. The token is shown once.

```bash
# Windows:
copy .env.example .env
# macOS / Linux:
# cp .env.example .env
```

Edit `.env`:

```dotenv
YAPPER_BOT_TOKEN=yb_your_real_token
MARRIAGE_DB_PATH=./data/marriage.db
MARRIAGE_PREFIXES=/,!
MARRIAGE_LOG_LEVEL=INFO
```

Start the bot:

```bash
python bot.py
```

The database is created automatically at `data/marriage.db`.

## Docker

```bash
copy .env.example .env
# Fill in YAPPER_BOT_TOKEN
docker compose up -d --build
```

The compose file stores the database in the named volume `marriage-data` at `/data/marriage.db`, so it survives container rebuilds. The database only stores small text records, well within a 2 GB allocation.

View logs:

```bash
docker compose logs -f
```

Stop:

```bash
docker compose down
```

Do not add `-v` unless you intend to delete the database volume.

## Backups

Create a consistent copy of the live database with SQLite's backup API:

```bash
python -m marriagebot.backup
```

By default this writes to `data/backups/marriage-YYYYmmdd-HHMMSS.db`. To choose a path:

```bash
python -m marriagebot.backup --out backups/before-update.db
```

Inside Docker:

```bash
docker compose exec marriage-bot python -m marriagebot.backup
```

Copy backups somewhere outside the container as part of your normal backup routine.

## Data and Privacy

The bot stores only the data it needs:

- Server ID
- User IDs and display names at the time of a proposal or marriage
- Proposal status and timestamps
- Marriage status, timestamps, affection, and gift counts
- Daily claim dates and streaks
- Gift log rows

Message contents and attachments are never stored. Marriages are scoped by server; the same user can have separate marriages in different servers.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `YAPPER_BOT_TOKEN` | none | Bot token. `BOT_TOKEN` is also accepted. |
| `MARRIAGE_DB_PATH` | `data/marriage.db` | SQLite database path. Docker uses `/data/marriage.db`. |
| `MARRIAGE_PREFIXES` | `/,!` | Comma-separated command prefixes. |
| `MARRIAGE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. |

## Tests and Checks

```bash
pip install -r requirements-dev.txt
python -m pytest -q
python -m ruff check .
```

The tests cover schema creation, monogamy, proposal races and expiry, divorce history, daily streaks, gift limits, server-scoped leaderboards, backup creation, and command registration.

## Project Layout

```
marriage-bot/
  bot.py                    # entrypoint
  marriagebot/
    app.py                  # logging, configuration, startup
    backup.py               # consistent SQLite backup command
    config.py               # environment settings
    database.py             # schema and transactional queries
    domain.py               # dates, gifts, compatibility, parsing
    errors.py               # expected rule failures
    features.py             # commands, buttons, and embeds
  tests/
  docs/specs/               # approved design spec
  Dockerfile
  docker-compose.yml
  requirements.txt
  LICENSE
```

## Design Notes

- Proposals are public cards, but only the mentioned target can accept or decline.
- A proposer can withdraw a proposal with the Cancel button or `/marrycancel`.
- Divorce is unilateral after confirmation, but history is archived rather than deleted.
- Affection has no currency or purchases. Gifts are free daily tokens.
- Daily resets and gift limits use UTC.
- The bot ignores other bots by default to avoid loops.

## License

MIT
