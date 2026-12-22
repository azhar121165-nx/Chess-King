import os
import asyncio
import logging
from pathlib import Path

import discord
import aiosqlite

from discord.ext import commands
from discord import app_commands

from database.db import initialize_database, DB_PATH


# ============================================================
# CHESS KING | CONFIGURATION
# ============================================================

TOKEN = os.getenv("DISCORD_TOKEN")
DEFAULT_PREFIX = "ck"

BASE_DIR = Path(__file__).resolve().parent

EXTENSION_FOLDERS = [
    "Commands",
    "game",
]

DEV_GUILD_ID = os.getenv("DEV_GUILD_ID")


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

    default = commands.when_mentioned_or(
        DEFAULT_PREFIX,
        DEFAULT_PREFIX.upper()
    )(bot, message)

    if message.guild is None:
        return default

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

        prefix = (
            result[0]
            if result and result[0]
            else DEFAULT_PREFIX
        )

        return commands.when_mentioned_or(
            prefix,
            prefix.upper()
        )(bot, message)

    except Exception:
        logger.exception("Prefix database error.")
        return default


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

        self.loaded_extensions = []
        self.failed_extensions = []

    # --------------------------------------------------------
    # LOAD EXTENSIONS
    # --------------------------------------------------------

    async def load_all_extensions(self):

        for folder in EXTENSION_FOLDERS:

            folder_path = BASE_DIR / folder

            if not folder_path.exists():

                logger.warning(
                    "Extension folder does not exist: %s",
                    folder
                )

                continue

            if not folder_path.is_dir():
                continue

            init_file = folder_path / "__init__.py"

            if not init_file.exists():
                init_file.touch()

            files = sorted(folder_path.glob("*.py"))

            for file in files:

                if file.name.startswith("_"):
                    continue

                extension = f"{folder}.{file.stem}"

                try:

                    await self.load_extension(extension)

                    self.loaded_extensions.append(extension)

                    logger.info(
                        "[LOADED] %s",
                        extension
                    )

                except Exception as error:

                    self.failed_extensions.append(extension)

                    logger.exception(
                        "[FAILED] %s: %s",
                        extension,
                        error
                    )

        logger.info("------------------------------------")

        logger.info(
            "Extensions loaded: %s",
            len(self.loaded_extensions)
        )

        logger.info(
            "Extensions failed: %s",
            len(self.failed_extensions)
        )

        logger.info("------------------------------------")

    # --------------------------------------------------------
    # SLASH COMMAND SYNCHRONIZATION
    # --------------------------------------------------------

    async def sync_commands(self):

        try:

            synced = await self.tree.sync()

            logger.info(
                "[SLASH] Global commands synced: %s",
                len(synced)
            )

        except Exception:

            logger.exception(
                "Global slash command synchronization failed."
            )

        # Optional development server synchronization.
        # Set DEV_GUILD_ID in Render for faster testing.

        if DEV_GUILD_ID:

            try:

                guild = discord.Object(
                    id=int(DEV_GUILD_ID)
                )

                self.tree.copy_global_to(guild=guild)

                guild_synced = await self.tree.sync(
                    guild=guild
                )

                logger.info(
                    "[SLASH] Development guild commands synced: %s",
                    len(guild_synced)
                )

            except ValueError:

                logger.error(
                    "DEV_GUILD_ID must contain a valid server ID."
                )

            except Exception:

                logger.exception(
                    "Development guild slash sync failed."
                )

    # --------------------------------------------------------
    # STARTUP
    # --------------------------------------------------------

    async def setup_hook(self):

        logger.info("Initializing Chess King...")

        # DATABASE
        try:

            await initialize_database()

            logger.info(
                "[DATABASE] Initialized successfully."
            )

        except Exception:

            logger.exception(
                "[DATABASE] Initialization failed."
            )

            raise

        # EXTENSIONS
        await self.load_all_extensions()

        # SLASH COMMANDS
        await self.sync_commands()

        logger.info("Chess King startup setup completed.")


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

    logger.info("Bot: %s", bot.user)

    logger.info("Bot ID: %s", bot.user.id)

    logger.info("Servers: %s", len(bot.guilds))

    logger.info("Default Prefix: %s", DEFAULT_PREFIX)

    logger.info(
        "Loaded Extensions: %s",
        len(bot.loaded_extensions)
    )

    logger.info(
        "Failed Extensions: %s",
        len(bot.failed_extensions)
    )

    logger.info(
        "Registered Slash Commands: %s",
        len(bot.tree.get_commands())
    )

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

    if isinstance(error, commands.NoPrivateMessage):

        await ctx.send(
            "This command can only be used inside a server."
        )

        return

    logger.error(
        "Prefix command error: %s",
        error,
        exc_info=(
            type(error),
            error,
            error.__traceback__
        )
    )


# ============================================================
# CHESS KING | SLASH COMMAND ERRORS
# ============================================================

@bot.tree.error
async def slash_command_error(interaction, error):

    original = getattr(error, "original", error)

    logger.error(
        "Slash command error: %s",
        original,
        exc_info=(
            type(original),
            original,
            original.__traceback__
        )
    )

    message = (
        "Chess King encountered an error while executing "
        "that command. Please try again."
    )

    try:

        if interaction.response.is_done():

            await interaction.followup.send(
                message,
                ephemeral=True
            )

        else:

            await interaction.response.send_message(
                message,
                ephemeral=True
            )

    except discord.HTTPException:

        logger.exception(
            "Could not send slash command error response."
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
# CHESS KING | SHUTDOWN
# ============================================================

async def shutdown():

    logger.info("Shutting down Chess King...")

    if not bot.is_closed():
        await bot.close()


# ============================================================
# CHESS KING | START BOT
# ============================================================

async def main():

    if not TOKEN:

        raise RuntimeError(
            "DISCORD_TOKEN is missing from Render environment variables!"
        )

    logger.info("Starting Chess King...")

    try:

        async with bot:

            await bot.start(TOKEN)

    except discord.LoginFailure:

        logger.critical(
            "Invalid Discord bot token."
        )

        raise

    except Exception:

        logger.exception(
            "Chess King stopped unexpectedly."
        )

        raise


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":

    try:

        asyncio.run(main())

    except KeyboardInterrupt:

        logger.info("Chess King stopped manually.")
