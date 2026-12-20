
import os
import io
import json
import time
import gzip
import asyncio
import sqlite3
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
from collections import defaultdict, deque

import discord
from discord import app_commands
from discord.ext import commands

# ============================================================
# CONFIGURATION
# ============================================================

TOKEN = os.getenv("DISCORD_TOKEN")
PORT = int(os.getenv("PORT", "10000"))
DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

PREFIX_FILE = "prefixes.json"
DEFAULT_PREFIX = "king"

if not TOKEN:
    raise RuntimeError("Missing DISCORD_TOKEN environment variable.")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)

logger = logging.getLogger("Chess King")

COLOR = discord.Color.from_rgb(88, 101, 242)
SUCCESS = discord.Color.green()
DANGER = discord.Color.red()
WARNING = discord.Color.orange()

LOG_TYPES = [
    "moderation", "messages", "members", "roles",
    "channels", "security", "backups"
]

BACKUP_INTERVALS = {
    "5m": 5,
    "10m": 10,
    "30m": 30,
    "1h": 60,
    "6h": 360,
    "24h": 1440
}


# ============================================================
# PREFIX SYSTEM
# ============================================================

def load_prefixes():
    try:
        with open(PREFIX_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, dict):
            raise ValueError("Invalid prefix configuration.")

        if not isinstance(data.get("guilds", {}), dict):
            data["guilds"] = {}

        data.setdefault("default", DEFAULT_PREFIX)
        data.setdefault("guilds", {})

        return data

    except (FileNotFoundError, json.JSONDecodeError, ValueError):
        return {
            "default": DEFAULT_PREFIX,
            "guilds": {}
        }


def get_prefix(bot, message):
    data = load_prefixes()

    if message.guild:
        guild_prefix = data["guilds"].get(str(message.guild.id))

        if isinstance(guild_prefix, str) and guild_prefix:
            return guild_prefix

    prefix = data.get("default", DEFAULT_PREFIX)

    return prefix if isinstance(prefix, str) and prefix else DEFAULT_PREFIX


# ============================================================
# DATABASE
# ============================================================

Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row

db.executescript("""
CREATE TABLE IF NOT EXISTS config (
    guild_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (guild_id, key)
);

CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS backup_history (
    guild_id INTEGER PRIMARY KEY,
    last_backup REAL NOT NULL DEFAULT 0,
    last_error TEXT
);
""")

db.commit()


def get_config(guild_id, key, default=None):
    row = db.execute(
        "SELECT value FROM config WHERE guild_id=? AND key=?",
        (guild_id, key)
    ).fetchone()

    return row["value"] if row else default


def set_config(guild_id, key, value):
    db.execute("""
        INSERT INTO config (guild_id, key, value)
        VALUES (?, ?, ?)
        ON CONFLICT(guild_id, key)
        DO UPDATE SET value=excluded.value
    """, (guild_id, key, str(value)))

    db.commit()


def get_number(guild_id, key, default):
    try:
        return int(get_config(guild_id, key, default))
    except (ValueError, TypeError):
        return default


# ============================================================
# BOT CLASS
# ============================================================

async def health_handler(reader, writer):
    try:
        request = await asyncio.wait_for(reader.readline(), timeout=5)

        if not request:
            return

        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=5)

            if line in (b"\r\n", b"\n", b""):
                break

        body = json.dumps({
            "status": "online",
            "bot": str(bot.user) if bot.user else None,
            "guilds": len(bot.guilds)
        }).encode()

        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n".encode()
            + b"Connection: close\r\n\r\n"
            + body
        )

        writer.write(response)
        await writer.drain()

    except Exception:
        logger.debug("Health endpoint request failed.")

    finally:
        writer.close()

        try:
            await writer.wait_closed()
        except Exception:
            pass


class ProfessionalBot(commands.Bot):

    async def setup_hook(self):
        logger.info("Starting Chess King.")

        # ----------------------------------------------------
        # AUTOMATIC COMMAND EXTENSION LOADER
        # ----------------------------------------------------

        command_folder = Path(__file__).parent / "commands"

        if command_folder.exists():
            extension_files = sorted(
                command_folder.glob("*.py")
            )

            for file in extension_files:
                if file.name == "__init__.py":
                    continue

                extension_name = f"commands.{file.stem}"

                try:
                    await self.load_extension(extension_name)

                    logger.info(
                        "Successfully loaded extension: %s",
                        extension_name
                    )

                except Exception:
                    logger.exception(
                        "Failed to load extension: %s",
                        extension_name
                    )

        else:
            logger.info(
                "No commands folder found. Skipping extensions."
            )

        # ----------------------------------------------------
        # SLASH COMMAND SYNCHRONIZATION
        # Extensions must load before this point.
        # ----------------------------------------------------

        synced = await self.tree.sync()

        logger.info(
            "Synchronized %s slash commands.",
            len(synced)
        )

        # ----------------------------------------------------
        # BACKUP SCHEDULER
        # ----------------------------------------------------

        self.backup_task = asyncio.create_task(
            backup_scheduler(),
            name="backup_scheduler"
        )

        # ----------------------------------------------------
        # RENDER HEALTH SERVER
        # ----------------------------------------------------

        self.health_server = await asyncio.start_server(
            health_handler,
            host="0.0.0.0",
            port=PORT
        )

        logger.info(
            "Health server listening on port %s.",
            PORT
        )

    async def close(self):
        task = getattr(self, "backup_task", None)

        if task:
            task.cancel()

            try:
                await task
            except asyncio.CancelledError:
                pass

        server = getattr(self, "health_server", None)

        if server:
            server.close()
            await server.wait_closed()

        await super().close()


# ============================================================
# CREATE THE ONLY BOT INSTANCE
# ============================================================

intents = discord.Intents.default()

intents.guilds = True
intents.members = True
intents.messages = True
intents.message_content = True
intents.moderation = True

bot = ProfessionalBot(
    command_prefix=get_prefix,
    intents=intents,
    help_command=None
)

backup_lock = asyncio.Lock()

spam_messages = defaultdict(deque)
spam_strikes = defaultdict(deque)
security_cooldowns = {}


# ============================================================
# GENERAL HELPERS
# ============================================================

def make_embed(title, description=None, color=COLOR):
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc)
    )

    embed.set_footer(text="Chess King Management System")

    return embed


