import os
import re
import time
import asyncio
import logging

import discord
import aiosqlite

from discord.ext import commands
from discord import app_commands

# ============================================================
# CHESS KING PREMIUM TIMER SYSTEM
# Falcon-inspired functionality | Original Chess King design
# ============================================================

DB_PATH = os.getenv("TIMER_DB_PATH", "data/timers.db")

PURPLE = 0x392052
GOLD = 0xD4AF37
GREEN = 0x2ECC71
RED = 0xE74C3C
ORANGE = 0xF39C12

logger = logging.getLogger("ChessKing.Timer")


def parse_duration(value: str) -> int:
    """Parse durations such as 30s, 10m, 2h, 1d, 1h30m."""

    value = value.lower().replace(" ", "")
    pattern = r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?"

    match = re.fullmatch(pattern, value)

    if not match or not any(match.groups()):
        raise ValueError(
            "Invalid duration. Examples: `30s`, `10m`, `2h`, `1d`."
        )

    days, hours, minutes, seconds = [
        int(x or 0) for x in match.groups()
    ]

    total = (
        days * 86400
        + hours * 3600
        + minutes * 60
        + seconds
    )

    if total < 1:
        raise ValueError("Timer must be at least 1 second.")

    if total > 365 * 86400:
        raise ValueError("Maximum timer duration is 365 days.")

    return total


def format_duration(seconds: int) -> str:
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
    if seconds:
        parts.append(f"{seconds}s")

    return " ".join(parts) or "0s"


