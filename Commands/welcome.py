import os
import logging
import discord
import aiosqlite
WELCOME_BANNER_URL = os.getenv("https://cdn.discordapp.com/attachments/1581587152985395292/1584530565913255966/1797851590478.jpg?ex=6b2a5c96&is=6b290b16&hm=95112139cb4f3aa4b62a560a32031867e85c6daf2a22155aa82f6011a76ee9b7&")
GOODBYE_BANNER_URL = os.getenv("https://cdn.discordapp.com/attachments/1581587152985395292/1584530637057036288/1797851593046.jpg?ex=6b2a5ca7&is=6b290b27&hm=89852926629f1126fe4604f0b4aa38b583f9aff5a9afaf4198adbe632ec52fc1&")
from discord.ext import commands
from discord import app_commands

# =====================================================
# CHESS KING - WELCOME & GOODBYE SYSTEM
# =====================================================

DB_PATH = os.getenv("WELCOME_DB_PATH", "data/welcome.db")

RED = 0xB5122A
BLACK = 0x0B0B0F

WELCOME_BANNER_URL = "PASTE_WELCOME_BANNER_URL_HERE"
GOODBYE_BANNER_URL = "PASTE_GOODBYE_BANNER_URL_HERE"

logger = logging.getLogger("Chess King.Welcome")


