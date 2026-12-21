import os
import logging
import discord
import aiosqlite

from discord.ext import commands
from database.db import initialize_database, DB_PATH


# ============================================================
# CHESS KING CONFIGURATION
# ============================================================

TOKEN = os.getenv("DISCORD_TOKEN")
DEFAULT_PREFIX = "ck"
bot = commands.Bot(
    command_prefix=commands.when_mentioned_or("ck ", "CK "),
    intents=intents,
    case_insensitive=True,
    
)
COMMANDS_FOLDER = "Commands"

# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)

logger = logging.getLogger("Chess King")


# ============================================================
# DATABASE PREFIX SYSTEM
# ============================================================

async def get_prefix(bot, message):

    if message.guild is None:
        return DEFAULT_PREFIX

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

        return result[0] if result else DEFAULT_PREFIX

    except Exception:
        logger.exception("Failed to retrieve server prefix.")
        return DEFAULT_PREFIX


# ============================================================
# CHESS KING BOT CLASS
# ============================================================

class ChessKingBot(commands.Bot):

    def __init__(self):

        intents = discord.Intents.default()

        intents.guilds = True
        intents.members = True
        intents.messages = True
        intents.message_content = True
        intents.moderation = True

        super().__init__(
            command_prefix=get_prefix,
            intents=intents,
            help_command=None
        )

    async def setup_hook(self):

        # Initialize SQLite database
        await initialize_database()

        logger.info("Chess King database initialized.")

        # Load command extensions
        if not os.path.isdir(COMMANDS_FOLDER):
            os.makedirs(COMMANDS_FOLDER, exist_ok=True)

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
                logger.exception("Failed to load extension: %s", extension)

        # Sync global slash commands
        try:
            synced = await self.tree.sync()
            logger.info("Synced %s global slash commands.", len(synced))

        except Exception:
            logger.exception("Slash command synchronization failed.")


# ============================================================
# CREATE BOT
# ============================================================

bot = ChessKingBot()


# ============================================================
# EVENTS
# ============================================================

@bot.event
async def on_ready():

    logger.info("====================================")
    logger.info("CHESS KING IS ONLINE")
    logger.info("Bot Name: %s", bot.user)
    logger.info("Bot ID: %s", bot.user.id)
    logger.info("Servers: %s", len(bot.guilds))
    logger.info("====================================")


@bot.event
async def on_command_error(ctx, error):

    if isinstance(error, commands.CommandNotFound):
        return

    if isinstance(error, commands.MissingPermissions):
        await ctx.send("You don't have permission to use this command.")
        return

    if isinstance(error, commands.BotMissingPermissions):
        await ctx.send("Chess King is missing the required permissions.")
        return

    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("You're missing a required command argument.")
        return

    logger.error(
        "Command error: %s",
        error,
        exc_info=(type(error), error, error.__traceback__)
    )


# ============================================================
# GLOBAL ERROR HANDLER
# ============================================================

@bot.event
async def on_error(event, *args, **kwargs):

    logger.exception("Unexpected error in event: %s", event)


# ============================================================
# START CHESS KING
# ============================================================

async def main():

    if not TOKEN:
        raise RuntimeError(
            "DISCORD_TOKEN is missing from Render environment variables!"
        )

    async with bot:
        await bot.start(TOKEN)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