class TimerSystem(commands.Cog):

    timer_slash = app_commands.Group(
        name="timer",
        description="Chess King premium timer management."
    )

    def __init__(self, bot):
        self.bot = bot
        self.tasks = {}
        self.initialized = False

    async def cog_load(self):
        await self.initialize_database()
        await self.restore_timers()

    async def initialize_database(self):

        os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                CREATE TABLE IF NOT EXISTS timers (
                    message_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    event TEXT NOT NULL,
                    duration INTEGER NOT NULL,
                    end_at REAL,
                    remaining INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
            """)

            await db.commit()

        self.initialized = True
        logger.info("Chess King Timer database initialized.")

    # ========================================================
    # EMBEDS
    # ========================================================

    def timer_embed(self, event, duration, end_at=None,
                    status="running", remaining=None):

        if status == "running":
            color = GREEN
            status_text = "🟢 Running"
            countdown = f"<t:{int(end_at)}:R>"
        elif status == "paused":
            color = ORANGE
            status_text = "⏸️ Paused"
            countdown = format_duration(remaining)
        else:
            color = RED
            status_text = "🔴 Ended"
            countdown = "Timer stopped"

        embed = discord.Embed(
            title="⏱️ CHESS KING • TIMER",
            description=f"### {discord.utils.escape_markdown(event)}",
            color=color,
            timestamp=discord.utils.utcnow()
        )

        embed.add_field(
            name="Status",
            value=status_text,
            inline=True
        )

        embed.add_field(
            name="Duration",
            value=format_duration(duration),
            inline=True
        )

        embed.add_field(
            name="Time Remaining",
            value=countdown,
            inline=True
        )

        if status == "running":
            embed.add_field(
                name="Ends",
                value=f"<t:{int(end_at)}:F>",
                inline=False
            )

        embed.set_footer(
            text="Chess King • Premium Timer System"
        )

        return embed

    async def update_timer_message(self, message_id):

        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row

            cursor = await db.execute(
                "SELECT * FROM timers WHERE message_id = ?",
                (message_id,)
            )

            row = await cursor.fetchone()

        if not row:
            return

        channel = self.bot.get_channel(row["channel_id"])

        if channel is None:
            try:
                channel = await self.bot.fetch_channel(
                    row["channel_id"]
                )
            except (discord.NotFound, discord.Forbidden):
                return

        try:
            message = await channel.fetch_message(message_id)

            embed = self.timer_embed(
                row["event"],
                row["duration"],
                row["end_at"],
                row["status"],
                row["remaining"]
            )

            await message.edit(embed=embed)

        except (discord.NotFound, discord.Forbidden):
            pass

    # ========================================================
    # TIMER CREATION
    # ========================================================

    async def create_timer(self, channel, user, duration, event):

        end_at = time.time() + duration

        embed = self.timer_embed(
            event,
            duration,
            end_at,
            "running"
        )

        message = await channel.send(
            content=f"⏱️ **Timer created by {user.mention}**",
            embed=embed
        )

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                INSERT INTO timers (
                    message_id,
                    guild_id,
                    channel_id,
                    user_id,
                    event,
                    duration,
                    end_at,
                    remaining,
                    status,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                message.id,
                channel.guild.id,
                channel.id,
                user.id,
                event,
                duration,
                end_at,
                duration,
                "running",
                time.time()
            ))

            await db.commit()

        self.start_task(message.id, duration)

        return message

    # ========================================================
    # BACKGROUND TIMER
    # ========================================================

    def start_task(self, message_id, seconds):

        old_task = self.tasks.get(message_id)

        if old_task and not old_task.done():
            old_task.cancel()

        self.tasks[message_id] = asyncio.create_task(
            self.timer_worker(message_id, seconds)
        )

    async def timer_worker(self, message_id, seconds):

        try:
            await asyncio.sleep(seconds)

            async with aiosqlite.connect(DB_PATH) as db:

                await db.execute("""
                    UPDATE timers
                    SET status = 'completed',
                        remaining = 0
                    WHERE message_id = ?
                    AND status = 'running'
                """, (message_id,))

                await db.commit()

            async with aiosqlite.connect(DB_PATH) as db:
                db.row_factory = aiosqlite.Row

                cursor = await db.execute(
                    "SELECT * FROM timers WHERE message_id = ?",
                    (message_id,)
                )

                row = await cursor.fetchone()

            if not row or row["status"] != "completed":
                return

            channel = self.bot.get_channel(row["channel_id"])

            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(
                        row["channel_id"]
                    )
                except (discord.NotFound, discord.Forbidden):
                    return

            embed = discord.Embed(
                title="⏰ TIMER COMPLETED",
                description=(
                    f"**{discord.utils.escape_markdown(row['event'])}**\n\n"
                    "Your timer has successfully finished!"
                ),
                color=GOLD,
                timestamp=discord.utils.utcnow()
            )

            embed.add_field(
                name="Created By",
                value=f"<@{row['user_id']}>",
                inline=True
            )

            embed.add_field(
                name="Duration",
                value=format_duration(row["duration"]),
                inline=True
            )

            embed.set_footer(
                text="Chess King • Timer System"
            )

            await channel.send(
                content=f"⏰ <@{row['user_id']}>",
                embed=embed,
                allowed_mentions=discord.AllowedMentions(
                    users=True
                )
            )

            await self.update_timer_message(message_id)

        except asyncio.CancelledError:
            raise

        except Exception:
            logger.exception(
                "Timer worker failed: %s", message_id
            )

        finally:
            self.tasks.pop(message_id, None)

    # ========================================================
    # RESTORE TIMERS AFTER RESTART
    # ========================================================

    async def restore_timers(self):

        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row

            cursor = await db.execute("""
                SELECT * FROM timers
                WHERE status = 'running'
            """)

            rows = await cursor.fetchall()

        for row in rows:

            remaining = max(
                0,
                int(row["end_at"] - time.time())
            )

            if remaining <= 0:

                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("""
                        UPDATE timers
                        SET status = 'completed',
                            remaining = 0
                        WHERE message_id = ?
                        AND status = 'running'
                    """, (row["message_id"],))

                    await db.commit()

                # Run completion notification for expired timers.
                self.start_task(row["message_id"], 0)

            else:
                self.start_task(
                    row["message_id"],
                    remaining
                )

        logger.info("Restored %s running timers.", len(rows))

    # ========================================================
    # PERMISSION CHECK
    # ========================================================

    def can_manage_timer(self, member, owner_id):

        return (
            member.id == owner_id
            or member.guild_permissions.manage_guild
            or member.guild_permissions.administrator
        )

    async def get_timer(self, message_id):

        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row

            cursor = await db.execute(
                "SELECT * FROM timers WHERE message_id = ?",
                (message_id,)
            )

            return await cursor.fetchone()

    # ========================================================
    # PAUSE
    # ========================================================

    async def pause_timer(self, message_id):

        row = await self.get_timer(message_id)

        if not row or row["status"] != "running":
            return False, "This timer is not currently running."

        remaining = max(
            0,
            int(row["end_at"] - time.time())
        )

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                UPDATE timers
                SET status = 'paused',
                    remaining = ?,
                    end_at = NULL
                WHERE message_id = ?
                AND status = 'running'
            """, (remaining, message_id))

            await db.commit()

        task = self.tasks.get(message_id)

        if task and not task.done():
            task.cancel()

        await self.update_timer_message(message_id)

        return True, f"Timer paused with **{format_duration(remaining)}** remaining."

    # ========================================================
    # RESUME
    # ========================================================

    async def resume_timer(self, message_id):

        row = await self.get_timer(message_id)

        if not row or row["status"] != "paused":
            return False, "This timer is not paused."

        end_at = time.time() + row["remaining"]

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                UPDATE timers
                SET status = 'running',
                    end_at = ?
                WHERE message_id = ?
                AND status = 'paused'
            """, (end_at, message_id))

            await db.commit()

        self.start_task(message_id, row["remaining"])

        await self.update_timer_message(message_id)

        return True, "Timer successfully resumed!"

    # ========================================================
    # END
    # ========================================================

    async def end_timer(self, message_id):

        row = await self.get_timer(message_id)

        if not row or row["status"] not in ("running", "paused"):
            return False, "This timer is already finished or does not exist."

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                UPDATE timers
                SET status = 'ended',
                    remaining = 0,
                    end_at = NULL
                WHERE message_id = ?
            """, (message_id,))

            await db.commit()

        task = self.tasks.get(message_id)

        if task and not task.done():
            task.cancel()

        await self.update_timer_message(message_id)

        return True, "Timer successfully ended."

    # ========================================================
    # PREFIX COMMANDS
    # Usage: ck timer start 10m Event
    # ========================================================

    @commands.group(
        name="timer",
        invoke_without_command=True
    )
    async def timer_prefix(self, ctx):

        await ctx.send(
            "**⏱️ Chess King Timer Help**\n\n"
            "`ck timer start 10m Event`\n"
            "`ck timer pause MESSAGE_ID`\n"
            "`ck timer resume MESSAGE_ID`\n"
            "`ck timer end MESSAGE_ID`"
        )

    @timer_prefix.command(name="start")
    async def prefix_start(self, ctx, duration: str, *, event: str):

        try:
            seconds = parse_duration(duration)
        except ValueError as error:
            return await ctx.send(f"❌ {error}")

        await self.create_timer(
            ctx.channel,
            ctx.author,
            seconds,
            event
        )

    @timer_prefix.command(name="pause")
    async def prefix_pause(self, ctx, message_id: int):

        row = await self.get_timer(message_id)

        if not row:
            return await ctx.send("❌ Timer not found.")

        if not self.can_manage_timer(ctx.author, row["user_id"]):
            return await ctx.send("❌ You cannot manage this timer.")

        success, message = await self.pause_timer(message_id)

        await ctx.send(
            f"⏸️ {message}" if success else f"❌ {message}"
        )

    @timer_prefix.command(name="resume")
    async def prefix_resume(self, ctx, message_id: int):

        row = await self.get_timer(message_id)

        if not row:
            return await ctx.send("❌ Timer not found.")

        if not self.can_manage_timer(ctx.author, row["user_id"]):
            return await ctx.send("❌ You cannot manage this timer.")

        success, message = await self.resume_timer(message_id)

        await ctx.send(
            f"▶️ {message}" if success else f"❌ {message}"
        )

    @timer_prefix.command(name="end")
    async def prefix_end(self, ctx, message_id: int):

        row = await self.get_timer(message_id)

        if not row:
            return await ctx.send("❌ Timer not found.")

        if not self.can_manage_timer(ctx.author, row["user_id"]):
            return await ctx.send("❌ You cannot manage this timer.")

        success, message = await self.end_timer(message_id)

        await ctx.send(
            f"🛑 {message}" if success else f"❌ {message}"
        )

    # ========================================================
    # GLOBAL SLASH COMMANDS
    # ========================================================

    @timer_slash.command(
        name="start",
        description="Start a premium countdown timer."
    )
    @app_commands.guild_only()
    @app_commands.describe(
        duration="Example: 30s, 10m, 2h, 1d",
        event="What is this timer for?"
    )
    async def slash_start(
        self,
        interaction: discord.Interaction,
        duration: str,
        event: str
    ):

        try:
            seconds = parse_duration(duration)
        except ValueError as error:
            return await interaction.response.send_message(
                f"❌ {error}",
                ephemeral=True
            )

        await interaction.response.defer()

        message = await self.create_timer(
            interaction.channel,
            interaction.user,
            seconds,
            event
        )

        await interaction.followup.send(
            f"✅ Timer started! [View Timer]({message.jump_url})",
            ephemeral=True
        )

    @timer_slash.command(
        name="pause",
        description="Pause a running timer."
    )
    @app_commands.guild_only()
    async def slash_pause(
        self,
        interaction: discord.Interaction,
        message_id: str
    ):

        if not message_id.isdigit():
            return await interaction.response.send_message(
                "❌ Enter a valid timer message ID.",
                ephemeral=True
            )

        mid = int(message_id)
        row = await self.get_timer(mid)

        if not row:
            return await interaction.response.send_message(
                "❌ Timer not found.",
                ephemeral=True
            )

        if not self.can_manage_timer(interaction.user, row["user_id"]):
            return await interaction.response.send_message(
                "❌ You cannot manage this timer.",
                ephemeral=True
            )

        success, message = await self.pause_timer(mid)

        await interaction.response.send_message(
            f"⏸️ {message}" if success else f"❌ {message}",
            ephemeral=True
        )

    @timer_slash.command(
        name="resume",
        description="Resume a paused timer."
    )
    @app_commands.guild_only()
    async def slash_resume(
        self,
        interaction: discord.Interaction,
        message_id: str
    ):

        if not message_id.isdigit():
            return await interaction.response.send_message(
                "❌ Enter a valid timer message ID.",
                ephemeral=True
            )

        mid = int(message_id)
        row = await self.get_timer(mid)

        if not row:
            return await interaction.response.send_message(
                "❌ Timer not found.",
                ephemeral=True
            )

        if not self.can_manage_timer(interaction.user, row["user_id"]):
            return await interaction.response.send_message(
                "❌ You cannot manage this timer.",
                ephemeral=True
            )

        success, message = await self.resume_timer(mid)

        await interaction.response.send_message(
            f"▶️ {message}" if success else f"❌ {message}",
            ephemeral=True
        )

    @timer_slash.command(
        name="end",
        description="End a running or paused timer."
    )
    @app_commands.guild_only()
    async def slash_end(
        self,
        interaction: discord.Interaction,
        message_id: str
    ):

        if not message_id.isdigit():
            return await interaction.response.send_message(
                "❌ Enter a valid timer message ID.",
                ephemeral=True
            )

        mid = int(message_id)
        row = await self.get_timer(mid)

        if not row:
            return await interaction.response.send_message(
                "❌ Timer not found.",
                ephemeral=True
            )

        if not self.can_manage_timer(interaction.user, row["user_id"]):
            return await interaction.response.send_message(
                "❌ You cannot manage this timer.",
                ephemeral=True
            )

        success, message = await self.end_timer(mid)

        await interaction.response.send_message(
            f"🛑 {message}" if success else f"❌ {message}",
            ephemeral=True
        )


async def setup(bot):
    await bot.add_cog(TimerSystem(bot))