class WelcomeSystem(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self.invite_cache = {}

    # =================================================
    # DATABASE
    # =================================================

    async def initialize_database(self):
        os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                CREATE TABLE IF NOT EXISTS welcome_settings (
                    guild_id INTEGER PRIMARY KEY,
                    welcome_channel INTEGER,
                    goodbye_channel INTEGER
                )
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS invite_counts (
                    guild_id INTEGER,
                    user_id INTEGER,
                    total_invites INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                )
            """)

            await db.commit()

    async def get_settings(self, guild_id):

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("""
                SELECT welcome_channel, goodbye_channel
                FROM welcome_settings
                WHERE guild_id = ?
            """, (guild_id,)) as cursor:

                return await cursor.fetchone()

    async def get_invites(self, guild_id, user_id):

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("""
                SELECT total_invites
                FROM invite_counts
                WHERE guild_id = ? AND user_id = ?
            """, (guild_id, user_id)) as cursor:

                result = await cursor.fetchone()

        return result[0] if result else 0

    async def add_invite(self, guild_id, user_id):

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                INSERT INTO invite_counts
                (guild_id, user_id, total_invites)
                VALUES (?, ?, 1)

                ON CONFLICT(guild_id, user_id)
                DO UPDATE SET
                total_invites = total_invites + 1
            """, (guild_id, user_id))

            await db.commit()

    # =================================================
    # INVITE TRACKING
    # =================================================

    async def refresh_invites(self, guild):

        try:
            invites = await guild.invites()

            self.invite_cache[guild.id] = {
                invite.code: invite.uses or 0
                for invite in invites
            }

        except discord.Forbidden:
            logger.warning(
                f"Cannot access invites in {guild.name}"
            )

        except discord.HTTPException:
            logger.exception("Invite refresh failed.")

    @commands.Cog.listener()
    async def on_ready(self):

        await self.initialize_database()

        for guild in self.bot.guilds:
            await self.refresh_invites(guild)

        logger.info("Chess King Welcome System loaded.")

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        await self.refresh_invites(guild)

    @commands.Cog.listener()
    async def on_invite_create(self, invite):
        await self.refresh_invites(invite.guild)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite):
        await self.refresh_invites(invite.guild)

    async def find_inviter(self, guild):

        old_invites = self.invite_cache.get(guild.id, {})

        try:
            new_invites = await guild.invites()

            increased = [
                invite for invite in new_invites
                if (invite.uses or 0) > old_invites.get(
                    invite.code, 0
                )
            ]

            inviter = None

            # Only count when one invite clearly increased.
            if len(increased) == 1:
                inviter = increased[0].inviter

            self.invite_cache[guild.id] = {
                invite.code: invite.uses or 0
                for invite in new_invites
            }

            return inviter

        except discord.Forbidden:
            logger.warning("Missing Manage Server permission.")
            return None

        except discord.HTTPException:
            logger.exception("Could not identify inviter.")
            return None

    # =================================================
    # MEMBER JOIN
    # =================================================

    @commands.Cog.listener()
    async def on_member_join(self, member):

        guild = member.guild

        settings = await self.get_settings(guild.id)

        if not settings or not settings[0]:
            return

        channel = guild.get_channel(settings[0])

        if not channel:
            return

        inviter = await self.find_inviter(guild)

        invite_count = 0

        if inviter:
            await self.add_invite(guild.id, inviter.id)

            invite_count = await self.get_invites(
                guild.id, inviter.id
            )

        inviter_text = (
            inviter.mention if inviter else "Unknown"
        )

        # WELCOME EMBED

        embed = discord.Embed(
            title="♛ A NEW MEMBER HAS ARRIVED",
            description=(
                f"Welcome to **{guild.name}**, {member.mention}!\n\n"
                "We're glad to have you here. Your journey "
                "with Chess King starts now.\n\n"
                "Make yourself at home and enjoy your stay!"
            ),
            color=RED
        )

        embed.set_thumbnail(
            url=member.display_avatar.url
        )

        embed.add_field(
            name="♟ Member",
            value=member.mention,
            inline=True
        )

        embed.add_field(
            name="♛ Server Members",
            value=f"`{guild.member_count:,}`",
            inline=True
        )

        embed.add_field(
            name="✦ Invited By",
            value=inviter_text,
            inline=True
        )

        embed.add_field(
            name="♜ Inviter's Total Invites",
            value=f"`{invite_count}`",
            inline=True
        )

        embed.add_field(
            name="✧ Account Created",
            value=discord.utils.format_dt(
                member.created_at,
                style="R"
            ),
            inline=True
        )

        embed.set_footer(
            text="Chess King • Welcome to the Kingdom"
        )

        if WELCOME_BANNER_URL.startswith("https://"):
            embed.set_image(url=WELCOME_BANNER_URL)

        await channel.send(
            content=f"Welcome {member.mention}!",
            embed=embed
        )

    # =================================================
    # MEMBER LEAVE
    # =================================================

    @commands.Cog.listener()
    async def on_member_remove(self, member):

        settings = await self.get_settings(member.guild.id)

        if not settings or not settings[1]:
            return

        channel = member.guild.get_channel(settings[1])

        if not channel:
            return

        embed = discord.Embed(
            title="♡ UNTIL WE MEET AGAIN...",
            description=(
                f"{member.mention} has left **{member.guild.name}**.\n\n"
                "Every member makes this server special, "
                "and you'll always be remembered.\n\n"
                "Wherever your journey takes you, "
                "we wish you happiness and success.\n\n"
                "**Our doors are always open.** ✨"
            ),
            color=RED
        )

        embed.set_thumbnail(
            url=member.display_avatar.url
        )

        embed.add_field(
            name="♟ Member",
            value=f"`{member.name}`",
            inline=True
        )

        embed.add_field(
            name="♛ Members Remaining",
            value=f"`{member.guild.member_count:,}`",
            inline=True
        )

        embed.set_footer(
            text="Chess King • Farewell"
        )

        if GOODBYE_BANNER_URL.startswith("https://"):
            embed.set_image(url=GOODBYE_BANNER_URL)

        await channel.send(embed=embed)

    # =================================================
    # SETUP COMMAND
    # =================================================

    @app_commands.command(
        name="welcome_setup",
        description="Configure Chess King welcome and goodbye channels."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def welcome_setup(
        self,
        interaction: discord.Interaction,
        welcome_channel: discord.TextChannel,
        goodbye_channel: discord.TextChannel
    ):

        await self.initialize_database()

        async with aiosqlite.connect(DB_PATH) as db:

            await db.execute("""
                INSERT INTO welcome_settings
                (guild_id, welcome_channel, goodbye_channel)

                VALUES (?, ?, ?)

                ON CONFLICT(guild_id)
                DO UPDATE SET
                welcome_channel = excluded.welcome_channel,
                goodbye_channel = excluded.goodbye_channel
            """, (
                interaction.guild.id,
                welcome_channel.id,
                goodbye_channel.id
            ))

            await db.commit()

        embed = discord.Embed(
            title="♛ CHESS KING CONFIGURED",
            description=(
                "Welcome and Goodbye system activated!\n\n"
                f"**Welcome:** {welcome_channel.mention}\n"
                f"**Goodbye:** {goodbye_channel.mention}\n\n"
                "Your kingdom is ready."
            ),
            color=RED
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )


async def setup(bot):
    cog = WelcomeSystem(bot)
    await cog.initialize_database()
    await bot.add_cog(cog)
