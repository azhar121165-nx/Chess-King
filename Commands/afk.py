import os
import time
import logging

import aiosqlite
import discord

from discord.ext import commands
from discord import app_commands

# ============================================================
# CHESS KING | PREMIUM AFK SYSTEM
# ============================================================

logger = logging.getLogger("ChessKing.AFK")

GOLD = 0xC9A86A
DARK = 0x171717

DB_PATH = os.getenv(
    "AFK_DB_PATH",
    os.getenv("BOT_DB_PATH", "bot_data.sqlite3")
)


# ============================================================
# DATABASE
# ============================================================

async def init_afk_database():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS afk_users (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                started_at REAL NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        await db.commit()


# ============================================================
# TIME FORMATTER
# ============================================================

def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))

    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)

    parts = []

    if days:
        parts.append(f"{days}d")

    if hours:
        parts.append(f"{hours}h")

    if minutes:
        parts.append(f"{minutes}m")

    if seconds or not parts:
        parts.append(f"{seconds}s")

    return " ".join(parts)


# ============================================================
# EMBED DESIGN
# ============================================================

def afk_embed(member, reason, started_at):

    embed = discord.Embed(
        title="♛ CHESS KING | AFK MODE",
        description=(
            f"**{member.display_name}**, your AFK status "
            "has been activated successfully."
        ),
        color=GOLD,
        timestamp=discord.utils.utcnow()
    )

    embed.add_field(
        name="✦ AFK REASON",
        value=reason[:1024],
        inline=False
    )

    embed.add_field(
        name="◷ STARTED",
        value=f"<t:{int(started_at)}:F>",
        inline=True
    )

    embed.add_field(
        name="◈ STATUS",
        value="`ACTIVE`",
        inline=True
    )

    embed.set_thumbnail(url=member.display_avatar.url)

    embed.set_footer(
        text="Chess King Premium • AFK Management"
    )

    return embed


def mention_embed(member, reason, started_at):

    elapsed = format_duration(time.time() - started_at)

    embed = discord.Embed(
        title="♛ CHESS KING | AFK NOTICE",
        description=(
            f"**My Lord is currently AFK.**\n\n"
            f"**Reason:** {reason}\n\n"
            f"**Away for:** {elapsed}"
        ),
        color=DARK
    )

    embed.set_thumbnail(url=member.display_avatar.url)

    embed.set_footer(
        text="Chess King Premium • AFK Protection"
    )

    return embed


def return_embed(member, duration):

    embed = discord.Embed(
        title="♛ CHESS KING | WELCOME BACK",
        description=(
            f"**Welcome back, My Lord {member.display_name}!**\n\n"
            "Your AFK status has been removed successfully."
        ),
        color=GOLD,
        timestamp=discord.utils.utcnow()
    )

    embed.add_field(
        name="◷ TOTAL AFK TIME",
        value=f"**{duration}**",
        inline=False
    )

    embed.set_thumbnail(url=member.display_avatar.url)

    embed.set_footer(
        text="Chess King Premium • Welcome Back"
    )

    return embed


def dm_embed(member, duration, started_at):

    embed = discord.Embed(
        title="♛ CHESS KING | AFK SESSION REPORT",
        description=(
            f"Welcome back, **{member.display_name}**.\n\n"
            "Your AFK session has ended. Here is your report."
        ),
        color=GOLD,
        timestamp=discord.utils.utcnow()
    )

    embed.add_field(
        name="◷ TOTAL TIME AWAY",
        value=f"**{duration}**",
        inline=False
    )

    embed.add_field(
        name="AFK STARTED",
        value=f"<t:{int(started_at)}:F>",
        inline=True
    )

    embed.add_field(
        name="AFK ENDED",
        value=f"<t:{int(time.time())}:F>",
        inline=True
    )

    embed.set_footer(
        text="Chess King Premium • Personal AFK Report"
    )

    return embed


# ============================================================
# AFK COG
# ============================================================

