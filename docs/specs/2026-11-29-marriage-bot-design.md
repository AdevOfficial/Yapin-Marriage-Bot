# Marriage Bot — Design Spec

**Date:** 2026-11-29  
**Status:** Approved  
**Scope:** Multi-server marriage bot built on PyYapper, with SQLite persistence on a 2 GB container volume.

## 1. Goal

Build a consent-first, per-server marriage bot for Yapin'. The bot must support multiple servers without leaking relationships between them, and must store all state in a local SQLite database that survives container restarts.

## 2. Core Rules

- A marriage belongs to exactly one server.
- A user can have at most one active marriage per server.
- A user can have at most one pending proposal per server, whether outgoing or incoming.
- A proposal expires 10 minutes after creation.
- Only the proposal target can accept or decline it. The proposer can cancel it.
- No self-marriages and no marriages with the bot itself.
- Divorce archives the marriage; it does not delete history.
- Affection is shared by the couple and only grows through daily check-ins and gifts.

## 3. Features

| Command | Purpose |
|---|---|
| `/marry <@user or id>` | Create a consent-based proposal with Accept / Decline / Cancel buttons |
| `/marrycancel` | Cancel the caller's pending outgoing proposal |
| `/divorce` | Confirm and archive the caller's active marriage |
| `/marriage [@user or id]` | Show relationship profile and stats |
| `/daily` | Claim daily affection once per UTC day; track a streak |
| `/gift <gift>` | Send a catalog gift to the spouse; limited to 3 per day |
| `/compatibility <@user or id>` | Deterministic fun compatibility score |
| `/anniversary` | Show days married and the next anniversary countdown |
| `/leaderboard` | Top 10 active marriages in the server by affection |

## 4. Storage

SQLite database at `data/marriage.db` by default, overridable with `MARRIAGE_DB_PATH`.

Tables:

- `marriages` — pair, server, names, status, timestamps, affection, gifts.
- `proposals` — proposal lifecycle and expiry.
- `daily_claims` — per-user claim date and streak.
- `gifts` — gift history for limits and auditing.
- `schema_meta` — schema version.

Constraints:

- Unique partial indexes on active marriage participants.
- Trigger preventing a user from appearing in two active marriages in the same server.
- Unique partial indexes on pending proposals per proposer and target.
- Foreign keys from daily claims and gifts to marriages.
- WAL journal mode, `synchronous=NORMAL`, and a busy timeout.

All database calls run through `asyncio.to_thread` so SQLite I/O does not block the event loop.

## 5. Interaction Model

- Proposal cards are public messages with buttons:
  - `marry:<proposal_id>:accept`
  - `marry:<proposal_id>:decline`
  - `marry:<proposal_id>:cancel`
- Divorce cards use:
  - `divorce:<marriage_id>:confirm`
  - `divorce:<marriage_id>:cancel`
- Every button handler re-checks authorization and current database state.
- Resolved cards are edited in place and their buttons removed.
- If a card can no longer be edited, the database still transitions correctly.

## 6. Configuration

Environment variables:

- `YAPPER_BOT_TOKEN` — bot token (also accepted as `BOT_TOKEN`).
- `MARRIAGE_DB_PATH` — database path; default `./data/marriage.db`.
- `MARRIAGE_LOG_LEVEL` — optional logging level.
- `MARRIAGE_PREFIXES` — optional comma-separated command prefixes.

## 7. Deployment

- `Dockerfile` runs `python bot.py`.
- `docker-compose.yml` mounts a named volume at `/data` and passes the token.
- The 2 GB container allocation is sufficient; only text records are stored.
- `README.md` documents local setup, Docker setup, commands, and backup guidance.

## 8. Error Handling

- User errors are short, ephemeral messages.
- Expected conditions (already married, no pending proposal, expired proposal) are not logged as crashes.
- Unexpected errors are logged with enough context to debug.
- API rate limits are delegated to PyYapper's built-in retry logic.

## 9. Testing

Unit tests cover:

- Schema initialization and idempotency.
- Monogamy constraints, including cross-column overlaps.
- Proposal creation, duplicate prevention, expiry, accept, decline, and cancel.
- Divorce and history retention.
- Daily claim streaks and same-day rejection.
- Gift limits and affection changes.
- Deterministic compatibility.
- Anniversary and date formatting.
- Command/button registration with `MockBot`.

## 10. Out of Scope

- Adoptions, family trees, pets, or relationship levels.
- Cross-server global marriages.
- Economy, purchases, or real currency.
- Image generation or external APIs.
- Web dashboard.