async def respond(interaction, content=None, embed=None, ephemeral=True):
    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                content=content,
                embed=embed,
                ephemeral=ephemeral
            )
        else:
            await interaction.response.send_message(
                content=content,
                embed=embed,
                ephemeral=ephemeral
            )

    except discord.HTTPException:
        logger.exception("Could not send interaction response.")


def bot_has(guild, permission):
    member = guild.me

    return bool(
        member and getattr(member.guild_permissions, permission, False)
    )


def hierarchy_check(guild, actor, target):
    me = guild.me

    if me is None:
        return False, "I could not identify my server member."

    if target.id == guild.owner_id:
        return False, "The server owner cannot be moderated."

    if target.id in (actor.id, me.id):
        return False, "You cannot moderate yourself or the bot."

    if actor.id != guild.owner_id and target.top_role >= actor.top_role:
        return False, "That member has an equal or higher role than you."

    if target.top_role >= me.top_role:
        return False, "My highest role must be above the target."

    return True, None


def role_hierarchy_check(guild, actor, role):
    me = guild.me

    if role.is_default() or role.managed:
        return False, "That role cannot be modified."

    if me is None or role >= me.top_role:
        return False, "My highest role must be above that role."

    if actor.id != guild.owner_id and role >= actor.top_role:
        return False, "That role is above or equal to your highest role."

    return True, None


# ============================================================
# Chess King INTERFACE
# ============================================================

class ChessKingView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=180)

    @discord.ui.button(
        label="Commands",
        emoji="📜",
        style=discord.ButtonStyle.primary
    )
    async def commands_button(self, interaction, button):
        embed = make_embed(
            "Chess King Commands",
            "Available server management commands."
        )

        embed.add_field(
            name="Moderation",
            value=(
                "`/ban` — Ban a member\n"
                "`/kick` — Kick a member\n"
                "`/timeout` — Timeout a member\n"
                "`/untimeout` — Remove timeout\n"
                "`/purge` — Delete messages\n"
                "`/warn` — Issue a warning\n"
                "`/warnings` — View warnings"
            ),
            inline=False
        )

        embed.add_field(
            name="Server Management",
            value=(
                "`/role_create` — Create a role\n"
                "`/role_add` — Give a role\n"
                "`/role_remove` — Remove a role\n"
                "`/channel_create` — Create a channel\n"
                "`/category_create` — Create a category\n"
                "`/serverinfo` — Server information"
            ),
            inline=False
        )

        embed.add_field(
            name="Logging and Backups",
            value=(
                "`/logs_setup` — Configure logging\n"
                "`/backup_now` — Create a backup\n"
                "`/backup_interval` — Configure backups\n"
                "`/backup_status` — Backup status"
            ),
            inline=False
        )

        embed.add_field(
            name="Security",
            value="`/security_config` — Configure anti-spam protection",
            inline=False
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )

    @discord.ui.button(
        label="Statistics",
        emoji="📊",
        style=discord.ButtonStyle.secondary
    )
    async def statistics_button(self, interaction, button):
        embed = make_embed(
            "Live Statistics",
            f"**Latency:** {round(bot.latency * 1000)} ms\n"
            f"**Servers:** {len(bot.guilds)}\n"
            f"**Cached Users:** {len(bot.users)}\n"
            f"**Slash Commands:** {len(bot.tree.get_commands())}"
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )

    @discord.ui.button(
        label="Prefix",
        emoji="⚙️",
        style=discord.ButtonStyle.success
    )
    async def prefix_button(self, interaction, button):
        prefix = get_prefix(bot, interaction.message)

        embed = make_embed(
            "Chess King Prefix",
            f"Current prefix: `{prefix}`\n\n"
            f"Try `{prefix}help` or `{prefix}ping`."
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )


async def send_chess_king_panel(destination):
    embed = make_embed(
        "Chess King | Management System",
        "Your professional server management assistant.\n\n"
        "**Prefix:** `king`\n"
        "**Commands:** `king help`\n"
        "**Latency:** Live\n"
        "**Status:** Online",
        COLOR
    )

    if bot.user:
        embed.set_thumbnail(url=bot.user.display_avatar.url)

    embed.add_field(
        name="System Features",
        value=(
            "Moderation • Security • Logging\n"
            "Backups • Server Management"
        ),
        inline=False
    )

    view = ChessKingView()

    await destination.send(embed=embed, view=view)


@bot.command(name="Chess King")
async def chess_king_command(ctx):
    await send_chess_king_panel(ctx)


@bot.command(name="help")
async def chess_king_help(ctx):
    await send_chess_king_panel(ctx)


@bot.command(name="ping")
async def chess_king_ping(ctx):
    latency = round(bot.latency * 1000)

    await ctx.send(
        embed=make_embed(
            "Pong!",
            f"Chess King latency: **{latency} ms**",
            SUCCESS
        )
    )


# ============================================================
# LOGGING SYSTEM
# ============================================================

async def send_log(guild, category, embed):
    channel_id = get_config(guild.id, f"log_{category}")

    if not channel_id:
        return

    channel = guild.get_channel(int(channel_id))

    if channel is None:
        return

    try:
        await channel.send(embed=embed)

    except discord.Forbidden:
        logger.warning("Cannot send logs in channel %s.", channel.id)

    except discord.HTTPException:
        logger.exception("Log delivery failed.")


async def log_action(guild, category, title, description, color=COLOR):
    await send_log(
        guild,
        category,
        make_embed(title, description, color)
    )


# ============================================================
# LOG SETUP
# ============================================================

