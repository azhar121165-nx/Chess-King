
import io
import logging
import discord
import aiosqlite

from datetime import datetime, timezone
from discord.ext import commands
from discord import app_commands

# ============================================================
# CHESS KING | PREMIUM TICKET SYSTEM
# ============================================================

DB_PATH = "data/tickets.db"
PURPLE = 0x292438
ACCENT = 0x8064C9

logger = logging.getLogger("ChessKing.Tickets")


# ============================================================
# DATABASE
# ============================================================

async def init_db():
    import os
    os.makedirs("data", exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_counters (
                guild_id INTEGER PRIMARY KEY,
                last_number INTEGER DEFAULT 0
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                ticket_number INTEGER NOT NULL,
                creator_id INTEGER NOT NULL,
                ticket_type TEXT NOT NULL,
                reason TEXT NOT NULL,
                status TEXT DEFAULT 'open',
                claimed_by INTEGER,
                locked_by INTEGER,
                created_at TEXT NOT NULL
            )
        """)
        await db.commit()


async def next_ticket_number(guild_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR IGNORE INTO ticket_counters
            (guild_id, last_number) VALUES (?, 0)
        """, (guild_id,))

        await db.execute("""
            UPDATE ticket_counters
            SET last_number = last_number + 1
            WHERE guild_id = ?
        """, (guild_id,))

        async with db.execute("""
            SELECT last_number FROM ticket_counters
            WHERE guild_id = ?
        """, (guild_id,)) as cursor:
            row = await cursor.fetchone()

        await db.commit()
        return row[0]


async def get_ticket(channel_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        async with db.execute("""
            SELECT * FROM tickets WHERE channel_id = ?
        """, (channel_id,)) as cursor:
            row = await cursor.fetchone()

        return dict(row) if row else None


async def update_ticket(channel_id, field, value):
    allowed = ("status", "claimed_by", "locked_by")

    if field not in allowed:
        raise ValueError("Invalid ticket field.")

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            f"UPDATE tickets SET {field} = ? WHERE channel_id = ?",
            (value, channel_id)
        )
        await db.commit()


# ============================================================
# PERMISSIONS
# ============================================================

def is_ticket_staff(member):
    return (
        member.guild_permissions.administrator
        or member.guild_permissions.manage_channels
    )


def ticket_overwrites(guild, creator, ticket_type):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False
        ),
        creator: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True
        )
    }

    # Automatically discover staff roles.
    for role in guild.roles:
        if role.is_default():
            continue

        if role.permissions.administrator:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True
            )

        elif ticket_type != "Staff Report" and role.permissions.manage_channels:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True
            )

    return overwrites


# ============================================================
# TRANSCRIPT GENERATOR
# ============================================================

async def make_transcript(channel):
    lines = [
        "CHESS KING | TICKET TRANSCRIPT",
        "=" * 55,
        f"Channel: {channel.name}",
        f"Channel ID: {channel.id}",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        "=" * 55,
        ""
    ]

    messages = []

    async for message in channel.history(
        limit=None,
        oldest_first=True
    ):
        messages.append(message)

    for message in messages:
        timestamp = message.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")

        lines.append(
            f"[{timestamp}] {message.author} ({message.author.id})"
        )

        if message.content:
            lines.append(message.content)

        for attachment in message.attachments:
            lines.append(f"Attachment: {attachment.url}")

        if message.embeds:
            lines.append(f"[{len(message.embeds)} embed(s)]")

        lines.append("")

    content = "\n".join(lines)

    return discord.File(
        io.BytesIO(content.encode("utf-8")),
        filename=f"{channel.name}-transcript.txt"
    )


# ============================================================
# CREATE TICKET MODAL
# ============================================================

