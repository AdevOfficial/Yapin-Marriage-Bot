"""Commands, buttons, and embeds for the marriage bot."""

from __future__ import annotations

import logging
import re
from typing import Any

from pyyapper import Activity, Button, Embed, NotFound, Row

from .database import Database, Marriage, Proposal
from .domain import (
    GIFTS,
    GIFTS_PER_DAY,
    PROPOSAL_TTL_MINUTES,
    clean_name,
    compatibility_label,
    compatibility_score,
    days_together,
    days_until_anniversary,
    extract_user_id,
    format_date,
    format_timestamp,
    next_anniversary,
    parse_iso,
    progress_bar,
    relative_days,
    resolve_gift,
    utc_day,
)
from .errors import (
    AlreadyMarried,
    GiftLimitReached,
    MarriageError,
    NoMarriage,
    NoPendingProposal,
    NotMarriageMember,
    NotProposalProposer,
    NotProposalTarget,
    ProposalExpired,
    ProposalInactive,
    ProposalNotFound,
)

PINK = 0xFF6B9D
GREEN = 0x57F287
RED = 0xED4245
GRAY = 0x95A5A6


def _message_id(payload: Any) -> str | None:
    if isinstance(payload, dict):
        nested = payload.get("message")
        if isinstance(nested, dict) and nested.get("id"):
            return str(nested["id"])
        if payload.get("id"):
            return str(payload["id"])
    value = getattr(payload, "id", None)
    return str(value) if value else None


