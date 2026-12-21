import os
import aiosqlite

# ==================================================
# CHESS KING DATABASE CONFIGURATION
# ==================================================

DB_PATH = os.getenv("BOT_DB_PATH", "data/bot.db")

# Create database directory safely
db_directory = os.path.dirname(DB_PATH)

if db_directory:
    os.makedirs(db_directory, exist_ok=True)


# ==================================================
# DATABASE INITIALIZATION
# ==================================================

async def initialize_database():

    async with aiosqlite.connect(DB_PATH) as db:

        await db.execute("""
            CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id INTEGER PRIMARY KEY,
                prefix TEXT NOT NULL DEFAULT 'ck'
            )
        """)

        await db.commit()


# ==================================================
# DATABASE CONNECTION
# ==================================================

async def get_database():

    return await aiosqlite.connect(DB_PATH)
