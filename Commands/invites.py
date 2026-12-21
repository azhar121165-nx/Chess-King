import os
import asyncio
import logging
from datetime import datetime, timezone, timedelta

import discord
import aiosqlite
from discord.ext import commands
from discord import app_commands

from database.db import DB_PATH

# ============================================================
# CHESS KING | PREMIUM INVITE TRACKING
# ============================================================

TEAL = 0x000000
PAGE_SIZE = 10
FAKE_ACCOUNT_DAYS = 7

logger = logging.getLogger("ChessKing.Invites")


# ============================================================
# DATABASE
# ============================================================

class InviteDB:

    @staticmethod
    async def initialize():
        os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                CREATE TABLE IF NOT EXISTS invite_members (
                    guild_id INTEGER NOT NULL,
                    member_id INTEGER NOT NULL,
                    inviter_id INTEGER,
                    present INTEGER NOT NULL DEFAULT 1,
                    total_joins INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (guild_id, member_id)
                )
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS invite_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    member_id INTEGER NOT NULL,
                    inviter_id INTEGER,
                    event_type TEXT NOT NULL,
                    is_fake INTEGER NOT NULL DEFAULT 0,
                    is_rejoin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS invite_snapshots (
                    guild_id INTEGER NOT NULL,
                    invite_code TEXT NOT NULL,
                    uses INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, invite_code)
                )
            """)

            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_invite_events
                ON invite_events(guild_id, inviter_id, event_type)
            """)

            await db.commit()

    @staticmethod
    async def member_record(guild_id, member_id):
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("""
                SELECT inviter_id, present, total_joins
                FROM invite_members
                WHERE guild_id = ? AND member_id = ?
            """, (guild_id, member_id)) as cursor:
                return await cursor.fetchone()

    @staticmethod
    async def record_join(member, inviter_id, is_fake):

        guild_id = member.guild.id
        member_id = member.id

        previous = await InviteDB.member_record(
            guild_id, member_id
        )

        old_inviter = previous[0] if previous else None
        was_present = bool(previous[1]) if previous else False

        is_rejoin = previous is not None and not was_present

        # Preserve original attribution if a rejoin cannot be
        # attributed to a new invite.
        if inviter_id is None:
            inviter_id = old_inviter

        now = datetime.now(timezone.utc).isoformat()

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                INSERT INTO invite_members (
                    guild_id, member_id, inviter_id,
                    present, total_joins
                )
                VALUES (?, ?, ?, 1, 1)
                ON CONFLICT(guild_id, member_id)
                DO UPDATE SET
                    inviter_id = COALESCE(
                        excluded.inviter_id,
                        invite_members.inviter_id
                    ),
                    present = 1,
                    total_joins = invite_members.total_joins + 1
            """, (guild_id, member_id, inviter_id))

            await db.execute("""
                INSERT INTO invite_events (
                    guild_id, member_id, inviter_id,
                    event_type, is_fake, is_rejoin, created_at
                )
                VALUES (?, ?, ?, 'join', ?, ?, ?)
            """, (
                guild_id,
                member_id,
                inviter_id,
                int(is_fake),
                int(is_rejoin),
                now
            ))

            await db.commit()

    @staticmethod
    async def record_leave(member):

        guild_id = member.guild.id
        member_id = member.id

        previous = await InviteDB.member_record(
            guild_id, member_id
        )

        if not previous or not previous[1]:
            return

        inviter_id = previous[0]

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                UPDATE invite_members
                SET present = 0
                WHERE guild_id = ? AND member_id = ?
            """, (guild_id, member_id))

            await db.execute("""
                INSERT INTO invite_events (
                    guild_id, member_id, inviter_id,
                    event_type, created_at
                )
                VALUES (?, ?, ?, 'leave', ?)
            """, (
                guild_id,
                member_id,
                inviter_id,
                datetime.now(timezone.utc).isoformat()
            ))

            await db.commit()

    @staticmethod
    async def get_stats(guild_id, user_id):

        async with aiosqlite.connect(DB_PATH) as db:

            async with db.execute("""
                SELECT
                    COALESCE(SUM(
                        CASE WHEN event_type = 'join'
                        THEN 1 ELSE 0 END
                    ), 0),

                    COALESCE(SUM(
                        CASE WHEN event_type = 'leave'
                        THEN 1 ELSE 0 END
                    ), 0),

                    COALESCE(SUM(
                        CASE WHEN event_type = 'join'
                        THEN is_fake ELSE 0 END
                    ), 0),

                    COALESCE(SUM(
                        CASE WHEN event_type = 'join'
                        THEN is_rejoin ELSE 0 END
                    ), 0)

                FROM invite_events
                WHERE guild_id = ? AND inviter_id = ?
            """, (guild_id, user_id)) as cursor:

                return await cursor.fetchone()

    @staticmethod
    async def leaderboard(guild_id):

        async with aiosqlite.connect(DB_PATH) as db:

            async with db.execute("""
                SELECT
                    inviter_id,

                    SUM(CASE WHEN event_type = 'join'
                        THEN 1 ELSE 0 END) AS joins,

                    SUM(CASE WHEN event_type = 'leave'
                        THEN 1 ELSE 0 END) AS leaves,

                    SUM(CASE WHEN event_type = 'join'
                        THEN is_fake ELSE 0 END) AS fake,

                    SUM(CASE WHEN event_type = 'join'
                        THEN is_rejoin ELSE 0 END) AS rejoins

                FROM invite_events

                WHERE guild_id = ?
                AND inviter_id IS NOT NULL

                GROUP BY inviter_id

                HAVING joins > 0

                ORDER BY joins DESC, leaves ASC
            """, (guild_id,)) as cursor:

                return await cursor.fetchall()