class AFK(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    # --------------------------------------------------------
    # AFK COMMAND
    # Supports /afk and ck afk
    # --------------------------------------------------------

    @commands.hybrid_command(
        name="afk",
        description="Set your AFK status with a reason."
    )
    @app_commands.describe(
        reason="Why are you going AFK?"
    )
    async def afk(
        self,
        ctx: commands.Context,
        *,
        reason: str = "No reason provided."
    ):

        if not ctx.guild:
            return await ctx.send(
                "This command can only be used inside a server."
            )

        reason = reason.strip()

        if not reason:
            reason = "No reason provided."

        if len(reason) > 500:
            return await ctx.send(
                "Your AFK reason cannot exceed 500 characters."
            )

        started_at = time.time()

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                INSERT INTO afk_users
                    (guild_id, user_id, reason, started_at)
                VALUES (?, ?, ?, ?)

                ON CONFLICT(guild_id, user_id)
                DO UPDATE SET
                    reason = excluded.reason,
                    started_at = excluded.started_at
            """, (
                ctx.guild.id,
                ctx.author.id,
                reason,
                started_at
            ))

            await db.commit()

        embed = afk_embed(
            ctx.author,
            reason,
            started_at
        )

        await ctx.send(embed=embed)

    # --------------------------------------------------------
    # MESSAGE LISTENER
    # Detects mentions and AFK returns
    # --------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message):

        if message.author.bot or not message.guild:
            return

        guild_id = message.guild.id
        user_id = message.author.id

        # ----------------------------------------------------
        # CHECK WHETHER AUTHOR IS RETURNING FROM AFK
        # ----------------------------------------------------

        async with aiosqlite.connect(DB_PATH) as db:

            async with db.execute("""
                SELECT reason, started_at
                FROM afk_users
                WHERE guild_id = ? AND user_id = ?
            """, (guild_id, user_id)) as cursor:

                own_afk = await cursor.fetchone()

            if own_afk:
                await db.execute("""
                    DELETE FROM afk_users
                    WHERE guild_id = ? AND user_id = ?
                """, (guild_id, user_id))

                await db.commit()

        if own_afk:

            reason, started_at = own_afk

            duration = format_duration(
                time.time() - started_at
            )

            # Send personal AFK report through DM
            try:
                await message.author.send(
                    embed=dm_embed(
                        message.author,
                        duration,
                        started_at
                    )
                )

            except discord.Forbidden:
                logger.info(
                    "Could not DM returning user %s",
                    user_id
                )

            except discord.HTTPException:
                logger.exception("AFK return DM failed.")

            # Welcome back in the channel
            try:
                await message.channel.send(
                    embed=return_embed(
                        message.author,
                        duration
                    )
                )

            except discord.HTTPException:
                logger.exception(
                    "AFK return announcement failed."
                )

        # ----------------------------------------------------
        # CHECK MENTIONED AFK USERS
        # ----------------------------------------------------

        mentioned_users = {
            member.id: member
            for member in message.mentions
            if member.id != message.author.id
        }

        if not mentioned_users:
            return

        async with aiosqlite.connect(DB_PATH) as db:

            placeholders = ",".join(
                "?" for _ in mentioned_users
            )

            query = f"""
                SELECT user_id, reason, started_at
                FROM afk_users
                WHERE guild_id = ?
                AND user_id IN ({placeholders})
            """

            async with db.execute(
                query,
                (guild_id, *mentioned_users.keys())
            ) as cursor:

                afk_records = await cursor.fetchall()

        for afk_user_id, reason, started_at in afk_records:

            member = mentioned_users.get(afk_user_id)

            if member is None:
                continue

            try:
                await message.reply(
                    embed=mention_embed(
                        member,
                        reason,
                        started_at
                    ),
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none()
                )

            except discord.HTTPException:
                logger.exception(
                    "Could not send AFK mention response."
                )


# ============================================================
# EXTENSION SETUP
# ============================================================

async def setup(bot):

    await init_afk_database()

    await bot.add_cog(AFK(bot))

    logger.info("Chess King AFK system loaded successfully.")
