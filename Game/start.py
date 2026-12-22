
import re
import os
import uuid
import sqlite3
import random
from datetime import datetime, timezone, timedelta

import discord
from discord.ext import commands


# ============================================================
# CHESS KING CONFIGURATION
# ============================================================

DB_PATH = os.getenv(
    "CHESS_DB_PATH",
    os.getenv("BOT_DB_PATH", "bot_data.sqlite3")
)

PURPLE = 0x392052
GOLD = 0xD4AF37
RED = 0xD9534F
GREEN = 0x35B56A

CHALLENGE_TIMEOUT = 120
MAX_TIME = 86400


# ============================================================
# DATABASE
# ============================================================

def db_connect():
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    return db


def initialize_database():

    with db_connect() as db:

        db.execute("""
            CREATE TABLE IF NOT EXISTS chess_challenges (
                challenge_id TEXT PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                challenger_id INTEGER NOT NULL,
                opponent_id INTEGER NOT NULL,
                time_seconds INTEGER,
                status TEXT DEFAULT 'pending',
                message_id INTEGER,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS chess_games (
                game_id TEXT PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                white_id INTEGER NOT NULL,
                black_id INTEGER NOT NULL,
                time_seconds INTEGER,
                white_remaining REAL,
                black_remaining REAL,
                fen TEXT NOT NULL,
                status TEXT DEFAULT 'active',
                current_turn INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS chess_challenge_players
            ON chess_challenges(status, challenger_id, opponent_id)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS chess_game_players
            ON chess_games(status, white_id, black_id)
        """)

        db.commit()


# ============================================================
# TIME PARSER
# ============================================================

def parse_time(value):

    if not value or value.lower() in ("unlimited", "none", "off"):
        return None

    match = re.fullmatch(
        r"(\d+)\s*(sec|secs|s|second|seconds|min|mins|m|minute|minutes|h|hr|hour|hours)",
        value.lower().strip()
    )

    if not match:
        raise ValueError(
            "Invalid time. Examples: 50sec, 5min, 1hour, unlimited."
        )

    amount = int(match.group(1))
    unit = match.group(2)

    if amount <= 0:
        raise ValueError("Time must be greater than zero.")

    if unit in ("sec", "secs", "s", "second", "seconds"):
        seconds = amount

    elif unit in ("min", "mins", "m", "minute", "minutes"):
        seconds = amount * 60

    else:
        seconds = amount * 3600

    if seconds > MAX_TIME:
        raise ValueError("Maximum game time is 24 hours.")

    return seconds


def format_time(seconds):

    if seconds is None:
        return "Unlimited"

    if seconds < 60:
        return f"{seconds} seconds"

    if seconds % 3600 == 0:
        return f"{seconds // 3600} hours"

    if seconds % 60 == 0:
        return f"{seconds // 60} minutes"

    return f"{seconds} seconds"


# ============================================================
# EMBED HELPERS
# ============================================================

def make_embed(title, description, color=PURPLE):

    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc)
    )

    embed.set_footer(
        text="Chess King • Multiplayer Chess"
    )

    return embed


# ============================================================
# CHALLENGE VIEW
# ============================================================

class ChallengeView(discord.ui.View):

    def __init__(self, cog, challenge_id, challenger_id, opponent_id):

        super().__init__(timeout=CHALLENGE_TIMEOUT)

        self.cog = cog
        self.challenge_id = challenge_id
        self.challenger_id = challenger_id
        self.opponent_id = opponent_id

    async def interaction_check(self, interaction):

        if interaction.user.id != self.opponent_id:

            await interaction.response.send_message(
                "This challenge is not addressed to you.",
                ephemeral=True
            )

            return False

        return True

    @discord.ui.button(
        label="Accept",
        emoji="✅",
        style=discord.ButtonStyle.success,
        custom_id="chess:accept"
    )
    async def accept(self, interaction, button):

        await interaction.response.defer()

        result = await self.cog.accept_challenge(
            self.challenge_id,
            interaction.user.id
        )

        if result is None:

            await interaction.followup.send(
                "This challenge has expired or was already answered.",
                ephemeral=True
            )

            return

        await self.cog.start_game_from_challenge(
            interaction,
            result
        )

        self.stop()

    @discord.ui.button(
        label="Decline",
        emoji="✖️",
        style=discord.ButtonStyle.danger,
        custom_id="chess:decline"
    )
    async def decline(self, interaction, button):

        await interaction.response.defer()

        result = await self.cog.decline_challenge(
            self.challenge_id,
            interaction.user.id
        )

        if not result:

            await interaction.followup.send(
                "This challenge has already expired or been answered.",
                ephemeral=True
            )

            return

        embed = make_embed(
            "♟ Challenge Declined",
            f"{interaction.user.mention} declined the chess challenge.",
            RED
        )

        await interaction.message.edit(
            embed=embed,
            view=None
        )

        await interaction.followup.send(
            "You declined the challenge.",
            ephemeral=True
        )

        challenger = self.cog.bot.get_user(self.challenger_id)

        if challenger:

            try:
                await challenger.send(
                    f"Your Chess King challenge to {interaction.user} was declined."
                )
            except discord.HTTPException:
                pass

        self.stop()

    async def on_timeout(self):

        self.cog.expire_challenge(self.challenge_id)

        if hasattr(self, "message") and self.message:

            try:

                embed = make_embed(
                    "⌛ Challenge Expired",
                    "This chess challenge was not accepted in time.",
                    RED
                )

                await self.message.edit(
                    embed=embed,
                    view=None
                )

            except discord.HTTPException:
                pass