@bot.tree.command(
    name="logs_setup",
    description="Create private, organized logging channels."
)
@app_commands.checks.has_permissions(manage_guild=True)
async def logs_setup(interaction: discord.Interaction):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    if not bot_has(guild, "manage_channels"):
        return await respond(interaction, "I need Manage Channels permission.")

    await interaction.response.defer(ephemeral=True)

    try:
        me = guild.me

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=False
            ),
            me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True,
                attach_files=True
            )
        }

        owner = guild.get_member(guild.owner_id)

        if owner:
            overwrites[owner] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True
            )

        for role in guild.roles:
            permissions = role.permissions

            if (
                permissions.administrator
                or permissions.manage_guild
                or permissions.manage_messages
                or permissions.moderate_members
            ):
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True
                )

        category_id = get_config(guild.id, "log_category")

        category = (
            guild.get_channel(int(category_id))
            if category_id else None
        )

        if category is None:
            category = await guild.create_category(
                "BOT LOGS",
                overwrites=overwrites,
                reason="Chess King logging setup"
            )
        else:
            await category.edit(
                overwrites=overwrites,
                reason="Updating private log permissions"
            )

        set_config(guild.id, "log_category", category.id)

        created = []
        existing = []

        for log_type in LOG_TYPES:
            channel_name = f"log-{log_type}"

            channel = discord.utils.get(
                category.text_channels,
                name=channel_name
            )

            if channel is None:
                channel = await guild.create_text_channel(
                    channel_name,
                    category=category,
                    reason="Creating logging channel"
                )

                created.append(channel_name)

            else:
                existing.append(channel_name)

            set_config(guild.id, f"log_{log_type}", channel.id)

        embed = make_embed(
            "Logging System Configured",
            "Your private logging channels are ready.",
            SUCCESS
        )

        embed.add_field(
            name="Channels",
            value="\n".join(f"• #{item}" for item in [
                f"log-{item}" for item in LOG_TYPES
            ]),
            inline=False
        )

        embed.add_field(
            name="Created",
            value=", ".join(created) if created else "None",
            inline=False
        )

        embed.add_field(
            name="Already Existing",
            value=", ".join(existing) if existing else "None",
            inline=False
        )

        await interaction.followup.send(
            embed=embed,
            ephemeral=True
        )

        await log_action(
            guild,
            "security",
            "Logging Setup",
            f"Logging configured by {interaction.user.mention}."
        )

    except discord.Forbidden:
        await interaction.followup.send(
            "I lack permission to create or configure channels.",
            ephemeral=True
        )

    except discord.HTTPException as exc:
        logger.exception("Logging setup failed.")

        await interaction.followup.send(
            f"Discord API error: {str(exc)[:1000]}",
            ephemeral=True
        )


# ============================================================
# MODERATION COMMANDS
# ============================================================

@bot.tree.command(name="ban", description="Ban a server member.")
@app_commands.checks.has_permissions(ban_members=True)
async def ban(
    interaction,
    member: discord.Member,
    reason: str = "No reason provided"
):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    allowed, error = hierarchy_check(guild, interaction.user, member)

    if not allowed:
        return await respond(interaction, error)

    if not bot_has(guild, "ban_members"):
        return await respond(interaction, "I need Ban Members permission.")

    try:
        await member.ban(
            reason=reason,
            delete_message_seconds=0
        )

        await log_action(
            guild,
            "moderation",
            "Member Banned",
            f"**Member:** {member} (`{member.id}`)\n"
            f"**Moderator:** {interaction.user.mention}\n"
            f"**Reason:** {reason}",
            DANGER
        )

        await respond(
            interaction,
            embed=make_embed(
                "Member Banned",
                f"{member} was banned.\nReason: {reason}",
                SUCCESS
            )
        )

    except discord.Forbidden:
        await respond(interaction, "Discord prevented the ban.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Ban failed: {exc}")


@bot.tree.command(name="kick", description="Kick a server member.")
@app_commands.checks.has_permissions(kick_members=True)
async def kick(
    interaction,
    member: discord.Member,
    reason: str = "No reason provided"
):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    allowed, error = hierarchy_check(guild, interaction.user, member)

    if not allowed:
        return await respond(interaction, error)

    if not bot_has(guild, "kick_members"):
        return await respond(interaction, "I need Kick Members permission.")

    try:
        await member.kick(reason=reason)

        await log_action(
            guild,
            "moderation",
            "Member Kicked",
            f"**Member:** {member}\n"
            f"**Moderator:** {interaction.user.mention}\n"
            f"**Reason:** {reason}",
            WARNING
        )

        await respond(
            interaction,
            embed=make_embed(
                "Member Kicked",
                f"{member} was kicked.",
                SUCCESS
            )
        )

    except discord.Forbidden:
        await respond(interaction, "I cannot kick this member.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Kick failed: {exc}")


@bot.tree.command(name="timeout", description="Timeout a member.")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(
    interaction,
    member: discord.Member,
    minutes: app_commands.Range[int, 1, 40320],
    reason: str = "No reason provided"
):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    allowed, error = hierarchy_check(guild, interaction.user, member)

    if not allowed:
        return await respond(interaction, error)

    if not bot_has(guild, "moderate_members"):
        return await respond(interaction, "I need Moderate Members permission.")

    try:
        await member.timeout(
            timedelta(minutes=minutes),
            reason=reason
        )

        await log_action(
            guild,
            "moderation",
            "Member Timed Out",
            f"**Member:** {member.mention}\n"
            f"**Duration:** {minutes} minutes\n"
            f"**Moderator:** {interaction.user.mention}\n"
            f"**Reason:** {reason}"
        )

        await respond(
            interaction,
            embed=make_embed(
                "Timeout Applied",
                f"{member.mention} was timed out for {minutes} minutes.",
                SUCCESS
            )
        )

    except discord.Forbidden:
        await respond(interaction, "I cannot timeout this member.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Timeout failed: {exc}")


@bot.tree.command(name="untimeout", description="Remove a member's timeout.")
@app_commands.checks.has_permissions(moderate_members=True)
async def untimeout(interaction, member: discord.Member):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    allowed, error = hierarchy_check(guild, interaction.user, member)

    if not allowed:
        return await respond(interaction, error)

    if not bot_has(guild, "moderate_members"):
        return await respond(interaction, "I need Moderate Members permission.")

    try:
        await member.timeout(
            None,
            reason=f"Removed by {interaction.user}"
        )

        await log_action(
            guild,
            "moderation",
            "Timeout Removed",
            f"**Member:** {member.mention}\n"
            f"**Moderator:** {interaction.user.mention}"
        )

        await respond(
            interaction,
            embed=make_embed(
                "Timeout Removed",
                f"{member.mention} can speak again.",
                SUCCESS
            )
        )

    except discord.Forbidden:
        await respond(interaction, "I cannot remove this timeout.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Operation failed: {exc}")