class MarriageFeature:
    """Registers and implements the marriage bot's user-facing surface."""

    def __init__(
        self,
        bot: Any,
        db: Database,
        logger: logging.Logger | None = None,
    ) -> None:
        self.bot = bot
        self.db = db
        self.logger = logger or logging.getLogger("marriagebot")
        self._registered = False
        self._proposal_pattern = re.compile(r"^marry:([0-9a-f]{32}):(accept|decline|cancel)$")
        self._divorce_pattern = re.compile(r"^divorce:([0-9a-f]{32}):(confirm|cancel)$")

    def register(self) -> MarriageFeature:
        if self._registered:
            return self
        self.bot.command("marry", description="Propose to someone in this server")(self.marry)
        self.bot.command("marrycancel", description="Withdraw your pending marriage proposal")(
            self.cancel_proposal
        )
        self.bot.command("divorce", description="End your current marriage")(self.divorce)
        self.bot.command("marriage", description="View a marriage profile and its stats")(
            self.marriage_profile
        )
        self.bot.command("daily", description="Claim daily affection for your marriage")(self.daily)
        self.bot.command("gift", description="Send a gift to your spouse")(self.gift)
        self.bot.command("compatibility", description="Get a fun compatibility score")(
            self.compatibility
        )
        self.bot.command("anniversary", description="See your anniversary countdown")(
            self.anniversary
        )
        self.bot.command("leaderboard", description="Show this server's top marriages")(
            self.leaderboard
        )

        self.bot.button(self._proposal_pattern)(self.on_proposal_button)
        self.bot.button(self._divorce_pattern)(self.on_divorce_button)
        self.bot.on("ready", self.on_ready)
        self.bot.on("command_error", self.on_command_error)
        self.bot.on("error", self.on_error)
        self._registered = True
        return self

    # ------------------------------------------------------------------ #
    # Small helpers
    # ------------------------------------------------------------------ #
    async def _reply(self, ctx: Any, content: str = "", **opts: Any) -> Any:
        try:
            return await ctx.reply(content, **opts)
        except Exception:
            self.logger.exception("Failed to send a message in channel %s", ctx.channel_id)
            return None

    async def _ephemeral(self, ic: Any, content: str) -> None:
        try:
            await ic.ephemeral(content)
        except Exception:
            self.logger.debug("Could not send an ephemeral response", exc_info=True)

    async def _update_interaction(self, ic: Any, embed: Embed) -> None:
        try:
            await ic.update(content="", embeds=[embed], components=[])
        except Exception:
            self.logger.exception("Could not update interaction message %s", ic.message_id)

    async def _require_server(self, ctx: Any) -> bool:
        if not ctx.server_id:
            await self._reply(ctx, "💔 Marriages only work inside a server.")
            return False
        return True

    async def _target(
        self,
        ctx: Any,
        *,
        default_to_self: bool = False,
    ) -> str | None:
        raw = (ctx.args or "").strip()
        if not raw:
            if default_to_self:
                return str(ctx.author_id)
            await self._reply(ctx, "Mention someone or provide their user ID.")
            return None

        target_id = extract_user_id(raw)
        if target_id is None:
            await self._reply(ctx, "I couldn't read that user. Use a mention or a user ID.")
            return None
        if target_id == str(ctx.author_id):
            await self._reply(ctx, "You can't choose yourself for this.")
            return None
        if self.bot.me is not None and target_id == str(self.bot.me.id):
            await self._reply(ctx, "I'm flattered, but I'm just the bot.")
            return None
        return target_id

    async def _lookup_name(
        self, ctx: Any, user_id: str, *, require_member: bool = False
    ) -> str | None:
        member = None
        try:
            member = await self.bot.member(ctx.server_id, user_id)
        except NotFound:
            if require_member:
                return None
        except Exception as exc:  # noqa: BLE001 - API lookup failures must not break a command
            self.logger.debug("Member lookup failed for %s: %s", user_id, exc)

        if member is not None:
            name = clean_name(
                getattr(member, "nickname", None) or getattr(member, "username", None),
                fallback="",
            )
            if name:
                return name

        try:
            user = await self.bot.user(user_id)
            return clean_name(
                getattr(user, "display_name", None) or getattr(user, "username", None)
            )
        except Exception as exc:  # noqa: BLE001 - fall back to an ID-only display
            self.logger.debug("User lookup failed for %s: %s", user_id, exc)
            return None

    def _author_name(self, ctx: Any) -> str:
        return clean_name(ctx.author, fallback="Someone")

    # ------------------------------------------------------------------ #
    # Commands
    # ------------------------------------------------------------------ #
    async def marry(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        target_id = await self._target(ctx)
        if target_id is None:
            return

        target_name = await self._lookup_name(ctx, target_id, require_member=True)
        if target_name is None:
            await self._reply(
                ctx, "I couldn't find that member in this server. Check the mention or ID."
            )
            return

        try:
            proposal = await self.db.create_proposal(
                server_id=str(ctx.server_id),
                channel_id=str(ctx.channel_id),
                proposer_id=str(ctx.author_id),
                proposer_name=self._author_name(ctx),
                target_id=target_id,
                target_name=target_name,
            )
        except AlreadyMarried as exc:
            await self._reply(ctx, f"💔 {exc}")
            return
        except Exception as exc:
            if isinstance(exc, MarriageError):
                await self._reply(ctx, f"⏳ {exc}")
            else:
                self.logger.exception("Could not create proposal")
                await self._reply(ctx, "❌ I couldn't create that proposal. Please try again.")
            return

        embed = self._proposal_embed(proposal)
        buttons = Row(
            Button.success("Accept", f"marry:{proposal.id}:accept").emoji("💍"),
            Button.danger("Decline", f"marry:{proposal.id}:decline").emoji("💔"),
            Button.secondary("Cancel", f"marry:{proposal.id}:cancel").emoji("↩️"),
        )

        try:
            sent = await ctx.reply(
                f"<@{target_id}> — you have a proposal!",
                embeds=[embed],
                components=[buttons],
            )
        except Exception:
            self.logger.exception("Could not send proposal card")
            await self.db.abandon_proposal(proposal.id)
            await self._reply(ctx, "❌ I couldn't send the proposal card. Please try again.")
            return

        message_id = _message_id(sent)
        if message_id:
            try:
                await self.db.set_proposal_message(proposal.id, message_id)
            except Exception:
                self.logger.warning("Could not store proposal message id", exc_info=True)

    async def cancel_proposal(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        try:
            proposal = await self.db.cancel_pending_proposal(str(ctx.server_id), str(ctx.author_id))
        except NoPendingProposal as exc:
            await self._reply(ctx, f"💔 {exc}")
            return
        except Exception:
            self.logger.exception("Could not cancel proposal")
            await self._reply(ctx, "❌ I couldn't cancel that proposal. Please try again.")
            return

        if proposal.message_id:
            try:
                await self.bot.edit(
                    proposal.channel_id,
                    proposal.message_id,
                    embeds=[self._proposal_status_embed(proposal)],
                    components=[],
                )
            except Exception:
                self.logger.debug("Could not edit cancelled proposal card", exc_info=True)

        await self._reply(ctx, "✅ Your proposal was withdrawn.")

    async def divorce(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        marriage = await self.db.get_active_marriage(str(ctx.server_id), str(ctx.author_id))
        if marriage is None:
            await self._reply(ctx, "💔 You're not married in this server.")
            return

        spouse_id = marriage.spouse_of(str(ctx.author_id))
        if spouse_id is None:
            await self._reply(ctx, "💔 I couldn't find your spouse in that marriage.")
            return

        embed = (
            Embed()
            .title("💔 Divorce?")
            .description(
                f"<@{ctx.author_id}> and <@{spouse_id}> are currently married.\n\n"
                "This will archive the marriage and make both of you single again. "
                "Your history will be kept."
            )
            .color(RED)
            .footer("Only one spouse needs to confirm. Your history will be kept.")
        )
        buttons = Row(
            Button.danger("Confirm divorce", f"divorce:{marriage.id}:confirm").emoji("💔"),
            Button.secondary("Keep marriage", f"divorce:{marriage.id}:cancel").emoji("💗"),
        )
        await self._reply(ctx, "", embeds=[embed], components=[buttons])

    async def marriage_profile(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        target_id = await self._target(ctx, default_to_self=True)
        if target_id is None:
            return

        marriage = await self.db.get_active_marriage(str(ctx.server_id), target_id)
        if marriage is None:
            if target_id == str(ctx.author_id):
                description = "You're single. Use `/marry @user` to change that."
            else:
                description = f"<@{target_id}> is single."
            embed = (
                Embed()
                .title("💔 Single")
                .description(description)
                .color(GRAY)
                .footer("Per-server marriages • /marriage to check again")
            )
            await self._reply(ctx, "", embeds=[embed])
            return

        spouse_id = marriage.spouse_of(target_id)
        if spouse_id is None:  # pragma: no cover - defensive
            await self._reply(ctx, "💔 I couldn't read that marriage.")
            return

        claim = await self.db.get_daily_claim(marriage.id, target_id)
        today = utc_day()
        if claim is not None and claim.last_claim_date == today:
            daily_status = f"Claimed today · {claim.streak}-day streak"
        else:
            daily_status = "Available today"

        next_date = next_anniversary(marriage.married_at)
        next_days = days_until_anniversary(marriage.married_at)
        embed = (
            Embed()
            .title("💞 Marriage profile")
            .description(f"<@{target_id}> & <@{spouse_id}>")
            .color(PINK)
            .field("Together since", format_date(parse_iso(marriage.married_at)), inline=True)
            .field("Days together", str(days_together(marriage.married_at)), inline=True)
            .field("Affection", f"❤️ {marriage.affection}", inline=True)
            .field("Gifts exchanged", f"🎁 {marriage.gifts}", inline=True)
            .field(
                "Next anniversary",
                f"{format_date(next_date)} ({relative_days(next_days)})",
                inline=False,
            )
            .field("Daily check-in", daily_status, inline=False)
            .footer("Server-scoped marriage • /daily and /gift grow your bond")
        )
        await self._reply(ctx, "", embeds=[embed])

    async def daily(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        try:
            result = await self.db.claim_daily(str(ctx.server_id), str(ctx.author_id))
        except NoMarriage:
            await self._reply(ctx, "💔 You need to be married in this server first.")
            return
        except Exception:
            self.logger.exception("Daily claim failed")
            await self._reply(ctx, "❌ I couldn't claim your daily affection. Please try again.")
            return

        spouse_id = result.marriage.spouse_of(str(ctx.author_id))
        spouse = f"<@{spouse_id}>" if spouse_id else "your spouse"
        next_reset = parse_iso(result.next_claim_at).strftime("%H:%M UTC")

        if not result.claimed:
            embed = (
                Embed()
                .title("⏳ Already claimed")
                .description("You've already shared today's affection. Come back after 00:00 UTC.")
                .color(GRAY)
                .field("Current streak", f"{result.streak} days", inline=True)
                .field("Total affection", f"❤️ {result.marriage.affection}", inline=True)
                .footer(f"Next check-in after {next_reset}")
            )
            await self._reply(ctx, "", embeds=[embed])
            return

        embed = (
            Embed()
            .title("💞 Daily affection")
            .description(f"<@{ctx.author_id}> and {spouse} grew a little closer today.")
            .color(PINK)
            .field("Affection gained", f"+{result.points}", inline=True)
            .field("Streak", f"{result.streak} days", inline=True)
            .field("Total affection", f"❤️ {result.marriage.affection}", inline=True)
            .footer("Resets at 00:00 UTC • keep the streak alive")
        )
        await self._reply(ctx, "", embeds=[embed])

    async def gift(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        if not (ctx.args or "").strip():
            await self._reply(ctx, "", embeds=[self._gift_catalog()])
            return

        gift = resolve_gift(ctx.args)
        if gift is None:
            await self._reply(
                ctx,
                "",
                embeds=[
                    self._gift_catalog("I don't know that gift. Pick one from the catalog below.")
                ],
            )
            return

        try:
            result = await self.db.send_gift(str(ctx.server_id), str(ctx.author_id), gift)
        except NoMarriage:
            await self._reply(ctx, "💔 You need to be married in this server first.")
            return
        except GiftLimitReached as exc:
            await self._reply(ctx, f"🎁 {exc}")
            return
        except NotMarriageMember:
            await self._reply(ctx, "💔 You are not part of that marriage.")
            return
        except Exception:
            self.logger.exception("Gift send failed")
            await self._reply(ctx, "❌ I couldn't send that gift. Please try again.")
            return

        embed = (
            Embed()
            .title("🎁 A gift for your love")
            .description(
                f"<@{ctx.author_id}> gave <@{result.recipient_id}> "
                f"a **{result.gift.label}** {result.gift.emoji}."
            )
            .color(PINK)
            .field("Affection gained", f"+{result.gift.points}", inline=True)
            .field("Total affection", f"❤️ {result.marriage.affection}", inline=True)
            .field("Gifts left today", str(result.remaining_today), inline=True)
            .footer(f"Gift limit: {GIFTS_PER_DAY} per person per day")
        )
        await self._reply(ctx, "", embeds=[embed])

    def _gift_catalog(self, note: str = "") -> Embed:
        description = (
            "Gifts are free tokens of affection. Choose one with `/gift <name>`.\n"
            f"Each person can send **{GIFTS_PER_DAY} gifts per day**."
        )
        if note:
            description = f"{note}\n\n{description}"
        embed = Embed().title("🎁 Gift catalog").description(description).color(PINK)
        for gift in GIFTS:
            embed.field(
                f"{gift.emoji} {gift.label}",
                f"+{gift.points} affection",
                inline=True,
            )
        return embed.footer("Daily limits reset at 00:00 UTC")

    async def compatibility(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        if (ctx.args or "").strip():
            target_id = await self._target(ctx)
            if target_id is None:
                return
        else:
            marriage = await self.db.get_active_marriage(str(ctx.server_id), str(ctx.author_id))
            if marriage is None:
                await self._reply(
                    ctx,
                    "💘 Mention someone, or get married first and I'll compare you with your spouse.",
                )
                return
            target_id = marriage.spouse_of(str(ctx.author_id))
            if target_id is None:  # pragma: no cover - defensive
                await self._reply(ctx, "💔 I couldn't find your spouse.")
                return

        score = compatibility_score(str(ctx.server_id), str(ctx.author_id), target_id)
        embed = (
            Embed()
            .title("💘 Compatibility")
            .description(
                f"<@{ctx.author_id}> + <@{target_id}>\n\n`{progress_bar(score)}` **{score}/100**"
            )
            .color(PINK)
            .field("Verdict", f"**{compatibility_label(score)}**", inline=False)
            .footer("Just for fun — not a real compatibility test.")
        )
        await self._reply(ctx, "", embeds=[embed])

    async def anniversary(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        marriage = await self.db.get_active_marriage(str(ctx.server_id), str(ctx.author_id))
        if marriage is None:
            await self._reply(ctx, "💔 You're not married in this server.")
            return

        spouse_id = marriage.spouse_of(str(ctx.author_id))
        if spouse_id is None:  # pragma: no cover - defensive
            await self._reply(ctx, "💔 I couldn't find your spouse.")
            return

        start = parse_iso(marriage.married_at)
        next_date = next_anniversary(marriage.married_at)
        days_until = days_until_anniversary(marriage.married_at)
        if days_until == 0:
            title = "🎉 Happy anniversary!"
            description = (
                f"<@{ctx.author_id}> and <@{spouse_id}> celebrate their anniversary today. "
                "Congratulations!"
            )
        else:
            title = "📅 Anniversary countdown"
            description = (
                f"<@{ctx.author_id}> and <@{spouse_id}> have been together for "
                f"**{days_together(marriage.married_at)} days**."
            )

        embed = (
            Embed()
            .title(title)
            .description(description)
            .color(PINK)
            .field("Married on", format_date(start), inline=True)
            .field("Next anniversary", format_date(next_date), inline=True)
            .field("Countdown", relative_days(days_until), inline=True)
            .field("Shared affection", f"❤️ {marriage.affection}", inline=True)
            .footer("Anniversaries follow the date you married.")
        )
        await self._reply(ctx, "", embeds=[embed])

    async def leaderboard(self, ctx: Any) -> None:
        if not await self._require_server(ctx):
            return
        marriages = await self.db.leaderboard(str(ctx.server_id), limit=10)
        if not marriages:
            await self._reply(
                ctx, "💞 No marriages in this server yet. Be the first with `/marry @user`!"
            )
            return

        medals = {0: "🥇", 1: "🥈", 2: "🥉"}
        embed = (
            Embed()
            .title("🏆 Love leaderboard")
            .description("Top 10 active marriages in this server, ranked by shared affection.")
            .color(PINK)
        )
        for index, marriage in enumerate(marriages):
            prefix = medals.get(index, f"#{index + 1}")
            embed.field(
                f"{prefix} <@{marriage.partner_a}> & <@{marriage.partner_b}>",
                f"❤️ {marriage.affection} • 🎁 {marriage.gifts} gifts",
                inline=False,
            )
        embed.footer("Only this server's marriages are counted.")
        await self._reply(ctx, "", embeds=[embed])

    # ------------------------------------------------------------------ #
    # Button handlers
    # ------------------------------------------------------------------ #
    async def on_proposal_button(self, ic: Any) -> None:
        match = self._proposal_pattern.match(str(ic.custom_id or ""))
        if not match:
            return
        proposal_id, action = match.groups()

        proposal = await self.db.get_proposal(proposal_id)
        if proposal is None:
            await self._ephemeral(ic, "This proposal no longer exists.")
            return
        if ic.server_id is not None and str(ic.server_id) != proposal.server_id:
            await self._ephemeral(ic, "This proposal belongs to another server.")
            return
        if proposal.status != "pending":
            await self._ephemeral(ic, "This proposal is already closed.")
            return

        actor_id = str(ic.user_id)
        if action in {"accept", "decline"} and actor_id != proposal.target_id:
            await self._ephemeral(ic, f"Only <@{proposal.target_id}> can answer this proposal.")
            return
        if action == "cancel" and actor_id != proposal.proposer_id:
            await self._ephemeral(ic, f"Only <@{proposal.proposer_id}> can cancel this proposal.")
            return

        try:
            result = await self.db.resolve_proposal(proposal_id, actor_id, action)
        except ProposalExpired:
            await self._ephemeral(ic, "⌛ This proposal has expired.")
            await self._update_interaction(
                ic, self._proposal_status_embed(proposal, status="expired")
            )
            return
        except AlreadyMarried as exc:
            await self._ephemeral(ic, f"💔 {exc}")
            updated = await self.db.get_proposal(proposal_id)
            await self._update_interaction(
                ic,
                self._proposal_status_embed(
                    updated or proposal,
                    status="cancelled",
                ),
            )
            return
        except (ProposalInactive, ProposalNotFound) as exc:
            await self._ephemeral(ic, str(exc))
            return
        except (NotProposalTarget, NotProposalProposer) as exc:
            await self._ephemeral(ic, str(exc))
            return
        except Exception:
            self.logger.exception("Proposal button failed")
            await self._ephemeral(ic, "❌ Something went wrong. Please try again.")
            return

        if action == "accept" and result.marriage is not None:
            embed = self._accepted_embed(result.marriage)
        else:
            embed = self._proposal_status_embed(result.proposal)
        await self._update_interaction(ic, embed)

    async def on_divorce_button(self, ic: Any) -> None:
        match = self._divorce_pattern.match(str(ic.custom_id or ""))
        if not match:
            return
        marriage_id, action = match.groups()

        marriage = await self.db.get_marriage_by_id(marriage_id)
        if marriage is None or marriage.status != "active":
            await self._ephemeral(ic, "That marriage is no longer active.")
            return
        if ic.server_id is not None and str(ic.server_id) != marriage.server_id:
            await self._ephemeral(ic, "That marriage belongs to another server.")
            return
        if not marriage.includes(str(ic.user_id)):
            await self._ephemeral(ic, "Only the two spouses can answer this.")
            return

        if action == "cancel":
            await self._update_interaction(
                ic,
                (
                    Embed()
                    .title("💗 Divorce cancelled")
                    .description("Your marriage is unchanged.")
                    .color(PINK)
                    .footer("Use /divorce again if you change your mind.")
                ),
            )
            return

        try:
            divorced = await self.db.divorce(marriage_id, str(ic.user_id))
        except (NoMarriage, NotMarriageMember) as exc:
            await self._ephemeral(ic, f"💔 {exc}")
            return
        except Exception:
            self.logger.exception("Divorce button failed")
            await self._ephemeral(ic, "❌ Something went wrong. Please try again.")
            return

        spouse_id = divorced.spouse_of(str(ic.user_id))
        spouse = f"<@{spouse_id}>" if spouse_id else "their spouse"
        embed = (
            Embed()
            .title("💔 Divorced")
            .description(f"<@{ic.user_id}> ended the marriage with {spouse}.")
            .color(GRAY)
            .field("Together since", format_date(parse_iso(divorced.married_at)), inline=True)
            .field("Days married", str(days_together(divorced.married_at)), inline=True)
            .footer("The marriage was archived, not deleted. You are both single again.")
        )
        await self._update_interaction(ic, embed)

    # ------------------------------------------------------------------ #
    # Event handlers
    # ------------------------------------------------------------------ #
    async def on_ready(self, me: Any) -> None:
        self.logger.info("Marriage Bot is online as %s (%s)", me.username, me.id)
        try:
            await self.bot.set_presence(status="online", activity=Activity.watching("love stories"))
        except Exception:
            self.logger.debug("Could not set presence", exc_info=True)
        try:
            expired = await self.db.expire_proposals()
            if expired:
                self.logger.info("Expired %s stale proposal(s) at startup", expired)
        except Exception:
            self.logger.warning("Could not expire stale proposals", exc_info=True)

    async def on_command_error(self, payload: Any) -> None:
        ctx = payload.get("ctx") if isinstance(payload, dict) else None
        error = payload.get("error") if isinstance(payload, dict) else payload
        if isinstance(error, MarriageError):
            message = str(error)
        else:
            message = "Something went wrong. Please try again."
            if isinstance(error, BaseException):
                self.logger.error(
                    "Command failed: %s",
                    error,
                    exc_info=(type(error), error, error.__traceback__),
                )
            else:
                self.logger.error("Command failed: %s", error)
        if ctx is not None:
            await self._reply(ctx, f"❌ {message}")

    async def on_error(self, error: Any) -> None:
        if isinstance(error, BaseException):
            self.logger.error(
                "Unhandled bot error: %s",
                error,
                exc_info=(type(error), error, error.__traceback__),
            )
        else:
            self.logger.error("Unhandled bot error: %s", error)

    # ------------------------------------------------------------------ #
    # Embed builders
    # ------------------------------------------------------------------ #
    def _proposal_embed(self, proposal: Proposal) -> Embed:
        return (
            Embed()
            .title("💍 A proposal!")
            .description(
                f"**<@{proposal.proposer_id}>** gets down on one knee and asks "
                f"**<@{proposal.target_id}>**...\n\nWill you marry them?"
            )
            .color(PINK)
            .field(
                "Who can answer?",
                f"Only <@{proposal.target_id}> can accept or decline.",
                inline=False,
            )
            .field(
                "Expires",
                f"{format_timestamp(proposal.expires_at)} "
                f"({PROPOSAL_TTL_MINUTES} minutes from creation)",
                inline=False,
            )
            .footer("Per-server marriage • the proposer can withdraw this proposal")
        )

    def _proposal_status_embed(self, proposal: Proposal, *, status: str | None = None) -> Embed:
        state = status or proposal.status
        if state == "declined":
            title = "💔 Proposal declined"
            description = f"<@{proposal.target_id}> declined <@{proposal.proposer_id}>'s proposal."
            color = RED
        elif state == "cancelled":
            title = "↩️ Proposal withdrawn"
            description = f"<@{proposal.proposer_id}> withdrew the proposal."
            color = GRAY
        elif state == "expired":
            title = "⌛ Proposal expired"
            description = (
                f"<@{proposal.proposer_id}>'s proposal to <@{proposal.target_id}> expired."
            )
            color = GRAY
        elif state == "accepted":
            title = "💍 Proposal accepted"
            description = f"<@{proposal.target_id}> accepted <@{proposal.proposer_id}>'s proposal."
            color = GREEN
        else:
            title = "💍 Proposal"
            description = f"<@{proposal.proposer_id}> proposed to <@{proposal.target_id}>."
            color = PINK
        return (
            Embed()
            .title(title)
            .description(description)
            .color(color)
            .footer("No marriage was created." if state != "accepted" else "Marriage created.")
        )

    def _accepted_embed(self, marriage: Marriage) -> Embed:
        return (
            Embed()
            .title("💍 Just married!")
            .description(
                f"<@{marriage.partner_a}> and <@{marriage.partner_b}> "
                "are now married in this server."
            )
            .color(GREEN)
            .field("Married", format_timestamp(marriage.married_at), inline=True)
            .field("Affection", "❤️ 0", inline=True)
            .field(
                "Next steps",
                "Use `/daily` for affection and `/gift` to send a gift.",
                inline=False,
            )
            .footer("Per-server marriage • /marriage to view the profile")
        )


def register_features(
    bot: Any, db: Database, logger: logging.Logger | None = None
) -> MarriageFeature:
    return MarriageFeature(bot, db, logger=logger).register()