# ============================================================
# START MENU
# ============================================================

class StartMenu(discord.ui.View):

    def __init__(self, cog, owner_id):

        super().__init__(timeout=180)

        self.cog = cog
        self.owner_id = owner_id

    async def interaction_check(self, interaction):

        if interaction.user.id != self.owner_id:

            await interaction.response.send_message(
                "This is not your game menu.",
                ephemeral=True
            )

            return False

        return True

    @discord.ui.button(
        label="Play with Bot",
        emoji="🤖",
        style=discord.ButtonStyle.primary
    )
    async def bot_game(self, interaction, button):

        await interaction.response.send_message(
            "Chess King AI matches will be connected to the chess engine module. "
            "This option is reserved for bot gameplay.",
            ephemeral=True
        )

    @discord.ui.button(
        label="Play with Friend",
        emoji="👥",
        style=discord.ButtonStyle.success
    )
    async def friend_game(self, interaction, button):

        await interaction.response.send_message(
            "Mention the player you want to challenge in this channel.\n\n"
            "Example: `@Player`\n"
            "You have 60 seconds.",
            ephemeral=True
        )

        def check(message):

            return (
                message.author.id == self.owner_id
                and message.channel.id == interaction.channel_id
                and len(message.mentions) == 1
            )

        try:

            message = await self.cog.bot.wait_for(
                "message",
                check=check,
                timeout=60
            )

            opponent = message.mentions[0]

            await self.cog.create_challenge(
                interaction.channel,
                interaction.user,
                opponent,
                None
            )

            try:
                await message.delete()
            except discord.HTTPException:
                pass

        except TimeoutError:

            await interaction.followup.send(
                "Challenge selection timed out. Use `ck start` again.",
                ephemeral=True
            )


# ============================================================
# CHESS START COG
# ============================================================