# ============================================================
# PREMIUM LEADERBOARD
# ============================================================

class LeaderboardView(discord.ui.View):

    def __init__(self, ctx, entries):

        super().__init__(timeout=180)

        self.ctx = ctx
        self.entries = entries
        self.page = 0

        self.pages = max(
            1,
            (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE
        )

        self.update_buttons()

    def update_buttons(self):

        self.first.disabled = self.page == 0
        self.previous.disabled = self.page == 0

        self.next.disabled = self.page >= self.pages - 1
        self.last.disabled = self.page >= self.pages - 1

        self.indicator.label = (
            f"Page {self.page + 1}/{self.pages}"
        )

    def make_embed(self):

        start = self.page * PAGE_SIZE
        current = self.entries[start:start + PAGE_SIZE]

        embed = discord.Embed(
            title="Invite Leaderboard",
            description=(
                "🏆 **Top Inviters**\n"
                "━━━━━━━━━━━━━━━━━━━━"
            ),
            color=TEAL,
            timestamp=datetime.now(timezone.utc)
        )

        if not current:
            embed.description += "\n\nNo invite records found."
        else:
            lines = []

            medals = ["🥇", "🥈", "🥉"]

            for position, row in enumerate(current, start=start + 1):

                user_id, joins, leaves, fake, rejoins = row

                medal = (
                    medals[position - 1]
                    if position <= 3 else f"`#{position:02}`"
                )

                lines.append(
                    f"{medal} <@{user_id}>\n"
                    f"　↳ **{joins} Invites** "
                    f"• {leaves} Leaves "
                    f"• {fake} Fake "
                    f"• {rejoins} Rejoins"
                )

            embed.description += "\n\n" + "\n\n".join(lines)

        embed.set_footer(
            text=(
                f"Chess King • {self.ctx.guild.name}"
                f" • Page {self.page + 1}/{self.pages}"
            ),
            icon_url=(
                self.ctx.guild.icon.url
                if self.ctx.guild.icon else discord.Embed.Empty
            )
        )

        return embed

    async def interaction_check(self, interaction):

        if interaction.user.id != self.ctx.author.id:

            await interaction.response.send_message(
                "These leaderboard controls belong to another user.",
                ephemeral=True
            )

            return False

        return True

    async def move(self, interaction, page):

        self.page = max(
            0,
            min(page, self.pages - 1)
        )

        self.update_buttons()

        await interaction.response.edit_message(
            embed=self.make_embed(),
            view=self
        )

    @discord.ui.button(
        emoji="⏮️",
        style=discord.ButtonStyle.secondary
    )
    async def first(self, interaction, button):
        await self.move(interaction, 0)

    @discord.ui.button(
        emoji="◀️",
        style=discord.ButtonStyle.secondary
    )
    async def previous(self, interaction, button):
        await self.move(interaction, self.page - 1)

    @discord.ui.button(
        label="Page 1/1",
        style=discord.ButtonStyle.primary,
        disabled=True
    )
    async def indicator(self, interaction, button):
        pass

    @discord.ui.button(
        emoji="▶️",
        style=discord.ButtonStyle.secondary
    )
    async def next(self, interaction, button):
        await self.move(interaction, self.page + 1)

    @discord.ui.button(
        emoji="⏭️",
        style=discord.ButtonStyle.secondary
    )
    async def last(self, interaction, button):
        await self.move(interaction, self.pages - 1)


# ============================================================
# INVITE TRACKING COG
# ============================================================

class Invites(commands.Cog):

    def __init__(self, bot):

        self.bot = bot

        self.invite_cache = {}
        self.invite_lock = asyncio.Lock()

    async def cog_load(self):

        await InviteDB.initialize()

        logger.info("Premium invite tracking initialized.")

    # --------------------------------------------------------
    # INVITE CACHE
    # --------------------------------------------------------

    async def refresh_invites(self, guild):

        try:

            invites = await guild.invites()

            async with self.invite_lock:

                self.invite_cache[guild.id] = {
                    invite.code: invite.uses or 0
                    for invite in invites
                }

            async with aiosqlite.connect(DB_PATH) as db:

                for invite in invites:

                    await db.execute("""
                        INSERT INTO invite_snapshots
                        (guild_id, invite_code, uses)
                        VALUES (?, ?, ?)

                        ON CONFLICT(guild_id, invite_code)
                        DO UPDATE SET uses = excluded.uses
                    """, (
                        guild.id,
                        invite.code,
                        invite.uses or 0
                    ))

                await db.commit()

        except discord.Forbidden:

            logger.warning(
                "Chess King needs Manage Server permission in %s",
                guild.name
            )

        except discord.HTTPException:

            logger.exception("Invite refresh failed.")

    @commands.Cog.listener()
    async def on_ready(self):

        for guild in self.bot.guilds:
            await self.refresh_invites(guild)

        logger.info("Invite cache refreshed.")

    @commands.Cog.listener()
    async def on_invite_create(self, invite):

        await self.refresh_invites(invite.guild)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite):

        await self.refresh_invites(invite.guild)

    # --------------------------------------------------------
    # FIND USED INVITE
    # --------------------------------------------------------

    async def find_used_inviter(self, guild):

        try:

            current_invites = await guild.invites()

        except (discord.Forbidden, discord.HTTPException):

            return None

        async with self.invite_lock:

            old = self.invite_cache.get(guild.id, {})

            changed = []

            for invite in current_invites:

                old_uses = old.get(invite.code, 0)
                new_uses = invite.uses or 0

                if new_uses > old_uses:

                    changed.append(invite)

            # Refresh cache before processing the next join.
            self.invite_cache[guild.id] = {
                invite.code: invite.uses or 0
                for invite in current_invites
            }

            # Multiple changed invite codes mean attribution
            # is ambiguous. Never silently assign the wrong inviter.
            if len(changed) != 1:
                return None

            used = changed[0]

            return used.inviter.id if used.inviter else None

    # --------------------------------------------------------
    # MEMBER JOIN
    # --------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_join(self, member):

        inviter_id = await self.find_used_inviter(member.guild)

        account_age = (
            datetime.now(timezone.utc) - member.created_at
        )

        is_fake = account_age < timedelta(
            days=FAKE_ACCOUNT_DAYS
        )

        await InviteDB.record_join(
            member,
            inviter_id,
            is_fake
        )

        logger.info(
            "Invite join tracked: %s in %s",
            member.id,
            member.guild.id
        )

    # --------------------------------------------------------
    # MEMBER LEAVE
    # --------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_remove(self, member):

        await InviteDB.record_leave(member)

    # ========================================================
    # PERSONAL INVITES
    # ========================================================

    @commands.hybrid_command(
        name="invites",
        description="View your invite statistics."
    )
    @app_commands.describe(
        member="Member whose invite statistics you want to view."
    )
    async def invites(self, ctx, member: discord.Member = None):

        member = member or ctx.author

        joins, leaves, fake, rejoins = (
            await InviteDB.get_stats(
                ctx.guild.id,
                member.id
            )
        )

        embed = discord.Embed(
            title="Invite Statistics",
            description=(
                f"**{member.mention}**\n"
                "Here is your invitation activity."
            ),
            color=TEAL,
            timestamp=datetime.now(timezone.utc)
        )

        embed.set_thumbnail(
            url=member.display_avatar.url
        )

        embed.add_field(
            name="Total Invites",
            value=f"**{joins}**",
            inline=False
        )

        embed.add_field(
            name="Joins",
            value=f"**{joins}**",
            inline=True
        )

        embed.add_field(
            name="Leaves",
            value=f"**{leaves}**",
            inline=True
        )

        embed.add_field(
            name="Fake",
            value=f"**{fake}**",
            inline=True
        )

        embed.add_field(
            name="Rejoins",
            value=f"**{rejoins}**",
            inline=True
        )

        embed.set_footer(
            text=f"Requested by {ctx.author}",
            icon_url=ctx.author.display_avatar.url
        )

        await ctx.send(embed=embed)

    # ========================================================
    # LEADERBOARD
    # ========================================================

    @commands.hybrid_command(
        name="inviteleaderboard",
        aliases=["inviteslb", "ilb"],
        description="View the server invite leaderboard."
    )
    async def inviteleaderboard(self, ctx):

        entries = await InviteDB.leaderboard(
            ctx.guild.id
        )

        view = LeaderboardView(ctx, entries)

        message = await ctx.send(
            embed=view.make_embed(),
            view=view
        )

        view.message = message

    # ========================================================
    # INVITE LOG
    # ========================================================

    @commands.hybrid_command(
        name="invitelog",
        description="View a member's detailed invite log."
    )
    @app_commands.describe(
        member="Member whose invite log you want to view."
    )
    async def invitelog(self, ctx, member: discord.Member = None):

        member = member or ctx.author

        joins, leaves, fake, rejoins = (
            await InviteDB.get_stats(
                ctx.guild.id,
                member.id
            )
        )

        embed = discord.Embed(
            title="Invite Log",
            description=(
                f"**» {member.display_name} has {joins} invites**\n\n"
                f"**Joins :** {joins}\n"
                f"**Leaves :** {leaves}\n"
                f"**Fake :** {fake}\n"
                f"**Rejoins :** {rejoins}\n\n"
                f"Requested by {ctx.author}"
            ),
            color=TEAL,
            timestamp=datetime.now(timezone.utc)
        )

        embed.set_thumbnail(
            url=member.display_avatar.url
        )

        embed.set_footer(
            text=f"Chess King • {ctx.guild.name}"
        )

        await ctx.send(embed=embed)


async def setup(bot):

    await bot.add_cog(Invites(bot))
