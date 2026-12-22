import os
import asyncio
import logging
import discord
import aiosqlite

from discord.ext import commands
from database.db import initialize_database, DB_PATH


# ============================================================
# CHESS KING | CONFIGURATION
# ============================================================

TOKEN = os.getenv("DISCORD_TOKEN")
DEFAULT_PREFIX = "ck"
COMMANDS_FOLDER = "Commands"


# ============================================================
# CHESS KING | LOGGING
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)

logger = logging.getLogger("Chess King")


# ============================================================
# CHESS KING | INTENTS
# ============================================================

intents = discord.Intents.default()

intents.guilds = True
intents.members = True
intents.messages = True
intents.message_content = True
intents.moderation = True


# ============================================================
# CHESS KING | PREFIX SYSTEM
# ============================================================

async def get_prefix(bot, message):

    if message.guild is None:
        return commands.when_mentioned_or(
            DEFAULT_PREFIX,
            DEFAULT_PREFIX.upper()
        )(bot, message)

    try:

        async with aiosqlite.connect(DB_PATH) as db:

            async with db.execute(
                """
                SELECT prefix
                FROM guild_settings
                WHERE guild_id = ?
                """,
                (message.guild.id,)
            ) as cursor:

                result = await cursor.fetchone()

        prefix = result[0] if result and result[0] else DEFAULT_PREFIX

        return commands.when_mentioned_or(
            prefix,
            prefix.upper()
        )(bot, message)

    except Exception:

        logger.exception("Prefix database error.")

        return commands.when_mentioned_or(
            DEFAULT_PREFIX,
            DEFAULT_PREFIX.upper()
        )(bot, message)


# ============================================================
# CHESS KING | BOT CLASS
# ============================================================

class ChessKingBot(commands.Bot):

    def __init__(self):

        super().__init__(
            command_prefix=get_prefix,
            intents=intents,
            case_insensitive=True,
            help_command=None
        )

    async def setup_hook(self):

        # DATABASE INITIALIZATION
        try:

            await initialize_database()

            logger.info("Database initialized successfully.")

        except Exception:

            logger.exception("Database initialization failed.")
            raise

        # COMMANDS DIRECTORY
        os.makedirs(COMMANDS_FOLDER, exist_ok=True)

        # AUTOMATIC COMMAND LOADING
        for filename in sorted(os.listdir(COMMANDS_FOLDER)):

            if not filename.endswith(".py"):
                continue

            if filename.startswith("_"):
                continue

            extension = f"{COMMANDS_FOLDER}.{filename[:-3]}"

            try:

                await self.load_extension(extension)

                logger.info("Loaded extension: %s", extension)

            except Exception:

                logger.exception(
                    "Failed to load extension: %s",
                    extension
                )

        # GLOBAL SLASH COMMAND SYNC
        try:

            synced = await self.tree.sync()

            logger.info(
                "Successfully synced %s slash commands.",
                len(synced)
            )

        except Exception:

            logger.exception("Slash command synchronization failed.")


# ============================================================
# CHESS KING | CREATE BOT
# ============================================================

bot = ChessKingBot()


# ============================================================
# CHESS KING | READY EVENT
# ============================================================

@bot.event
async def on_ready():

    logger.info("========================================")
    logger.info("CHESS KING IS ONLINE")
    logger.info("Bot Name: %s", bot.user)
    logger.info("Bot ID: %s", bot.user.id)
    logger.info("Connected Servers: %s", len(bot.guilds))
    logger.info("Default Prefix: %s", DEFAULT_PREFIX)
    logger.info("========================================")


# ============================================================
# CHESS KING | PREFIX COMMAND ERRORS
# ============================================================

@bot.event
async def on_command_error(ctx, error):

    if isinstance(error, commands.CommandNotFound):
        return

    if isinstance(error, commands.MissingPermissions):

        await ctx.send(
            "You don't have permission to use this command."
        )
        return

    if isinstance(error, commands.BotMissingPermissions):

        await ctx.send(
            "Chess King is missing the required permissions."
        )
        return

    if isinstance(error, commands.MissingRequiredArgument):

        await ctx.send(
            "You're missing a required command argument."
        )
        return

    logger.error(
        "Command error: %s",
        error,
        exc_info=(type(error), error, error.__traceback__)
    )


# ============================================================
# CHESS KING | GLOBAL ERROR HANDLER
# ============================================================

@bot.event
async def on_error(event, *args, **kwargs):

    logger.exception(
        "Unexpected error in event: %s",
        event
    )


# ============================================================
# CHESS KING | START BOT
# ============================================================

async def main():

    if not TOKEN:

        raise RuntimeError(
            "DISCORD_TOKEN is missing from Render environment variables!"
        )

    logger.info("Starting Chess King...")

    async with bot:

        await bot.start(TOKEN)


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":

    asyncio.run(main())