class ChessStart(commands.Cog):

    def __init__(self, bot):

        self.bot = bot
        initialize_database()

    async def cog_load(self):

        # Restore pending challenge buttons after bot restart.
        with db_connect() as db:

            rows = db.execute("""
                SELECT challenge_id, challenger_id, opponent_id
                FROM chess_challenges
                WHERE status = 'pending'
                  AND expires_at > ?
            """, (
                datetime.now(timezone.utc).isoformat(),
            )).fetchall()

        for row in rows:

            self.bot.add_view(
                ChallengeView(
                    self,
                    row["challenge_id"],
                    row["challenger_id"],
                    row["opponent_id"]
                )
            )

    # --------------------------------------------------------
    # MENU COMMAND
    # --------------------------------------------------------

    @commands.hybrid_command(
        name="start",
        description="Open the Chess King game menu."
    )
    async def start(self, ctx, *, options: str = ""):

        if not ctx.guild:

            return await ctx.send(
                "Chess King games must be started in a server."
            )

        opponent = None
        time_seconds = None

        # Direct challenge syntax:
        # ck start @player
        # ck start t 50sec @player

        tokens = options.split()

        if tokens:

            try:

                if tokens[0].lower() == "t":

                    if len(tokens) < 3:
                        raise ValueError(
                            "Usage: `ck start t 50sec @player`"
                        )

                    time_seconds = parse_time(tokens[1])

                    mention = tokens[2]

                else:

                    mention = tokens[0]

                match = re.fullmatch(r"<@!?(\d+)>", mention)

                if not match:

                    raise ValueError(
                        "Please mention a valid Discord player."
                    )

                opponent = ctx.guild.get_member(
                    int(match.group(1))
                )

                if opponent is None:

                    raise ValueError(
                        "That player is not in this server."
                    )

            except ValueError as error:

                return await ctx.send(str(error))

            return await self.create_challenge(
                ctx.channel,
                ctx.author,
                opponent,
                time_seconds
            )

        embed = make_embed(
            "♟ CHESS KING",
            (
                "Welcome to Chess King!\n\n"
                "**Choose how you want to play.**\n\n"
                "🤖 **Play with Bot**\n"
                "Challenge the Chess King AI.\n\n"
                "👥 **Play with Friend**\n"
                "Challenge another player to a 1v1 chess match.\n\n"
                "⏱ Time control is optional."
            )
        )

        embed.set_thumbnail(url=ctx.author.display_avatar.url)

        await ctx.send(
            embed=embed,
            view=StartMenu(self, ctx.author.id)
        )

    # --------------------------------------------------------
    # CREATE CHALLENGE
    # --------------------------------------------------------

    async def create_challenge(
        self,
        channel,
        challenger,
        opponent,
        time_seconds=None
    ):

        if opponent.bot or opponent.id == challenger.id:

            return await channel.send(
                "You must challenge another human player."
            )

        if opponent.guild_permissions.administrator and False:
            pass

        now = datetime.now(timezone.utc)
        challenge_id = uuid.uuid4().hex[:10].upper()

        with db_connect() as db:

            db.execute("BEGIN IMMEDIATE")

            # Check whether either player has an active game.
            active = db.execute("""
                SELECT game_id
                FROM chess_games
                WHERE status = 'active'
                AND guild_id = ?
                AND (
                    white_id IN (?, ?)
                    OR black_id IN (?, ?)
                )
                LIMIT 1
            """, (
                channel.guild.id,
                challenger.id,
                opponent.id,
                challenger.id,
                opponent.id
            )).fetchone()

            if active:

                db.rollback()

                return await channel.send(
                    "One of these players already has an active chess game."
                )

            pending = db.execute("""
                SELECT challenge_id
                FROM chess_challenges
                WHERE status = 'pending'
                AND (
                    challenger_id IN (?, ?)
                    OR opponent_id IN (?, ?)
                )
                LIMIT 1
            """, (
                challenger.id,
                opponent.id,
                challenger.id,
                opponent.id
            )).fetchone()

            if pending:

                db.rollback()

                return await channel.send(
                    "One of these players already has a pending challenge."
                )

            db.execute("""
                INSERT INTO chess_challenges (
                    challenge_id,
                    guild_id,
                    channel_id,
                    challenger_id,
                    opponent_id,
                    time_seconds,
                    status,
                    created_at,
                    expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """, (
                challenge_id,
                channel.guild.id,
                channel.id,
                challenger.id,
                opponent.id,
                time_seconds,
                now.isoformat(),
                (now + timedelta(seconds=CHALLENGE_TIMEOUT)).isoformat()
            ))

            db.commit()

        embed = make_embed(
            "♟ CHESS KING | NEW CHALLENGE",
            (
                f"{challenger.mention} has challenged you to a chess match!\n\n"
                f"**Opponent:** {opponent.mention}\n"
                f"**Game mode:** 1v1\n"
                f"**Time control:** {format_time(time_seconds)}\n\n"
                "Accept the challenge to begin your match."
            )
        )

        embed.set_thumbnail(url=challenger.display_avatar.url)

        embed.add_field(
            name="⌛ Expires",
            value="120 seconds",
            inline=True
        )

        view = ChallengeView(
            self,
            challenge_id,
            challenger.id,
            opponent.id
        )

        message = await channel.send(
            content=opponent.mention,
            embed=embed,
            view=view,
            allowed_mentions=discord.AllowedMentions(
                users=True,
                roles=False,
                everyone=False
            )
        )

        view.message = message

        with db_connect() as db:

            db.execute("""
                UPDATE chess_challenges
                SET message_id = ?
                WHERE challenge_id = ?
            """, (message.id, challenge_id))

            db.commit()

        return message

    # --------------------------------------------------------
    # ACCEPT CHALLENGE
    # --------------------------------------------------------

    async def accept_challenge(self, challenge_id, user_id):

        with db_connect() as db:

            db.execute("BEGIN IMMEDIATE")

            row = db.execute("""
                SELECT *
                FROM chess_challenges
                WHERE challenge_id = ?
                AND status = 'pending'
                AND opponent_id = ?
            """, (
                challenge_id,
                user_id
            )).fetchone()

            if not row:

                db.rollback()
                return None

            if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):

                db.execute("""
                    UPDATE chess_challenges
                    SET status = 'expired'
                    WHERE challenge_id = ?
                """, (challenge_id,))

                db.commit()
                return None

            players = db.execute("""
                SELECT game_id
                FROM chess_games
                WHERE status = 'active'
                AND guild_id = ?
                AND (
                    white_id IN (?, ?)
                    OR black_id IN (?, ?)
                )
            """, (
                row["guild_id"],
                row["challenger_id"],
                row["opponent_id"],
                row["challenger_id"],
                row["opponent_id"]
            )).fetchone()

            if players:

                db.rollback()
                return None

            db.execute("""
                UPDATE chess_challenges
                SET status = 'accepted'
                WHERE challenge_id = ?
            """, (challenge_id,))

            db.commit()

            return dict(row)

    # --------------------------------------------------------
    # DECLINE CHALLENGE
    # --------------------------------------------------------

    async def decline_challenge(self, challenge_id, user_id):

        with db_connect() as db:

            cursor = db.execute("""
                UPDATE chess_challenges
                SET status = 'declined'
                WHERE challenge_id = ?
                AND opponent_id = ?
                AND status = 'pending'
            """, (
                challenge_id,
                user_id
            ))

            db.commit()

            return cursor.rowcount == 1

    # --------------------------------------------------------
    # EXPIRE CHALLENGE
    # --------------------------------------------------------

    def expire_challenge(self, challenge_id):

        with db_connect() as db:

            db.execute("""
                UPDATE chess_challenges
                SET status = 'expired'
                WHERE challenge_id = ?
                AND status = 'pending'
            """, (challenge_id,))

            db.commit()

    # --------------------------------------------------------
    # CREATE GAME AFTER ACCEPTANCE
    # --------------------------------------------------------

    async def start_game_from_challenge(self, interaction, challenge):

        white_id, black_id = random.sample(
            [
                challenge["challenger_id"],
                challenge["opponent_id"]
            ],
            2
        )

        game_id = uuid.uuid4().hex[:8].upper()

        # Standard initial chess position.
        initial_fen = (
            "rnbqkbnr/pppppppp/8/8/8/8/"
            "PPPPPPPP/RNBQKBNR w KQkq - 0 1"
        )

        now = datetime.now(timezone.utc).isoformat()

        with db_connect() as db:

            db.execute("""
                INSERT INTO chess_games (
                    game_id,
                    guild_id,
                    channel_id,
                    white_id,
                    black_id,
                    time_seconds,
                    white_remaining,
                    black_remaining,
                    fen,
                    status,
                    current_turn,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """, (
                game_id,
                challenge["guild_id"],
                challenge["channel_id"],
                white_id,
                black_id,
                challenge["time_seconds"],
                challenge["time_seconds"],
                challenge["time_seconds"],
                initial_fen,
                white_id,
                now
            ))

            db.commit()

        guild = self.bot.get_guild(challenge["guild_id"])

        white = guild.get_member(white_id) if guild else None
        black = guild.get_member(black_id) if guild else None

        embed = make_embed(
            "♟ CHESS KING | GAME STARTED",
            (
                "Your challenge has been accepted!\n\n"
                f"**Game ID:** `{game_id}`\n\n"
                f"♔ **White:** <@{white_id}>\n"
                f"♚ **Black:** <@{black_id}>\n\n"
                f"⏱ **Time control:** "
                f"{format_time(challenge['time_seconds'])}\n\n"
                f"**First move:** <@{white_id}>\n\n"
                "The match is now active. Chess moves and the "
                "interactive board will be connected through the "
                "next game modules."
            ),
            GREEN
        )

        await interaction.message.edit(
            embed=embed,
            view=None
        )

        channel = self.bot.get_channel(challenge["channel_id"])

        if channel:

            await channel.send(
                f"♟ {white.mention if white else f'<@{white_id}>'} "
                f"vs {black.mention if black else f'<@{black_id}>'} — "
                f"Game `{game_id}` has started!"
            )


# ============================================================
# EXTENSION SETUP
# ============================================================

async def setup(bot):

    await bot.add_cog(ChessStart(bot))