class TicketReasonModal(discord.ui.Modal):

    def __init__(self, cog, ticket_type):
        super().__init__(title=f"Create {ticket_type} Ticket")

        self.cog = cog
        self.ticket_type = ticket_type

        self.reason = discord.ui.TextInput(
            label="Why did you open this ticket?",
            placeholder="Please explain your issue...",
            style=discord.TextStyle.paragraph,
            min_length=5,
            max_length=1500,
            required=True
        )

        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):

        await interaction.response.defer(ephemeral=True)

        guild = interaction.guild
        creator = interaction.user

        if guild is None:
            return await interaction.followup.send(
                "Tickets can only be created inside a server.",
                ephemeral=True
            )

        number = await next_ticket_number(guild.id)
        ticket_name = f"ticket-{number:04d}"

        category_name = {
            "General Support": "GENERAL SUPPORT",
            "Claim": "CLAIM TICKETS",
            "Staff Report": "STAFF REPORTS"
        }[self.ticket_type]

        category = discord.utils.get(
            guild.categories,
            name=category_name
        )

        if category is None:
            category = await guild.create_category(
                category_name,
                reason="Chess King automatic ticket setup"
            )

        overwrites = ticket_overwrites(
            guild,
            creator,
            self.ticket_type
        )

        channel = await guild.create_text_channel(
            name=ticket_name,
            category=category,
            overwrites=overwrites,
            topic=f"Ticket #{number:04d} | Creator: {creator.id} | {self.ticket_type}"
        )

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                INSERT INTO tickets (
                    channel_id,
                    guild_id,
                    ticket_number,
                    creator_id,
                    ticket_type,
                    reason,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                channel.id,
                guild.id,
                number,
                creator.id,
                self.ticket_type,
                str(self.reason),
                datetime.now(timezone.utc).isoformat()
            ))
            await db.commit()

        embed = discord.Embed(
            title=f"♛ {self.ticket_type} | #{number:04d}",
            description=(
                f"**Dear {creator.mention},**\n\n"
                "Thank you very much for creating a ticket with "
                "**Chess King**.\n\n"
                "Our staff team appreciates your patience and will "
                "assist you as soon as possible.\n\n"
                "**Your submitted reason:**\n"
                f"> {self.reason}\n\n"
                "Please kindly provide any additional information "
                "that may help us resolve your concern.\n\n"
                "We sincerely appreciate your cooperation."
            ),
            color=PURPLE,
            timestamp=datetime.now(timezone.utc)
        )

        embed.set_footer(
            text="Chess King Support • We are here to assist you"
        )

        await channel.send(
            content=f"{creator.mention}",
            embed=embed,
            view=TicketControlView(self.cog)
        )

        await interaction.followup.send(
            f"Your ticket **#{number:04d}** has been created successfully: "
            f"{channel.mention}",
            ephemeral=True
        )


# ============================================================
# TICKET PANEL
# ============================================================

class TicketPanelView(discord.ui.View):

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="General Support",
        emoji="🎫",
        style=discord.ButtonStyle.secondary,
        custom_id="ck_ticket_general"
    )
    async def general(self, interaction, button):
        await interaction.response.send_modal(
            TicketReasonModal(self.cog, "General Support")
        )

    @discord.ui.button(
        label="Claim",
        emoji="💎",
        style=discord.ButtonStyle.secondary,
        custom_id="ck_ticket_claim"
    )
    async def claim(self, interaction, button):
        await interaction.response.send_modal(
            TicketReasonModal(self.cog, "Claim")
        )

    @discord.ui.button(
        label="Staff Report",
        emoji="🛡️",
        style=discord.ButtonStyle.danger,
        custom_id="ck_ticket_report"
    )
    async def report(self, interaction, button):
        await interaction.response.send_modal(
            TicketReasonModal(self.cog, "Staff Report")
        )


# ============================================================
# DELETE REASON MODAL
# ============================================================

