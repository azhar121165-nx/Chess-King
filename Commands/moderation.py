import discord
import aiosqlite
import logging

from datetime import timedelta
from discord.ext import commands
from database.db import DB_PATH


# ============================================================
# CHESS KING MODERATION SYSTEM
# ============================================================

PURPLE = 0x392052
GOLD = 0xD4AF37

logger = logging.getLogger("Chess King.Moderation")


class Moderation(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    # ========================================================
    # DATABASE
    # ========================================================

    async def initialize(self):

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                CREATE TABLE IF NOT EXISTS moderation_cases (
                    case_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    moderator_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    active INTEGER DEFAULT 1
                )
            """)

            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_moderation_guild_user
                ON moderation_cases(guild_id, user_id)
            """)

            await db.commit()

    async def create_case(self, ctx, user, action, reason):

        async with aiosqlite.connect(DB_PATH) as db:

            cursor = await db.execute("""
                INSERT INTO moderation_cases
                (guild_id, user_id, moderator_id, action, reason)
                VALUES (?, ?, ?, ?, ?)
            """, (
                ctx.guild.id,
                user.id,
                ctx.author.id,
                action,
                reason
            ))

            await db.commit()

            return cursor.lastrowid

    # ========================================================
    # EMBEDS
    # ========================================================

    def make_embed(self, title, description, color=PURPLE):

        embed = discord.Embed(
            title=f"♟ CHESS KING | {title}",
            description=description,
            color=color
        )

        embed.set_footer(
            text="Chess King • Advanced Moderation"
        )

        return embed

    # ========================================================
    # RESPONSE HANDLER
    # ========================================================

    async def respond(
        self,
        ctx,
        embed=None,
        message=None,
        ephemeral=False
    ):

        if ctx.interaction:

            if ctx.interaction.response.is_done():

                await ctx.interaction.followup.send(
                    content=message,
                    embed=embed,
                    ephemeral=ephemeral
                )

            else:

                await ctx.interaction.response.send_message(
                    content=message,
                    embed=embed,
                    ephemeral=ephemeral
                )

        else:

            await ctx.send(
                content=message,
                embed=embed
            )

    # ========================================================
    # TARGET PROTECTION
    # ========================================================

    async def check_target(self, ctx, member):

        if member.id == ctx.author.id:

            await self.respond(
                ctx,
                message="❌ You cannot moderate yourself.",
                ephemeral=True
            )

            return False

        if member.id == ctx.guild.owner_id:

            await self.respond(
                ctx,
                message="❌ You cannot moderate the server owner.",
                ephemeral=True
            )

            return False

        if ctx.author.id != ctx.guild.owner_id:

            if member.top_role >= ctx.author.top_role:

                await self.respond(
                    ctx,
                    message="❌ Your role must be higher than the target's role.",
                    ephemeral=True
                )

                return False

        bot_member = (
            ctx.guild.me
            or ctx.guild.get_member(self.bot.user.id)
        )

        if bot_member is None:
            return False

        if member.top_role >= bot_member.top_role:

            await self.respond(
                ctx,
                message="❌ Chess King cannot moderate this member because of role hierarchy.",
                ephemeral=True
            )

            return False

        return True

    # ========================================================
    # MEMBER NOTIFICATION
    # ========================================================

    async def notify_member(self, member, action, reason):

        try:

            embed = self.make_embed(
                f"SERVER {action}",
                f"You received a moderation action in a server.\n\n"
                f"**Action:** {action}\n"
                f"**Reason:** {reason}",
                GOLD
            )

            await member.send(embed=embed)

        except (discord.Forbidden, discord.HTTPException):
            pass

    # ========================================================
    # BAN
    # ========================================================

    @commands.hybrid_command(
        name="ban",
        description="Ban a member from the server."
    )
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def ban(self, ctx, member: discord.Member, *, reason="No reason provided"):

        if not await self.check_target(ctx, member):
            return

        await self.notify_member(member, "BANNED", reason)

        await member.ban(
            reason=f"{ctx.author}: {reason}"
        )

        case = await self.create_case(ctx, member, "BAN", reason)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "MEMBER BANNED",
                f"**Member:** {member.mention}\n"
                f"**Moderator:** {ctx.author.mention}\n"
                f"**Reason:** {reason}\n"
                f"**Case ID:** `#{case}`",
                GOLD
            )
        )

    # ========================================================
    # UNBAN
    # ========================================================

    @commands.hybrid_command(
        name="unban",
        description="Unban a user using their Discord ID."
    )
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def unban(self, ctx, user_id: str, *, reason="No reason provided"):

        if not user_id.isdigit():

            return await self.respond(
                ctx,
                message="❌ Enter a valid Discord user ID.",
                ephemeral=True
            )

        try:

            user = await self.bot.fetch_user(int(user_id))

            await ctx.guild.unban(
                user,
                reason=f"{ctx.author}: {reason}"
            )

        except discord.NotFound:

            return await self.respond(
                ctx,
                message="❌ This user is not banned.",
                ephemeral=True
            )

        case = await self.create_case(ctx, user, "UNBAN", reason)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "MEMBER UNBANNED",
                f"**User:** {user}\n"
                f"**Moderator:** {ctx.author.mention}\n"
                f"**Reason:** {reason}\n"
                f"**Case ID:** `#{case}`"
            )
        )

    # ========================================================
    # KICK
    # ========================================================

    @commands.hybrid_command(
        name="kick",
        description="Kick a member from the server."
    )
    @commands.guild_only()
    @commands.has_permissions(kick_members=True)
    @commands.bot_has_permissions(kick_members=True)
    async def kick(self, ctx, member: discord.Member, *, reason="No reason provided"):

        if not await self.check_target(ctx, member):
            return

        await self.notify_member(member, "KICKED", reason)

        await member.kick(
            reason=f"{ctx.author}: {reason}"
        )

        case = await self.create_case(ctx, member, "KICK", reason)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "MEMBER KICKED",
                f"**Member:** {member.mention}\n"
                f"**Moderator:** {ctx.author.mention}\n"
                f"**Reason:** {reason}\n"
                f"**Case ID:** `#{case}`"
            )
        )

    # ========================================================
    # SOFTBAN
    # ========================================================

    @commands.hybrid_command(
        name="softban",
        description="Ban and unban a member to remove recent messages."
    )
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def softban(self, ctx, member: discord.Member, *, reason="No reason provided"):

        if not await self.check_target(ctx, member):
            return

        await self.notify_member(member, "SOFTBANNED", reason)

        await member.ban(
            reason=f"Softban by {ctx.author}: {reason}",
            delete_message_seconds=604800
        )

        await ctx.guild.unban(
            member,
            reason="Softban completed."
        )

        case = await self.create_case(ctx, member, "SOFTBAN", reason)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "SOFTBAN COMPLETED",
                f"**Member:** {member}\n"
                f"**Messages removed:** Last 7 days\n"
                f"**Reason:** {reason}\n"
                f"**Case ID:** `#{case}`"
            )
        )

    # ========================================================
    # TIMEOUT
    # ========================================================

    @commands.hybrid_command(
        name="timeout",
        description="Timeout a member."
    )
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(moderate_members=True)
    async def timeout(
        self,
        ctx,
        member: discord.Member,
        minutes: commands.Range[int, 1, 40320],
        *,
        reason="No reason provided"
    ):

        if not await self.check_target(ctx, member):
            return

        await self.notify_member(member, "TIMED OUT", reason)

        await member.timeout(
            timedelta(minutes=minutes),
            reason=f"{ctx.author}: {reason}"
        )

        case = await self.create_case(ctx, member, "TIMEOUT", reason)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "MEMBER TIMED OUT",
                f"**Member:** {member.mention}\n"
                f"**Duration:** {minutes} minutes\n"
                f"**Reason:** {reason}\n"
                f"**Case ID:** `#{case}`"
            )
        )

    # ========================================================
    # UNTIMEOUT
    # ========================================================

    @commands.hybrid_command(
        name="untimeout",
        description="Remove a member's timeout."
    )
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(moderate_members=True)
    async def untimeout(self, ctx, member: discord.Member, *, reason="No reason provided"):

        if not await self.check_target(ctx, member):
            return

        await member.timeout(
            None,
            reason=f"{ctx.author}: {reason}"
        )

        case = await self.create_case(ctx, member, "UNTIMEOUT", reason)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "TIMEOUT REMOVED",
                f"**Member:** {member.mention}\n"
                f"**Reason:** {reason}\n"
                f"**Case ID:** `#{case}`"
            )
        )

    # ========================================================
    # WARN
    # ========================================================

    @commands.hybrid_command(
        name="warn",
        description="Issue a warning to a member."
    )
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def warn(self, ctx, member: discord.Member, *, reason):

        if not await self.check_target(ctx, member):
            return

        case = await self.create_case(ctx, member, "WARN", reason)

        await self.notify_member(member, "WARNED", reason)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "MEMBER WARNED",
                f"**Member:** {member.mention}\n"
                f"**Moderator:** {ctx.author.mention}\n"
                f"**Reason:** {reason}\n"
                f"**Case ID:** `#{case}`"
            )
        )

    # ========================================================
    # WARNINGS
    # ========================================================

    @commands.hybrid_command(
        name="warnings",
        description="View a member's warning history."
    )
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def warnings(self, ctx, member: discord.Member):

        async with aiosqlite.connect(DB_PATH) as db:

            async with db.execute("""
                SELECT case_id, moderator_id, reason, created_at
                FROM moderation_cases
                WHERE guild_id = ? AND user_id = ?
                AND action = 'WARN' AND active = 1
                ORDER BY case_id DESC
            """, (ctx.guild.id, member.id)) as cursor:

                rows = await cursor.fetchall()

        if not rows:

            return await self.respond(
                ctx,
                message=f"✅ {member.mention} has no active warnings.",
                ephemeral=True
            )

        embed = self.make_embed(
            f"WARNINGS | {member}",
            f"Active warnings: **{len(rows)}**"
        )

        for case_id, moderator_id, reason, created_at in rows[:15]:

            embed.add_field(
                name=f"Case #{case_id}",
                value=f"**Reason:** {reason}\n"
                      f"**Moderator:** <@{moderator_id}>\n"
                      f"**Date:** {created_at}",
                inline=False
            )

        await self.respond(ctx, embed=embed, ephemeral=True)

    # ========================================================
    # UNWARN
    # ========================================================

    @commands.hybrid_command(
        name="unwarn",
        description="Remove a warning using its case ID."
    )
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def unwarn(self, ctx, case_id: int):

        async with aiosqlite.connect(DB_PATH) as db:

            cursor = await db.execute("""
                UPDATE moderation_cases
                SET active = 0
                WHERE case_id = ?
                AND guild_id = ?
                AND action = 'WARN'
                AND active = 1
            """, (case_id, ctx.guild.id))

            await db.commit()

        if cursor.rowcount == 0:

            return await self.respond(
                ctx,
                message="❌ Active warning case not found.",
                ephemeral=True
            )

        await self.respond(
            ctx,
            embed=self.make_embed(
                "WARNING REMOVED",
                f"Warning case `#{case_id}` was removed by {ctx.author.mention}."
            )
        )

    # ========================================================
    # CLEAR WARNINGS
    # ========================================================

    @commands.hybrid_command(
        name="clearwarnings",
        description="Clear all active warnings for a member."
    )
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def clearwarnings(self, ctx, member: discord.Member):

        if not await self.check_target(ctx, member):
            return

        async with aiosqlite.connect(DB_PATH) as db:

            cursor = await db.execute("""
                UPDATE moderation_cases
                SET active = 0
                WHERE guild_id = ?
                AND user_id = ?
                AND action = 'WARN'
                AND active = 1
            """, (ctx.guild.id, member.id))

            await db.commit()

        await self.respond(
            ctx,
            embed=self.make_embed(
                "WARNINGS CLEARED",
                f"**Member:** {member.mention}\n"
                f"**Removed:** {cursor.rowcount} active warnings\n"
                f"**Moderator:** {ctx.author.mention}"
            )
        )

    # ========================================================
    # PURGE
    # ========================================================

    @commands.hybrid_command(
        name="purge",
        description="Delete messages from this channel."
    )
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def purge(self, ctx, amount: commands.Range[int, 1, 100]):

        if ctx.interaction:
            await ctx.defer(ephemeral=True)

        deleted = await ctx.channel.purge(limit=amount)

        await self.respond(
            ctx,
            embed=self.make_embed(
                "MESSAGES PURGED",
                f"**Deleted:** {len(deleted)} messages\n"
                f"**Moderator:** {ctx.author.mention}"
            ),
            ephemeral=True
        )

    # ========================================================
    # LOCK CHANNEL
    # ========================================================

    @commands.hybrid_command(
        name="lock",
        description="Lock the current channel."
    )
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def lock(self, ctx):

        overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
        overwrite.send_messages = False

        await ctx.channel.set_permissions(
            ctx.guild.default_role,
            overwrite=overwrite,
            reason=f"Locked by {ctx.author}"
        )

        await self.respond(
            ctx,
            embed=self.make_embed(
                "CHANNEL LOCKED",
                f"🔒 {ctx.channel.mention} has been locked by {ctx.author.mention}."
            )
        )

    # ========================================================
    # UNLOCK CHANNEL
    # ========================================================

    @commands.hybrid_command(
        name="unlock",
        description="Unlock the current channel."
    )
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def unlock(self, ctx):

        overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
        overwrite.send_messages = None

        await ctx.channel.set_permissions(
            ctx.guild.default_role,
            overwrite=overwrite,
            reason=f"Unlocked by {ctx.author}"
        )

        await self.respond(
            ctx,
            embed=self.make_embed(
                "CHANNEL UNLOCKED",
                f"🔓 {ctx.channel.mention} has been unlocked by {ctx.author.mention}."
            )
        )

    # ========================================================
    # SLOWMODE
    # ========================================================

    @commands.hybrid_command(
        name="slowmode",
        description="Set channel slowmode."
    )
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def slowmode(
        self,
        ctx,
        seconds: commands.Range[int, 0, 21600]
    ):

        await ctx.channel.edit(
            slowmode_delay=seconds,
            reason=f"Slowmode changed by {ctx.author}"
        )

        await self.respond(
            ctx,
            embed=self.make_embed(
                "SLOWMODE UPDATED",
                f"**Channel:** {ctx.channel.mention}\n"
                f"**Delay:** {seconds} seconds"
            )
        )

    # ========================================================
    # MOD HISTORY
    # ========================================================

    @commands.hybrid_command(
        name="modhistory",
        description="View a member's moderation history."
    )
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def modhistory(self, ctx, member: discord.Member):

        async with aiosqlite.connect(DB_PATH) as db:

            async with db.execute("""
                SELECT case_id, action, moderator_id, reason, created_at, active
                FROM moderation_cases
                WHERE guild_id = ? AND user_id = ?
                ORDER BY case_id DESC
                LIMIT 15
            """, (ctx.guild.id, member.id)) as cursor:

                rows = await cursor.fetchall()

        if not rows:

            return await self.respond(
                ctx,
                message="No moderation history found.",
                ephemeral=True
            )

        embed = self.make_embed(
            f"MODERATION HISTORY | {member}",
            f"Showing latest {len(rows)} cases."
        )

        for case_id, action, moderator, reason, created_at, active in rows:

            embed.add_field(
                name=f"Case #{case_id} • {action}",
                value=f"**Reason:** {reason}\n"
                      f"**Moderator:** <@{moderator}>\n"
                      f"**Date:** {created_at}\n"
                      f"**Status:** {'Active' if active else 'Inactive'}",
                inline=False
            )

        await self.respond(ctx, embed=embed, ephemeral=True)


# ============================================================
# EXTENSION SETUP
# ============================================================

async def setup(bot):

    cog = Moderation(bot)

    await cog.initialize()
    await bot.add_cog(cog)

    logger.info("Chess King Moderation loaded successfully.")