@bot.tree.command(name="purge", description="Delete multiple messages.")
@app_commands.checks.has_permissions(manage_messages=True)
async def purge(
    interaction,
    amount: app_commands.Range[int, 1, 100]
):
    guild = interaction.guild
    channel = interaction.channel

    if guild is None or not isinstance(
        channel,
        (discord.TextChannel, discord.Thread)
    ):
        return await respond(
            interaction,
            "Use this in a server text channel or thread."
        )

    if not bot_has(guild, "manage_messages"):
        return await respond(interaction, "I need Manage Messages permission.")

    await interaction.response.defer(ephemeral=True)

    try:
        deleted = await channel.purge(
            limit=amount,
            reason=f"Purged by {interaction.user}"
        )

        await interaction.followup.send(
            f"Deleted **{len(deleted)}** messages.",
            ephemeral=True
        )

        await log_action(
            guild,
            "moderation",
            "Messages Purged",
            f"**Channel:** {channel.mention}\n"
            f"**Count:** {len(deleted)}\n"
            f"**Moderator:** {interaction.user.mention}"
        )

    except discord.Forbidden:
        await interaction.followup.send(
            "I cannot delete messages here.",
            ephemeral=True
        )

    except discord.HTTPException as exc:
        await interaction.followup.send(
            f"Purge failed: {exc}",
            ephemeral=True
        )