class DeleteReasonModal(discord.ui.Modal):

    def __init__(self, cog):
        super().__init__(title="Delete Ticket")
        self.cog = cog

        self.reason = discord.ui.TextInput(
            label="Reason for deleting this ticket",
            placeholder="Enter the deletion reason...",
            style=discord.TextStyle.paragraph,
            min_length=3,
            max_length=1000
        )

        self.add_item(self.reason)

    async def on_submit(self, interaction):

        if not is_ticket_staff(interaction.user):
            return await interaction.response.send_message(
                "Only ticket staff can delete tickets.",
                ephemeral=True
            )

        channel = interaction.channel
        ticket = await get_ticket(channel.id)

        if not ticket:
            return await interaction.response.send_message(
                "Ticket information was not found.",
                ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)

        transcript = await make_transcript(channel)

        creator = interaction.guild.get_member(ticket["creator_id"])

        if creator is None:
            try:
                creator = await interaction.guild.fetch_member(
                    ticket["creator_id"]
                )
            except discord.NotFound:
                creator = None

        claimed = (
            f"<@{ticket['claimed_by']}>"
            if ticket["claimed_by"] else "Not claimed"
        )

        locked = (
            f"<@{ticket['locked_by']}>"
            if ticket["locked_by"] else "Not locked"
        )

        dm_embed = discord.Embed(
            title="♛ Your Chess King Ticket Has Been Closed",
            description=(
                f"Dear {creator.mention if creator else 'Member'},\n\n"
                "Thank you for contacting Chess King Support. "
                "We sincerely appreciate your time and cooperation.\n\n"
                f"**Ticket:** #{ticket['ticket_number']:04d}\n"
                f"**Type:** {ticket['ticket_type']}\n"
                f"**Claimed by:** {claimed}\n"
                f"**Locked by:** {locked}\n"
                f"**Deleted by:** {interaction.user}\n"
                f"**Deletion reason:** {self.reason}\n\n"
                "Your ticket transcript is attached for your records.\n\n"
                "Thank you for trusting our support team."
            ),
            color=PURPLE,
            timestamp=datetime.now(timezone.utc)
        )

        if creator:
            try:
                await creator.send(
                    embed=dm_embed,
                    file=transcript
                )
            except discord.Forbidden:
                logger.warning(
                    "Could not DM ticket creator %s",
                    ticket["creator_id"]
                )

        await interaction.followup.send(
            "Ticket deletion confirmed. The creator has been notified "
            "and the transcript has been prepared.",
            ephemeral=True
        )

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "DELETE FROM tickets WHERE channel_id = ?",
                (channel.id,)
            )
            await db.commit()

        await channel.delete(
            reason=f"Ticket deleted by {interaction.user}: {self.reason}"
        )


# ============================================================
# TICKET CONTROL BUTTONS
# ============================================================