@bot.tree.command(name="warn", description="Issue a warning.")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn(interaction, member: discord.Member, reason: str):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    if member.id in (guild.owner_id, interaction.user.id) or member.bot:
        return await respond(interaction, "That member cannot be warned.")

    if (
        interaction.user.id != guild.owner_id
        and member.top_role >= interaction.user.top_role
    ):
        return await respond(
            interaction,
            "That member has an equal or higher role."
        )

    db.execute("""
        INSERT INTO warnings (guild_id, user_id, moderator_id, reason, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (
        guild.id,
        member.id,
        interaction.user.id,
        reason,
        datetime.now(timezone.utc).isoformat()
    ))

    db.commit()

    count = db.execute(
        "SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?",
        (guild.id, member.id)
    ).fetchone()[0]

    await log_action(
        guild,
        "moderation",
        "Member Warned",
        f"**Member:** {member.mention}\n"
        f"**Moderator:** {interaction.user.mention}\n"
        f"**Reason:** {reason}\n"
        f"**Total warnings:** {count}"
    )

    await respond(
        interaction,
        embed=make_embed(
            "Warning Issued",
            f"{member.mention} received a warning.\n"
            f"**Reason:** {reason}\n"
            f"**Total warnings:** {count}",
            SUCCESS
        )
    )


@bot.tree.command(name="warnings", description="View a member's warnings.")
@app_commands.checks.has_permissions(moderate_members=True)
async def warnings(interaction, member: discord.Member):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    rows = db.execute("""
        SELECT * FROM warnings
        WHERE guild_id=? AND user_id=?
        ORDER BY id DESC LIMIT 15
    """, (guild.id, member.id)).fetchall()

    count = db.execute(
        "SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?",
        (guild.id, member.id)
    ).fetchone()[0]

    embed = make_embed(
        f"Warnings: {member}",
        f"Total warnings: **{count}**"
    )

    if not rows:
        embed.description += "\nNo warnings found."

    for row in rows:
        embed.add_field(
            name=f"Warning #{row['id']}",
            value=(
                f"**Reason:** {row['reason'][:500]}\n"
                f"**Moderator ID:** {row['moderator_id']}\n"
                f"**Date:** {row['created_at']}"
            ),
            inline=False
        )

    await respond(interaction, embed=embed)


# ============================================================
# ROLE MANAGEMENT
# ============================================================

@bot.tree.command(name="role_create", description="Create a server role.")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_create(
    interaction,
    name: str,
    color: str = "#5865F2"
):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    if not bot_has(guild, "manage_roles"):
        return await respond(interaction, "I need Manage Roles permission.")

    try:
        hex_color = color.removeprefix("#")

        if len(hex_color) != 6:
            raise ValueError

        role = await guild.create_role(
            name=name,
            color=discord.Color(int(hex_color, 16)),
            reason=f"Created by {interaction.user}"
        )

        await log_action(
            guild,
            "roles",
            "Role Created",
            f"**Role:** {role.mention}\n"
            f"**Creator:** {interaction.user.mention}"
        )

        await respond(
            interaction,
            embed=make_embed("Role Created", role.mention, SUCCESS)
        )

    except ValueError:
        await respond(interaction, "Invalid color. Example: #5865F2")

    except discord.Forbidden:
        await respond(interaction, "I cannot create roles.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Role creation failed: {exc}")


async def manage_role(interaction, member, role, adding):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    if not bot_has(guild, "manage_roles"):
        return await respond(interaction, "I need Manage Roles permission.")

    if member.id in (guild.owner_id, interaction.user.id):
        return await respond(
            interaction,
            "You cannot modify that member's roles."
        )

    allowed, error = role_hierarchy_check(
        guild,
        interaction.user,
        role
    )

    if not allowed:
        return await respond(interaction, error)

    if (
        interaction.user.id != guild.owner_id
        and member.top_role >= interaction.user.top_role
    ):
        return await respond(
            interaction,
            "That member has an equal or higher role."
        )

    try:
        if adding:
            await member.add_roles(
                role,
                reason=f"Assigned by {interaction.user}"
            )

            action = "Role Added"
            verb = "added to"

        else:
            await member.remove_roles(
                role,
                reason=f"Removed by {interaction.user}"
            )

            action = "Role Removed"
            verb = "removed from"

        await log_action(
            guild,
            "roles",
            action,
            f"**Member:** {member.mention}\n"
            f"**Role:** {role.mention}\n"
            f"**Moderator:** {interaction.user.mention}"
        )

        await respond(
            interaction,
            embed=make_embed(
                action,
                f"{role.mention} was {verb} {member.mention}.",
                SUCCESS
            )
        )

    except discord.Forbidden:
        await respond(interaction, "I cannot modify that role.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Role operation failed: {exc}")


@bot.tree.command(name="role_add", description="Give a member a role.")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_add(interaction, member: discord.Member, role: discord.Role):
    await manage_role(interaction, member, role, True)


@bot.tree.command(name="role_remove", description="Remove a role from a member.")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_remove(interaction, member: discord.Member, role: discord.Role):
    await manage_role(interaction, member, role, False)


# ============================================================
# CHANNEL AND CATEGORY MANAGEMENT
# ============================================================

@bot.tree.command(name="channel_create", description="Create a server channel.")
@app_commands.checks.has_permissions(manage_channels=True)
@app_commands.choices(channel_type=[
    app_commands.Choice(name="Text", value="text"),
    app_commands.Choice(name="Voice", value="voice")
])
async def channel_create(
    interaction,
    name: str,
    channel_type: app_commands.Choice[str],
    category: discord.CategoryChannel = None
):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    if not bot_has(guild, "manage_channels"):
        return await respond(interaction, "I need Manage Channels permission.")

    try:
        if channel_type.value == "text":
            channel = await guild.create_text_channel(
                name,
                category=category,
                reason=f"Created by {interaction.user}"
            )

        else:
            channel = await guild.create_voice_channel(
                name,
                category=category,
                reason=f"Created by {interaction.user}"
            )

        await log_action(
            guild,
            "channels",
            "Channel Created",
            f"**Channel:** {channel.mention}\n"
            f"**Creator:** {interaction.user.mention}"
        )

        await respond(
            interaction,
            embed=make_embed("Channel Created", channel.mention, SUCCESS)
        )

    except discord.Forbidden:
        await respond(interaction, "I cannot create channels.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Channel creation failed: {exc}")


@bot.tree.command(name="category_create", description="Create a channel category.")
@app_commands.checks.has_permissions(manage_channels=True)
async def category_create(interaction, name: str):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    if not bot_has(guild, "manage_channels"):
        return await respond(interaction, "I need Manage Channels permission.")

    try:
        category = await guild.create_category(
            name,
            reason=f"Created by {interaction.user}"
        )

        await log_action(
            guild,
            "channels",
            "Category Created",
            f"**Category:** {category.name}\n"
            f"**Creator:** {interaction.user.mention}"
        )

        await respond(
            interaction,
            embed=make_embed("Category Created", category.name, SUCCESS)
        )

    except discord.Forbidden:
        await respond(interaction, "I cannot create categories.")

    except discord.HTTPException as exc:
        await respond(interaction, f"Category creation failed: {exc}")


# ============================================================
# SERVER INFORMATION
# ============================================================

@bot.tree.command(name="serverinfo", description="Display server information.")
async def serverinfo(interaction):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    embed = make_embed(
        guild.name,
        f"Server ID: `{guild.id}`"
    )

    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)

    embed.add_field(
        name="Owner",
        value=f"<@{guild.owner_id}>",
        inline=True
    )

    embed.add_field(
        name="Members",
        value=str(guild.member_count),
        inline=True
    )

    embed.add_field(
        name="Roles",
        value=str(len(guild.roles)),
        inline=True
    )

    embed.add_field(
        name="Channels",
        value=str(len(guild.channels)),
        inline=True
    )

    embed.add_field(
        name="Boost Level",
        value=str(guild.premium_tier),
        inline=True
    )

    embed.add_field(
        name="Boosts",
        value=str(guild.premium_subscription_count or 0),
        inline=True
    )

    embed.add_field(
        name="Created",
        value=discord.utils.format_dt(guild.created_at, style="F"),
        inline=False
    )

    await respond(interaction, embed=embed)


# ============================================================
# BACKUP SERIALIZATION
# ============================================================

def serialize_overwrites(channel):
    result = []

    for target, overwrite in channel.overwrites.items():
        allow, deny = overwrite.pair()

        if isinstance(target, discord.Role):
            target_type = "role"

        elif isinstance(target, discord.Member):
            target_type = "member"

        else:
            continue

        result.append({
            "target_type": target_type,
            "target_id": target.id,
            "allow": allow.value,
            "deny": deny.value
        })

    return result


def build_backup(guild):
    roles = []

    for role in guild.roles:
        roles.append({
            "id": role.id,
            "name": role.name,
            "permissions": role.permissions.value,
            "color": role.color.value,
            "hoist": role.hoist,
            "mentionable": role.mentionable,
            "position": role.position,
            "managed": role.managed
        })

    categories = []

    for category in guild.categories:
        categories.append({
            "id": category.id,
            "name": category.name,
            "position": category.position,
            "overwrites": serialize_overwrites(category)
        })

    channels = []

    for channel in guild.channels:
        if isinstance(channel, discord.CategoryChannel):
            continue

        data = {
            "id": channel.id,
            "name": channel.name,
            "position": channel.position,
            "category_id": channel.category_id,
            "overwrites": serialize_overwrites(channel)
        }

        if isinstance(channel, discord.TextChannel):
            data.update({
                "type": "text",
                "topic": channel.topic,
                "nsfw": channel.nsfw,
                "slowmode_delay": channel.slowmode_delay
            })

        elif isinstance(channel, discord.StageChannel):
            data.update({
                "type": "stage",
                "bitrate": channel.bitrate,
                "user_limit": channel.user_limit
            })

        elif isinstance(channel, discord.VoiceChannel):
            data.update({
                "type": "voice",
                "bitrate": channel.bitrate,
                "user_limit": channel.user_limit
            })

        elif isinstance(channel, discord.ForumChannel):
            data.update({
                "type": "forum",
                "topic": channel.topic,
                "nsfw": channel.nsfw,
                "slowmode_delay": channel.slowmode_delay
            })

        else:
            continue

        channels.append(data)

    return {
        "backup_version": 1,
        "backup_type": "server_structure",
        "guild": {
            "id": guild.id,
            "name": guild.name,
            "created_at": guild.created_at.isoformat(),
            "member_count": guild.member_count
        },
        "created_at": datetime.now(timezone.utc).isoformat(),
        "limitations": [
            "Messages and attachments are not backed up.",
            "Member data and member role assignments are not backed up.",
            "Integrations and webhooks are not backed up.",
            "Server icons and banners are not backed up.",
            "Managed roles cannot normally be recreated.",
            "This file is a structural backup, not an automatic restore."
        ],
        "roles": roles,
        "categories": categories,
        "channels": channels
    }


# ============================================================
# BACKUP EXECUTION
# ============================================================

async def perform_backup(guild):
    async with backup_lock:
        channel_id = get_config(guild.id, "log_backups")

        if not channel_id:
            raise RuntimeError("Run /logs_setup first.")

        channel = guild.get_channel(int(channel_id))

        if channel is None:
            raise RuntimeError("Backup channel missing. Run /logs_setup again.")

        if not bot_has(guild, "attach_files"):
            raise RuntimeError("I need Attach Files permission.")

        data = build_backup(guild)

        raw = json.dumps(
            data,
            indent=2,
            ensure_ascii=False
        ).encode("utf-8")

        filename = (
            f"backup-{guild.id}-"
            f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.json"
        )

        upload_data = raw

        if len(upload_data) > guild.filesize_limit:
            upload_data = gzip.compress(raw)
            filename += ".gz"

        if len(upload_data) > guild.filesize_limit:
            raise RuntimeError("Backup exceeds Discord's upload limit.")

        file = discord.File(
            io.BytesIO(upload_data),
            filename=filename
        )

        embed = make_embed(
            "Server Backup Completed",
            f"**Server:** {guild.name}\n"
            f"**Roles:** {len(data['roles'])}\n"
            f"**Categories:** {len(data['categories'])}\n"
            f"**Channels:** {len(data['channels'])}\n"
            f"**Size:** {len(upload_data) / 1024:.2f} KB\n"
            f"**File:** `{filename}`\n\n"
            "Structural backup only. Messages and attachments are excluded.",
            SUCCESS
        )

        await channel.send(embed=embed, file=file)

        db.execute("""
            INSERT INTO backup_history (guild_id, last_backup, last_error)
            VALUES (?, ?, NULL)
            ON CONFLICT(guild_id)
            DO UPDATE SET last_backup=excluded.last_backup, last_error=NULL
        """, (guild.id, time.time()))

        db.commit()

        await log_action(
            guild,
            "backups",
            "Backup Uploaded",
            f"**File:** `{filename}`\n"
            f"**Size:** {len(upload_data) / 1024:.2f} KB"
        )

        return filename, len(upload_data)


@bot.tree.command(name="backup_now", description="Create a server backup.")
@app_commands.checks.has_permissions(administrator=True)
async def backup_now(interaction):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    await interaction.response.defer(ephemeral=True)

    try:
        filename, size = await perform_backup(guild)

        await interaction.followup.send(
            embed=make_embed(
                "Backup Uploaded",
                f"**File:** `{filename}`\n"
                f"**Size:** {size / 1024:.2f} KB\n"
                "Check the private backup channel.",
                SUCCESS
            ),
            ephemeral=True
        )

    except Exception as exc:
        logger.exception("Manual backup failed.")

        db.execute("""
            INSERT INTO backup_history (guild_id, last_backup, last_error)
            VALUES (?, 0, ?)
            ON CONFLICT(guild_id)
            DO UPDATE SET last_error=excluded.last_error
        """, (guild.id, str(exc)[:1000]))

        db.commit()

        await interaction.followup.send(
            f"Backup failed: {str(exc)[:1500]}",
            ephemeral=True
        )


@bot.tree.command(
    name="backup_interval",
    description="Configure automatic backups."
)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.choices(interval=[
    app_commands.Choice(name="5 minutes", value="5m"),
    app_commands.Choice(name="10 minutes", value="10m"),
    app_commands.Choice(name="30 minutes", value="30m"),
    app_commands.Choice(name="1 hour", value="1h"),
    app_commands.Choice(name="6 hours", value="6h"),
    app_commands.Choice(name="24 hours", value="24h")
])
async def backup_interval(
    interaction,
    interval: app_commands.Choice[str]
):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    if not get_config(guild.id, "log_backups"):
        return await respond(interaction, "Run /logs_setup first.")

    minutes = BACKUP_INTERVALS[interval.value]

    set_config(guild.id, "backup_interval", minutes)

    await respond(
        interaction,
        embed=make_embed(
            "Backup Interval Updated",
            f"Automatic backups are now scheduled every **{minutes} minutes**.",
            SUCCESS
        )
    )


@bot.tree.command(name="backup_status", description="View backup status.")
@app_commands.checks.has_permissions(administrator=True)
async def backup_status(interaction):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    interval = get_number(guild.id, "backup_interval", 0)

    row = db.execute(
        "SELECT * FROM backup_history WHERE guild_id=?",
        (guild.id,)
    ).fetchone()

    last = row["last_backup"] if row else 0
    last_error = row["last_error"] if row else None
    channel_id = get_config(guild.id, "log_backups")

    embed = make_embed("Backup Status")

    embed.add_field(
        name="Automatic Backups",
        value="Enabled" if interval else "Disabled",
        inline=True
    )

    embed.add_field(
        name="Interval",
        value=f"{interval} minutes" if interval else "Not configured",
        inline=True
    )

    embed.add_field(
        name="Backup Channel",
        value=f"<#{channel_id}>" if channel_id else "Not configured",
        inline=True
    )

    embed.add_field(
        name="Last Successful Backup",
        value=(
            discord.utils.format_dt(
                datetime.fromtimestamp(last, tz=timezone.utc),
                style="F"
            ) if last else "Never"
        ),
        inline=False
    )

    embed.add_field(
        name="Included",
        value="Roles, categories, channels and permission overwrites.",
        inline=False
    )

    embed.add_field(
        name="Excluded",
        value="Messages, attachments, members, integrations and webhooks.",
        inline=False
    )

    if last_error:
        embed.add_field(
            name="Last Backup Error",
            value=last_error[:1000],
            inline=False
        )

    await respond(interaction, embed=embed)


async def backup_scheduler():
    await bot.wait_until_ready()

    logger.info("Backup scheduler started.")

    while not bot.is_closed():
        try:
            for guild in bot.guilds:
                interval = get_number(
                    guild.id,
                    "backup_interval",
                    0
                )

                if interval <= 0:
                    continue

                if not get_config(guild.id, "log_backups"):
                    continue

                row = db.execute(
                    "SELECT last_backup FROM backup_history WHERE guild_id=?",
                    (guild.id,)
                ).fetchone()

                last = row["last_backup"] if row else 0

                if time.time() - last >= interval * 60:
                    try:
                        await perform_backup(guild)

                        logger.info(
                            "Automatic backup completed for %s.",
                            guild.id
                        )

                    except Exception as exc:
                        logger.exception("Automatic backup failed.")

                        db.execute("""
                            INSERT INTO backup_history (guild_id, last_backup, last_error)
                            VALUES (?, 0, ?)
                            ON CONFLICT(guild_id)
                            DO UPDATE SET last_error=excluded.last_error
                        """, (guild.id, str(exc)[:1000]))

                        db.commit()

        except Exception:
            logger.exception("Backup scheduler error.")

        await asyncio.sleep(30)


# ============================================================
# SECURITY CONFIGURATION
# ============================================================

@bot.tree.command(
    name="security_config",
    description="Configure anti-spam and mention protection."
)
@app_commands.checks.has_permissions(administrator=True)
async def security_config(
    interaction,
    enabled: bool = None,
    spam_limit: app_commands.Range[int, 3, 20] = None,
    spam_window: app_commands.Range[int, 2, 30] = None,
    mention_limit: app_commands.Range[int, 2, 15] = None,
    timeout_minutes: app_commands.Range[int, 1, 1440] = None
):
    guild = interaction.guild

    if guild is None:
        return await respond(interaction, "Server only command.")

    settings = {
        "security_enabled": (
            str(enabled).lower() if enabled is not None else None
        ),
        "spam_limit": spam_limit,
        "spam_window": spam_window,
        "mention_limit": mention_limit,
        "security_timeout": timeout_minutes
    }

    changed = []

    for key, value in settings.items():
        if value is not None:
            set_config(guild.id, key, value)
            changed.append(f"**{key}:** {value}")

    if not changed:
        changed = [
            f"**Enabled:** {get_config(guild.id, 'security_enabled', 'true')}",
            f"**Spam limit:** {get_number(guild.id, 'spam_limit', 6)}",
            f"**Spam window:** {get_number(guild.id, 'spam_window', 5)} seconds",
            f"**Mention limit:** {get_number(guild.id, 'mention_limit', 5)}",
            f"**Timeout:** {get_number(guild.id, 'security_timeout', 5)} minutes"
        ]

    await respond(
        interaction,
        embed=make_embed(
            "Security Configuration",
            "\n".join(changed),
            SUCCESS
        )
    )


async def security_violation(member, reason):
    guild = member.guild
    key = (guild.id, member.id)
    now = time.time()

    strikes = spam_strikes[key]

    while strikes and now - strikes[0] > 300:
        strikes.popleft()

    strikes.append(now)

    await log_action(
        guild,
        "security",
        "Security Violation",
        f"**Member:** {member.mention}\n"
        f"**Reason:** {reason}\n"
        f"**Recent violations:** {len(strikes)}",
        WARNING
    )

    if len(strikes) < 2:
        return

    if now - security_cooldowns.get(key, 0) < 60:
        return

    security_cooldowns[key] = now

    if not bot_has(guild, "moderate_members"):
        return

    me = guild.me

    if me is None:
        return

    if member.id == guild.owner_id or member.top_role >= me.top_role:
        return

    minutes = get_number(
        guild.id,
        "security_timeout",
        5
    )

    try:
        await member.timeout(
            timedelta(minutes=minutes),
            reason=f"Repeated security violations: {reason}"
        )

        strikes.clear()

        await log_action(
            guild,
            "security",
            "Automatic Timeout Applied",
            f"**Member:** {member.mention}\n"
            f"**Duration:** {minutes} minutes\n"
            f"**Reason:** {reason}",
            DANGER
        )

    except discord.Forbidden:
        logger.warning("Security timeout forbidden.")

    except discord.HTTPException:
        logger.exception("Security timeout failed.")


# ============================================================
# MESSAGE HANDLER
# ============================================================

@bot.event
async def on_message(message):
    if message.author.bot:
        return

    try:
        # Exact bot mention opens Chess King.
        if bot.user and message.content.strip() in (
            f"<@{bot.user.id}>",
            f"<@!{bot.user.id}>"
        ):
            await send_chess_king_panel(message.channel)

        # Standalone prefix opens Chess King.
        prefix = get_prefix(bot, message)

        if message.content.strip().lower() == prefix.lower():
            await send_chess_king_panel(message.channel)

        # Security protection.
        if message.guild:
            member = message.author

            if isinstance(member, discord.Member):
                privileged = (
                    member.guild_permissions.administrator
                    or member.guild_permissions.manage_messages
                )

                security_enabled = (
                    get_config(
                        message.guild.id,
                        "security_enabled",
                        "true"
                    ) != "false"
                )

                if not privileged and security_enabled:
                    guild_id = message.guild.id

                    spam_limit = get_number(
                        guild_id,
                        "spam_limit",
                        6
                    )

                    spam_window = get_number(
                        guild_id,
                        "spam_window",
                        5
                    )

                    mention_limit = get_number(
                        guild_id,
                        "mention_limit",
                        5
                    )

                    mention_count = (
                        len(message.mentions)
                        + len(message.role_mentions)
                        + (2 if message.mention_everyone else 0)
                    )

                    if mention_count >= mention_limit:
                        await security_violation(
                            member,
                            f"Mention spam ({mention_count} mentions)"
                        )

                    else:
                        key = (guild_id, member.id)
                        now = time.time()
                        queue = spam_messages[key]

                        queue.append(now)

                        while queue and now - queue[0] > spam_window:
                            queue.popleft()

                        if len(queue) >= spam_limit:
                            queue.clear()

                            await security_violation(
                                member,
                                f"Message spam ({spam_limit} messages in {spam_window} seconds)"
                            )

    except Exception:
        logger.exception("Message processing failed.")

    finally:
        # Required for Chess King prefix commands.
        await bot.process_commands(message)


# ============================================================
# EVENT LOGS
# ============================================================

@bot.event
async def on_message_delete(message):
    if not message.guild:
        return

    content = message.content or "[No cached message content]"
    content = content[:1500]

    await log_action(
        message.guild,
        "messages",
        "Message Deleted",
        f"**Author:** {message.author.mention}\n"
        f"**Channel:** {message.channel.mention}\n"
        f"**Content:**\n{content}",
        DANGER
    )


@bot.event
async def on_message_edit(before, after):
    if (
        not before.guild
        or before.author.bot
        or before.content == after.content
    ):
        return

    await log_action(
        before.guild,
        "messages",
        "Message Edited",
        f"**Author:** {before.author.mention}\n"
        f"**Channel:** {before.channel.mention}\n"
        f"**Before:**\n{(before.content or '[Empty]')[:900]}\n\n"
        f"**After:**\n{(after.content or '[Empty]')[:900]}"
    )


@bot.event
async def on_member_join(member):
    await log_action(
        member.guild,
        "members",
        "Member Joined",
        f"**Member:** {member.mention}\n"
        f"**ID:** `{member.id}`\n"
        f"**Account Created:** {discord.utils.format_dt(member.created_at, style='F')}",
        SUCCESS
    )


@bot.event
async def on_member_remove(member):
    await log_action(
        member.guild,
        "members",
        "Member Left",
        f"**Member:** {member}\n"
        f"**ID:** `{member.id}`",
        WARNING
    )


@bot.event
async def on_guild_role_create(role):
    await log_action(
        role.guild,
        "roles",
        "Role Created",
        f"**Role:** {role.name}\n"
        f"**ID:** `{role.id}`"
    )


@bot.event
async def on_guild_role_delete(role):
    await log_action(
        role.guild,
        "roles",
        "Role Deleted",
        f"**Role:** {role.name}\n"
        f"**ID:** `{role.id}`",
        DANGER
    )


@bot.event
async def on_guild_role_update(before, after):
    changes = []

    if before.name != after.name:
        changes.append(f"**Name:** {before.name} → {after.name}")

    if before.color != after.color:
        changes.append("**Color:** Changed")

    if before.permissions != after.permissions:
        changes.append("**Permissions:** Changed")

    if before.position != after.position:
        changes.append("**Position:** Changed")

    if before.hoist != after.hoist:
        changes.append("**Hoist:** Changed")

    if before.mentionable != after.mentionable:
        changes.append("**Mentionable:** Changed")

    if changes:
        await log_action(
            after.guild,
            "roles",
            "Role Updated",
            f"**Role:** {after.mention}\n" + "\n".join(changes)
        )


@bot.event
async def on_guild_channel_create(channel):
    await log_action(
        channel.guild,
        "channels",
        "Channel Created",
        f"**Channel:** {channel.name}\n"
        f"**ID:** `{channel.id}`"
    )


@bot.event
async def on_guild_channel_delete(channel):
    await log_action(
        channel.guild,
        "channels",
        "Channel Deleted",
        f"**Channel:** {channel.name}\n"
        f"**ID:** `{channel.id}`",
        DANGER
    )


@bot.event
async def on_guild_channel_update(before, after):
    changes = []

    if before.name != after.name:
        changes.append(f"**Name:** {before.name} → {after.name}")

    if before.position != after.position:
        changes.append("**Position:** Changed")

    if before.category_id != after.category_id:
        changes.append("**Category:** Changed")

    if before.overwrites != after.overwrites:
        changes.append("**Permissions:** Changed")

    if (
        hasattr(before, "topic")
        and before.topic != after.topic
    ):
        changes.append("**Topic:** Changed")

    if changes:
        await log_action(
            after.guild,
            "channels",
            "Channel Updated",
            f"**Channel:** {after.name}\n" + "\n".join(changes)
        )


# ============================================================
# SLASH COMMAND HELP
# ============================================================

@bot.tree.command(name="help", description="View all bot commands.")
async def help_command(interaction):
    embed = make_embed(
        "Chess King | Command Center",
        "Moderation, server management, security and backup commands."
    )

    embed.add_field(
        name="Moderation",
        value=(
            "`/ban` — Ban a member\n"
            "`/kick` — Kick a member\n"
            "`/timeout` — Timeout a member\n"
            "`/untimeout` — Remove timeout\n"
            "`/purge` — Delete messages\n"
            "`/warn` — Issue a warning\n"
            "`/warnings` — View warnings"
        ),
        inline=False
    )

    embed.add_field(
        name="Server Management",
        value=(
            "`/role_create` — Create a role\n"
            "`/role_add` — Give a role\n"
            "`/role_remove` — Remove a role\n"
            "`/channel_create` — Create a channel\n"
            "`/category_create` — Create a category\n"
            "`/serverinfo` — Server information"
        ),
        inline=False
    )

    embed.add_field(
        name="Logging",
        value="`/logs_setup` — Configure private logging channels",
        inline=False
    )

    embed.add_field(
        name="Backups",
        value=(
            "`/backup_now` — Create a backup\n"
            "`/backup_interval` — Configure automatic backups\n"
            "`/backup_status` — View backup status"
        ),
        inline=False
    )

    embed.add_field(
        name="Security",
        value="`/security_config` — Configure anti-spam protection",
        inline=False
    )

    await respond(interaction, embed=embed)


# ============================================================
# ERROR HANDLING
# ============================================================

@bot.tree.error
async def on_app_command_error(interaction, error):
    original = getattr(error, "original", error)

    if isinstance(error, app_commands.MissingPermissions):
        message = "You do not have permission to use this command."

    elif isinstance(error, app_commands.BotMissingPermissions):
        message = "I am missing required permissions."

    elif isinstance(error, app_commands.CommandOnCooldown):
        message = f"Try again in {error.retry_after:.1f} seconds."

    elif isinstance(error, app_commands.TransformerError):
        message = "One or more command arguments are invalid."

    elif isinstance(original, discord.Forbidden):
        message = (
            "Discord denied this action. "
            "Check permissions and role hierarchy."
        )

    elif isinstance(original, discord.NotFound):
        message = "The requested Discord resource no longer exists."

    elif isinstance(original, discord.HTTPException):
        message = "Discord returned an API error. Please try again."

    elif isinstance(error, app_commands.CheckFailure):
        message = "You cannot use this command."

    else:
        message = "An unexpected error occurred. The error was logged."

    logger.error(
        "Command error: %s",
        original,
        exc_info=(type(original), original, original.__traceback__)
    )

    await respond(
        interaction,
        embed=make_embed(
            "Command Error",
            message,
            DANGER
        )
    )


# ============================================================
# PREFIX COMMAND ERROR HANDLING
# ============================================================

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return

    if isinstance(error, commands.MissingRequiredArgument):
        message = f"Missing argument: `{error.param.name}`."

    elif isinstance(error, commands.BadArgument):
        message = "One or more command arguments are invalid."

    elif isinstance(error, commands.CommandOnCooldown):
        message = f"Try again in {error.retry_after:.1f} seconds."

    elif isinstance(error, commands.NoPrivateMessage):
        message = "This command can only be used in a server."

    else:
        logger.exception(
            "Prefix command error.",
            exc_info=error
        )

        message = "An unexpected command error occurred."

    try:
        await ctx.send(
            embed=make_embed(
                "Command Error",
                message,
                DANGER
            )
        )
    except discord.HTTPException:
        logger.exception("Could not send prefix command error.")


# ============================================================
# READY EVENT
# ============================================================

@bot.event
async def on_ready():
    logger.info(
        "Logged in as %s | Guilds: %s",
        bot.user,
        len(bot.guilds)
    )

    await bot.change_presence(
        activity=discord.Activity(
            type=discord.ActivityType.watching,
            name="over your server | Chess King help"
        )
    )


# ============================================================
# START
# ============================================================

if __name__ == "__main__":
    logger.info("Connecting to Chess King...")

    bot.run(
        TOKEN,
        log_handler=None
    )