class TicketControlView(discord.ui.View):

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Claim",
        emoji="🙋",
        style=discord.ButtonStyle.success,
        custom_id="ck_ticket_control_claim"
    )
    async def claim_ticket(self, interaction, button):

        if not is_ticket_staff(interaction.user):
            return await interaction.response.send_message(
                "Only administration and ticket staff can claim tickets.",
                ephemeral=True
            )

        ticket = await get_ticket(interaction.channel.id)

        if not ticket:
            return await interaction.response.send_message(
                "Ticket not found.",
                ephemeral=True
            )

        if ticket["claimed_by"]:
            return await interaction.response.send_message(
                f"This ticket is already claimed by <@{ticket['claimed_by']}>.",
                ephemeral=True
            )

        await update_ticket(
            interaction.channel.id,
            "claimed_by",
            interaction.user.id
        )

        embed = discord.Embed(
            title="♛ Ticket Claimed",
            description=(
                f"This ticket is now being handled by "
                f"**{interaction.user.mention}**.\n\n"
                "Please allow our staff member to assist you."
            ),
            color=ACCENT
        )

        await interaction.response.send_message(embed=embed)

    @discord.ui.button(
        label="Lock",
        emoji="🔒",
        style=discord.ButtonStyle.secondary,
        custom_id="ck_ticket_control_lock"
    )
    async def lock_ticket(self, interaction, button):

        if not is_ticket_staff(interaction.user):
            return await interaction.response.send_message(
                "Staff permission required.",
                ephemeral=True
            )

        channel = interaction.channel
        ticket = await get_ticket(channel.id)

        if not ticket:
            return await interaction.response.send_message(
                "Ticket not found.",
                ephemeral=True
            )

        if ticket["status"] == "locked":
            return await interaction.response.send_message(
                "This ticket is already locked.",
                ephemeral=True
            )

        creator = interaction.guild.get_member(ticket["creator_id"])

        if creator:
            await channel.set_permissions(
                creator,
                send_messages=False,
                reason="Ticket locked"
            )

        await update_ticket(channel.id, "status", "locked")
        await update_ticket(channel.id, "locked_by", interaction.user.id)

        transcript = await make_transcript(channel)

        embed = discord.Embed(
            title="🔒 Ticket Locked",
            description=(
                f"Locked by {interaction.user.mention}.\n\n"
                "The ticket conversation transcript is attached below."
            ),
            color=PURPLE
        )

        await interaction.response.send_message(
            embed=embed,
            file=transcript
        )

    @discord.ui.button(
        label="Unlock",
        emoji="🔓",
        style=discord.ButtonStyle.success,
        custom_id="ck_ticket_control_unlock"
    )
    async def unlock_ticket(self, interaction, button):

        if not is_ticket_staff(interaction.user):
            return await interaction.response.send_message(
                "Staff permission required.",
                ephemeral=True
            )

        channel = interaction.channel
        ticket = await get_ticket(channel.id)

        if not ticket:
            return await interaction.response.send_message(
                "Ticket not found.",
                ephemeral=True
            )

        creator = interaction.guild.get_member(ticket["creator_id"])

        if creator:
            await channel.set_permissions(
                creator,
                send_messages=True,
                reason="Ticket unlocked"
            )

        await update_ticket(channel.id, "status", "open")

        await interaction.response.send_message(
            embed=discord.Embed(
                title="🔓 Ticket Unlocked",
                description=(
                    f"{interaction.user.mention} has unlocked this ticket.\n"
                    "The ticket creator can now send messages again."
                ),
                color=ACCENT
            )
        )

    @discord.ui.button(
        label="Delete",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
        custom_id="ck_ticket_control_delete"
    )
    async def delete_ticket(self, interaction, button):

        if not is_ticket_staff(interaction.user):
            return await interaction.response.send_message(
                "Only ticket staff can delete tickets.",
                ephemeral=True
            )

        await interaction.response.send_modal(
            DeleteReasonModal(self.cog)
        )


# ============================================================
# CHESS KING TICKET COG
# ============================================================

class Ticket(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await init_db()

        # Restore persistent buttons after restarts.
        self.bot.add_view(TicketPanelView(self))
        self.bot.add_view(TicketControlView(self))

        logger.info("Chess King Ticket System loaded successfully.")

    @commands.hybrid_command(
        name="ticket_panel",
        description="Create the Chess King support ticket panel."
    )
    @commands.has_permissions(administrator=True)
    async def ticket_panel(self, ctx):

        embed = discord.Embed(
            title="♛ CHESS KING | SUPPORT CENTER",
            description=(
                "Welcome to **Chess King Support**.\n\n"
                "Our administration team is ready to assist you.\n\n"
                "**Please select the appropriate department below:**\n\n"
                "🎫 **General Support**\n"
                "For questions, assistance and general issues.\n\n"
                "💎 **Claim**\n"
                "For claims, rewards and claim-related concerns.\n\n"
                "🛡️ **Staff Report**\n"
                "For confidential reports concerning staff members.\n\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Please explain your reason when creating a ticket.\n\n"
                "*Our team appreciates your patience and cooperation.*"
            ),
            color=PURPLE
        )

        embed.set_footer(
            text="Chess King • Premium Support System"
        )

        await ctx.send(
            embed=embed,
            view=TicketPanelView(self)
        )


# ============================================================
# EXTENSION SETUP
# ============================================================

async def setup(bot):
    await bot.add_cog(Ticket(bot))

