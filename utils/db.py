import os
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, urlunparse
from zoneinfo import ZoneInfo

import mysql.connector

from utils.log import log
from utils.rewards import same_adventure
from utils.wishlist_rank import TOP_PICKS, initial_top_picks, merged_rank, reorder_top_picks

EASTERN = ZoneInfo("America/New_York")


_WISHLIST_COLUMNS = "discord_user_id, adventure, display_name, added_by, created_at, top_rank, top_since"


def _migrate_wishlist_top_rank(cursor) -> int:
    """Add the Top 3 columns to an existing adventure_wishlist table. NULL means "also interested".

    When ``top_rank`` is first added, each player's three oldest requests become
    their #1-#3, waiting since they were requested. Returns how many were ranked.
    The caller commits.
    """
    cursor.execute("SHOW COLUMNS FROM adventure_wishlist LIKE 'top_rank'")
    added_rank = not cursor.fetchall()
    if added_rank:
        cursor.execute("ALTER TABLE adventure_wishlist ADD COLUMN top_rank TINYINT NULL")
    cursor.execute("SHOW COLUMNS FROM adventure_wishlist LIKE 'top_since'")
    if not cursor.fetchall():
        cursor.execute("ALTER TABLE adventure_wishlist ADD COLUMN top_since TIMESTAMP NULL DEFAULT NULL")
    cursor.execute("SHOW INDEX FROM adventure_wishlist WHERE Key_name = 'uq_wishlist_top_rank'")
    if not cursor.fetchall():
        cursor.execute(
            "ALTER TABLE adventure_wishlist ADD UNIQUE KEY uq_wishlist_top_rank (discord_user_id, top_rank)"
        )
    if not added_rank:
        return 0

    cursor.execute("SELECT discord_user_id, adventure, created_at FROM adventure_wishlist")
    rows = [dict(zip(("discord_user_id", "adventure", "created_at"), row)) for row in cursor.fetchall()]
    ranks = initial_top_picks(rows)
    for (user_id, adventure), rank in ranks.items():
        cursor.execute(
            "UPDATE adventure_wishlist SET top_rank=%s, top_since=COALESCE(created_at, CURRENT_TIMESTAMP) "
            "WHERE discord_user_id=%s AND adventure=%s",
            (rank, user_id, adventure),
        )
    return len(ranks)


def migrate_wishlist_top_rank() -> int:
    """Run the Top 3 migration on its own (the web page calls this; the bot runs it in ``init_schema``)."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        ranked = _migrate_wishlist_top_rank(cursor)
        conn.commit()
        cursor.close()
        return ranked
    finally:
        conn.close()


def _connect():
    return mysql.connector.connect(
        host=os.getenv("DATABASE_HOST"),
        port=3306,
        user=os.getenv("DATABASE_USER"),
        password=os.getenv("DATABASE_PASS"),
        database=os.getenv("DATABASE_NAME"),
        charset="utf8mb4",
        collation="utf8mb4_unicode_ci",
    )


def create_rewards_tables(cursor) -> None:
    """Rewards given at each session. Described in AGENTS.md ("Session rewards"); other repos read these."""
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS session_rewards (
            id INT AUTO_INCREMENT PRIMARY KEY,
            session_id INT NULL,
            warhorn_session_id VARCHAR(255) NULL,
            session_date DATE NOT NULL,
            adventure VARCHAR(255) NOT NULL,
            adventure_code VARCHAR(64) NULL,
            dm_user_id BIGINT NULL,
            gold_gp DECIMAL(10,2) NULL,
            downtime_days DECIMAL(5,1) NULL,
            streaming_hours DECIMAL(4,1) NULL,
            rewards_text TEXT NOT NULL,
            posted_text TEXT NULL,
            recap_text MEDIUMTEXT NULL,
            recap_ref VARCHAR(255) NULL,
            recipients_known TINYINT(1) NOT NULL DEFAULT 0,
            discord_channel_id BIGINT NULL,
            discord_message_id BIGINT NULL UNIQUE,
            discord_url VARCHAR(255) NULL,
            source VARCHAR(32) NOT NULL,
            note TEXT NULL,
            superseded_by INT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            KEY ix_rewards_date (session_date),
            KEY ix_rewards_code (adventure_code)
        ) CHARACTER SET utf8mb4
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS session_reward_items (
            reward_id INT NOT NULL,
            position SMALLINT NOT NULL,
            item_name VARCHAR(500) NOT NULL,
            PRIMARY KEY (reward_id, position)
        ) CHARACTER SET utf8mb4
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS session_reward_recipients (
            id INT AUTO_INCREMENT PRIMARY KEY,
            reward_id INT NOT NULL,
            discord_user_id BIGINT NULL,
            player_name VARCHAR(255) NOT NULL,
            character_name VARCHAR(255) NULL,
            note VARCHAR(500) NULL,
            UNIQUE KEY uq_reward_recipient (reward_id, discord_user_id),
            KEY ix_recipient_user (discord_user_id)
        ) CHARACTER SET utf8mb4
    """)


def init_schema():
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS characters (
                user_id BIGINT NOT NULL,
                url VARCHAR(500) NOT NULL,
                name VARCHAR(255) NOT NULL,
                avatar_url VARCHAR(1000),
                PRIMARY KEY (user_id, url)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS feeds (
                url VARCHAR(255) NOT NULL,
                channel_id BIGINT NOT NULL,
                name VARCHAR(255) NOT NULL,
                PRIMARY KEY (url)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rss_seen (
                feed_url VARCHAR(255) NOT NULL,
                entry_id VARCHAR(255) NOT NULL,
                seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (feed_url, entry_id)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS watched_schedules (
                channel_id BIGINT NOT NULL,
                message_id BIGINT NOT NULL,
                PRIMARY KEY (channel_id)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS last_warhorn_sessions (
                channel_id BIGINT NOT NULL,
                sessions_data LONGTEXT NOT NULL,
                PRIMARY KEY (channel_id)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id INT AUTO_INCREMENT PRIMARY KEY,
                warhorn_session_id VARCHAR(255) NOT NULL UNIQUE,
                session_name VARCHAR(255) NOT NULL,
                session_starts_at TIMESTAMP NOT NULL,
                voice_channel_id BIGINT,
                logged_by BIGINT,
                selections_cleared TINYINT(1) NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("SHOW COLUMNS FROM sessions LIKE 'selections_cleared'")
        if not cursor.fetchone():
            cursor.execute(
                "ALTER TABLE sessions ADD COLUMN selections_cleared TINYINT(1) NOT NULL DEFAULT 0"
            )
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_players (
                id INT AUTO_INCREMENT PRIMARY KEY,
                session_id INT NOT NULL,
                discord_user_id BIGINT NOT NULL,
                display_name VARCHAR(255),
                character_url VARCHAR(500),
                character_name VARCHAR(255),
                UNIQUE KEY uq_session_player (session_id, discord_user_id)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_character_selections (
                discord_user_id BIGINT PRIMARY KEY,
                character_url VARCHAR(500) NOT NULL,
                character_name VARCHAR(255) NOT NULL,
                set_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS announcement_log (
                warhorn_session_id VARCHAR(255) NOT NULL,
                announcement_type VARCHAR(50) NOT NULL,
                fired_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (warhorn_session_id, announcement_type)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS schedule_subscribers (
                discord_user_id BIGINT PRIMARY KEY
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS adventure_wishlist (
                discord_user_id BIGINT NOT NULL,
                adventure VARCHAR(255) NOT NULL,
                display_name VARCHAR(255),
                added_by BIGINT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                top_rank TINYINT NULL,
                top_since TIMESTAMP NULL DEFAULT NULL,
                PRIMARY KEY (discord_user_id, adventure),
                UNIQUE KEY uq_wishlist_top_rank (discord_user_id, top_rank)
            ) CHARACTER SET utf8mb4
        """)
        _migrate_wishlist_top_rank(cursor)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS warhorn_sessions (
                warhorn_session_id VARCHAR(255) NOT NULL PRIMARY KEY,
                session_name VARCHAR(255) NOT NULL,
                session_starts_at TIMESTAMP NOT NULL,
                session_ends_at TIMESTAMP NULL,
                last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS discord_events (
                warhorn_session_id VARCHAR(255) NOT NULL PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                discord_event_id BIGINT NOT NULL UNIQUE,
                session_name VARCHAR(255) NOT NULL,
                warhorn_url VARCHAR(500) NOT NULL,
                starts_at TIMESTAMP NOT NULL,
                ends_at TIMESTAMP NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS discord_event_interest_dms (
                discord_event_id BIGINT NOT NULL,
                discord_user_id BIGINT NOT NULL,
                delivered TINYINT(1) NULL,
                claimed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (discord_event_id, discord_user_id)
            ) CHARACTER SET utf8mb4
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS used_signin_links (
                nonce VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
                used_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        create_rewards_tables(cursor)
        cursor.execute("DROP TABLE IF EXISTS player_wishlist")
        cursor.execute("DROP TABLE IF EXISTS session_wishlist")
        conn.commit()
        _backfill_warhorn_sessions(cursor)
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def migrate_from_json():
    """One-time import of existing JSON files into the DB. Renames each file to .migrated on success."""
    _migrate_characters()
    _migrate_feeds()
    _migrate_rss_seen()
    _migrate_watched_schedules()
    _migrate_last_warhorn_sessions()


def _migrate_characters():
    if not os.path.exists("characters.json"):
        return
    try:
        with open("characters.json") as f:
            data = json.load(f)
        conn = _connect()
        try:
            cursor = conn.cursor()
            for user_id_str, chars in data.items():
                for char in chars:
                    cursor.execute(
                        "INSERT IGNORE INTO characters (user_id, url, name, avatar_url) VALUES (%s, %s, %s, %s)",
                        (int(user_id_str), char["url"], char["name"], char.get("avatar_url")),
                    )
            conn.commit()
            cursor.close()
        finally:
            conn.close()
        os.rename("characters.json", "characters.json.migrated")
        log("[DB] Migrated characters.json to database.")
    except Exception as e:
        log(f"[DB] Error migrating characters.json: {e}")


def _migrate_feeds():
    if not os.path.exists("feeds.json"):
        return
    try:
        with open("feeds.json") as f:
            feeds = json.load(f)
        conn = _connect()
        try:
            cursor = conn.cursor()
            for feed in feeds:
                cursor.execute(
                    "INSERT IGNORE INTO feeds (url, channel_id, name) VALUES (%s, %s, %s)",
                    (feed["url"][:255], feed["channel_id"], feed["name"]),
                )
            conn.commit()
            cursor.close()
        finally:
            conn.close()
        os.rename("feeds.json", "feeds.json.migrated")
        log("[DB] Migrated feeds.json to database.")
    except Exception as e:
        log(f"[DB] Error migrating feeds.json: {e}")


def _migrate_rss_seen():
    if not os.path.exists("rss_seen.json"):
        return
    try:
        with open("rss_seen.json") as f:
            seen = json.load(f)
        conn = _connect()
        try:
            cursor = conn.cursor()
            for feed_url, entry_ids in seen.items():
                for entry_id in entry_ids:
                    cursor.execute(
                        "INSERT IGNORE INTO rss_seen (feed_url, entry_id) VALUES (%s, %s)",
                        (feed_url[:255], entry_id[:255]),
                    )
            conn.commit()
            cursor.close()
        finally:
            conn.close()
        os.rename("rss_seen.json", "rss_seen.json.migrated")
        log("[DB] Migrated rss_seen.json to database.")
    except Exception as e:
        log(f"[DB] Error migrating rss_seen.json: {e}")


def _migrate_watched_schedules():
    if not os.path.exists("watched_schedules.json"):
        return
    try:
        with open("watched_schedules.json") as f:
            schedules = json.load(f)
        conn = _connect()
        try:
            cursor = conn.cursor()
            for channel_id_str, data in schedules.items():
                cursor.execute(
                    "INSERT IGNORE INTO watched_schedules (channel_id, message_id) VALUES (%s, %s)",
                    (int(channel_id_str), data["message_id"]),
                )
            conn.commit()
            cursor.close()
        finally:
            conn.close()
        os.rename("watched_schedules.json", "watched_schedules.json.migrated")
        log("[DB] Migrated watched_schedules.json to database.")
    except Exception as e:
        log(f"[DB] Error migrating watched_schedules.json: {e}")


def _migrate_last_warhorn_sessions():
    if not os.path.exists("last_warhorn_sessions.json"):
        return
    try:
        with open("last_warhorn_sessions.json") as f:
            sessions = json.load(f)
        conn = _connect()
        try:
            cursor = conn.cursor()
            for channel_id_str, sessions_data in sessions.items():
                cursor.execute(
                    "INSERT IGNORE INTO last_warhorn_sessions (channel_id, sessions_data) VALUES (%s, %s)",
                    (int(channel_id_str), json.dumps(sessions_data, default=str)),
                )
            conn.commit()
            cursor.close()
        finally:
            conn.close()
        os.rename("last_warhorn_sessions.json", "last_warhorn_sessions.json.migrated")
        log("[DB] Migrated last_warhorn_sessions.json to database.")
    except Exception as e:
        log(f"[DB] Error migrating last_warhorn_sessions.json: {e}")


# --- Characters ---

def load_all_characters() -> dict:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT user_id, url, name, avatar_url FROM characters")
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()
    result = {}
    for row in rows:
        result.setdefault(row["user_id"], []).append({
            "url": row["url"],
            "name": row["name"],
            "avatar_url": row["avatar_url"],
        })
    return result


def save_character(user_id: int, url: str, name: str, avatar_url):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO characters (user_id, url, name, avatar_url)
               VALUES (%s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE name=VALUES(name), avatar_url=VALUES(avatar_url)""",
            (user_id, url, name, avatar_url),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


# --- Feeds ---

def load_all_feeds() -> list:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT url, channel_id, name FROM feeds")
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()
    return [{"url": r["url"], "channel_id": r["channel_id"], "name": r["name"]} for r in rows]


# --- RSS Seen ---

def normalize_feed_url(feed_url: str) -> str:
    return feed_url[:255]


def normalize_entry_id(entry_id: str) -> str:
    if not entry_id:
        return ""
    if "://" in entry_id:
        parsed = urlparse(entry_id)
        path = parsed.path
        if path.startswith("/en/"):
            path = path[3:]
        entry_id = urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))
    return entry_id[:255]


def stable_entry_id(entry: dict) -> str:
    """Return a stable dedup key for a feed entry.

    Some feeds (notably WordPress) set every entry's id to the site homepage URL.
    Prefer the entry link when the id is just the site root.
    """
    entry_id = (entry.get("id") or "").strip()
    link = (entry.get("link") or "").strip()

    if link and entry_id and "://" in entry_id:
        norm_id = normalize_entry_id(entry_id).rstrip("/")
        site_root = "/".join(link.split("/")[:3]).rstrip("/")
        if norm_id.lower() == site_root.lower():
            return normalize_entry_id(link)

    raw = entry_id or link or entry.get("title", "")
    return normalize_entry_id(raw)


def get_seen_ids(feed_url: str) -> set:
    feed_key = normalize_feed_url(feed_url)
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT entry_id FROM rss_seen WHERE feed_url=%s", (feed_key,))
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()
    return {normalize_entry_id(row[0]) for row in rows}


def add_seen_ids(feed_url: str, entry_ids):
    if not entry_ids:
        return
    feed_key = normalize_feed_url(feed_url)
    rows = [
        (feed_key, normalize_entry_id(eid))
        for eid in entry_ids
        if normalize_entry_id(eid)
    ]
    if not rows:
        return
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.executemany(
            "INSERT IGNORE INTO rss_seen (feed_url, entry_id) VALUES (%s, %s)",
            rows,
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def add_seen_id(feed_url: str, entry_id: str):
    add_seen_ids(feed_url, [entry_id])


def prune_seen(feed_url: str, max_count: int, keep_ids: set | None = None):
    feed_key = normalize_feed_url(feed_url)
    protected = {normalize_entry_id(eid) for eid in (keep_ids or set()) if normalize_entry_id(eid)}
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM rss_seen WHERE feed_url=%s", (feed_key,))
        count = cursor.fetchone()[0]
        excess = count - max_count
        if excess > 0:
            if protected:
                placeholders = ", ".join(["%s"] * len(protected))
                cursor.execute(
                    f"""DELETE FROM rss_seen
                        WHERE feed_url=%s AND entry_id NOT IN ({placeholders})
                        ORDER BY seen_at ASC LIMIT %s""",
                    (feed_key, *protected, excess),
                )
            else:
                cursor.execute(
                    "DELETE FROM rss_seen WHERE feed_url=%s ORDER BY seen_at ASC LIMIT %s",
                    (feed_key, excess),
                )
            conn.commit()
        cursor.close()
    finally:
        conn.close()


# --- Watched Schedules ---

def load_all_watched_schedules() -> dict:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT channel_id, message_id FROM watched_schedules")
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()
    return {r["channel_id"]: {"channel_id": r["channel_id"], "message_id": r["message_id"]} for r in rows}


def save_watched_schedule(channel_id: int, message_id: int):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO watched_schedules (channel_id, message_id) VALUES (%s, %s)
               ON DUPLICATE KEY UPDATE message_id=VALUES(message_id)""",
            (channel_id, message_id),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def remove_watched_schedule(channel_id: int):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM watched_schedules WHERE channel_id=%s", (channel_id,))
        conn.commit()
        cursor.close()
    finally:
        conn.close()


# --- Last Warhorn Sessions ---

def load_all_last_sessions() -> dict:
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT channel_id, sessions_data FROM last_warhorn_sessions")
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()
    return {row[0]: json.loads(row[1]) for row in rows}


def save_last_sessions(channel_id: int, sessions_data: list):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO last_warhorn_sessions (channel_id, sessions_data) VALUES (%s, %s)
               ON DUPLICATE KEY UPDATE sessions_data=VALUES(sessions_data)""",
            (channel_id, json.dumps(sessions_data, default=str)),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def remove_last_sessions(channel_id: int):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM last_warhorn_sessions WHERE channel_id=%s", (channel_id,))
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def _warhorn_dt_to_db(value: str | datetime | None):
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _warhorn_dt_to_iso(value) -> str | None:
    dt = _warhorn_dt_to_db(value)
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def record_warhorn_sessions(nodes: list) -> None:
    """Persist Warhorn sessions we've seen via schedule polling or other fetches."""
    if not nodes:
        return

    conn = _connect()
    try:
        cursor = conn.cursor()
        for session in nodes:
            cursor.execute(
                """INSERT INTO warhorn_sessions (warhorn_session_id, session_name, session_starts_at, session_ends_at)
                   VALUES (%s, %s, %s, %s)
                   ON DUPLICATE KEY UPDATE
                       session_name = VALUES(session_name),
                       session_starts_at = VALUES(session_starts_at),
                       session_ends_at = VALUES(session_ends_at),
                       last_seen_at = CURRENT_TIMESTAMP""",
                (
                    session["id"],
                    session["name"],
                    _warhorn_dt_to_db(session["startsAt"]),
                    _warhorn_dt_to_db(session.get("endsAt")),
                ),
            )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def _backfill_warhorn_sessions(cursor) -> None:
    cursor.execute(
        """
        INSERT IGNORE INTO warhorn_sessions (warhorn_session_id, session_name, session_starts_at)
        SELECT warhorn_session_id, session_name, session_starts_at
        FROM sessions
        """
    )


def seed_warhorn_sessions_from_cache() -> None:
    for sessions_data in load_all_last_sessions().values():
        record_warhorn_sessions(sessions_data)


def get_recent_warhorn_sessions(limit: int = 8, now: datetime | None = None) -> list[dict]:
    """Recent past Warhorn sessions from our local cache, not a live API call."""
    from utils.warhorn_api import select_recent_past_sessions

    now = now or datetime.now(timezone.utc)
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT warhorn_session_id, session_name, session_starts_at, session_ends_at
            FROM warhorn_sessions
            WHERE session_starts_at < %s
            ORDER BY session_starts_at DESC
            """,
            (_warhorn_dt_to_db(now),),
        )
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()

    nodes = [
        {
            "id": row["warhorn_session_id"],
            "name": row["session_name"],
            "startsAt": _warhorn_dt_to_iso(row["session_starts_at"]),
            "endsAt": _warhorn_dt_to_iso(row["session_ends_at"]) if row["session_ends_at"] else None,
        }
        for row in rows
    ]
    return select_recent_past_sessions(nodes, limit=limit, now=now)


# --- Discord scheduled events mirrored from Warhorn ---

_DISCORD_EVENT_COLUMNS = (
    "warhorn_session_id, guild_id, discord_event_id, session_name, warhorn_url, starts_at, ends_at"
)


def get_discord_events() -> list[dict]:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(f"SELECT {_DISCORD_EVENT_COLUMNS} FROM discord_events")
        rows = cursor.fetchall()
        cursor.close()
        return rows
    finally:
        conn.close()


def get_discord_event_by_event_id(discord_event_id: int) -> dict | None:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            f"SELECT {_DISCORD_EVENT_COLUMNS} FROM discord_events WHERE discord_event_id=%s",
            (discord_event_id,),
        )
        row = cursor.fetchone()
        cursor.close()
        return row
    finally:
        conn.close()


def save_discord_event(
    warhorn_session_id: str,
    guild_id: int,
    discord_event_id: int,
    session_name: str,
    warhorn_url: str,
    starts_at: datetime,
    ends_at: datetime,
) -> None:
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"""INSERT INTO discord_events ({_DISCORD_EVENT_COLUMNS})
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE
                   guild_id = VALUES(guild_id),
                   discord_event_id = VALUES(discord_event_id),
                   session_name = VALUES(session_name),
                   warhorn_url = VALUES(warhorn_url),
                   starts_at = VALUES(starts_at),
                   ends_at = VALUES(ends_at)""",
            (
                warhorn_session_id,
                guild_id,
                discord_event_id,
                session_name,
                warhorn_url,
                _warhorn_dt_to_db(starts_at),
                _warhorn_dt_to_db(ends_at),
            ),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def remove_discord_event(warhorn_session_id: str) -> None:
    """Forget a mirrored event and the record of who was sent the Interested DM for it."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """DELETE d FROM discord_event_interest_dms d
               JOIN discord_events e ON e.discord_event_id = d.discord_event_id
               WHERE e.warhorn_session_id=%s""",
            (warhorn_session_id,),
        )
        cursor.execute("DELETE FROM discord_events WHERE warhorn_session_id=%s", (warhorn_session_id,))
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def claim_interest_dm(discord_event_id: int, discord_user_id: int) -> bool:
    """Record that this user is getting the Interested DM for this event.

    Returns False if they already got (or are getting) it, so the listener and
    the catch-up loop can't both send one.
    """
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT IGNORE INTO discord_event_interest_dms (discord_event_id, discord_user_id) VALUES (%s, %s)",
            (discord_event_id, discord_user_id),
        )
        claimed = cursor.rowcount == 1
        conn.commit()
        cursor.close()
        return claimed
    finally:
        conn.close()


def claim_signin_link(nonce: str) -> bool:
    """Record that a wishlist sign-in link was used. Returns False if it already was.

    Only the used link's random id is stored, which can't sign anyone in.
    """
    conn = _connect()
    try:
        cursor = conn.cursor()
        # Links expire after minutes (utils/wishlist_link.py), so older ids are no longer needed.
        cursor.execute("DELETE FROM used_signin_links WHERE used_at < CURRENT_TIMESTAMP - INTERVAL 1 DAY")
        cursor.execute("INSERT IGNORE INTO used_signin_links (nonce) VALUES (%s)", (nonce,))
        claimed = cursor.rowcount == 1
        conn.commit()
        cursor.close()
        return claimed
    finally:
        conn.close()


def set_interest_dm_delivered(discord_event_id: int, discord_user_id: int, delivered: bool) -> None:
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE discord_event_interest_dms SET delivered=%s WHERE discord_event_id=%s AND discord_user_id=%s",
            (1 if delivered else 0, discord_event_id, discord_user_id),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


# --- Session Character Selections ---

def get_character_selection(user_id: int):
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT character_url, character_name FROM session_character_selections WHERE discord_user_id=%s",
            (user_id,),
        )
        row = cursor.fetchone()
        cursor.close()
        return row
    finally:
        conn.close()


def set_character_selection(user_id: int, character_url: str, character_name: str):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO session_character_selections (discord_user_id, character_url, character_name)
               VALUES (%s, %s, %s)
               ON DUPLICATE KEY UPDATE character_url=VALUES(character_url), character_name=VALUES(character_name)""",
            (user_id, character_url, character_name),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def clear_character_selections(user_ids: list):
    if not user_ids:
        return
    conn = _connect()
    try:
        cursor = conn.cursor()
        placeholders = ",".join(["%s"] * len(user_ids))
        cursor.execute(
            f"DELETE FROM session_character_selections WHERE discord_user_id IN ({placeholders})",
            user_ids,
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def _eastern_date(value):
    if isinstance(value, datetime):
        starts_at = value
        if starts_at.tzinfo is None:
            starts_at = starts_at.replace(tzinfo=timezone.utc)
    else:
        starts_at = datetime.fromisoformat(str(value)).replace(tzinfo=timezone.utc)
    return starts_at.astimezone(EASTERN).date()


def clear_stale_session_selections(today_eastern=None) -> int:
    """Clear /character play selections for sessions before today (Eastern). Returns count cleared."""
    today_eastern = today_eastern or datetime.now(EASTERN).date()
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT s.id, s.session_starts_at, sp.discord_user_id
            FROM sessions s
            JOIN session_players sp ON sp.session_id = s.id
            WHERE s.selections_cleared = 0
            """
        )
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()

    sessions_to_clear: dict[int, list[int]] = {}
    for row in rows:
        if _eastern_date(row["session_starts_at"]) >= today_eastern:
            continue
        sessions_to_clear.setdefault(row["id"], []).append(row["discord_user_id"])

    if not sessions_to_clear:
        return 0

    cleared_users = 0
    for session_id, user_ids in sessions_to_clear.items():
        clear_character_selections(user_ids)
        cleared_users += len(user_ids)
        conn = _connect()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE sessions SET selections_cleared = 1 WHERE id = %s",
                (session_id,),
            )
            conn.commit()
            cursor.close()
        finally:
            conn.close()

    return cleared_users


# --- Sessions ---

def upsert_session(warhorn_session_id: str, session_name: str, session_starts_at, voice_channel_id: int, logged_by: int) -> int:
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO sessions (warhorn_session_id, session_name, session_starts_at, voice_channel_id, logged_by)
               VALUES (%s, %s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE
                   id = LAST_INSERT_ID(id),
                   session_name = VALUES(session_name),
                   session_starts_at = VALUES(session_starts_at),
                   voice_channel_id = VALUES(voice_channel_id),
                   logged_by = VALUES(logged_by),
                   updated_at = CURRENT_TIMESTAMP""",
            (warhorn_session_id, session_name, session_starts_at, voice_channel_id, logged_by),
        )
        conn.commit()
        session_id = cursor.lastrowid
        cursor.close()
        return session_id
    finally:
        conn.close()


def upsert_session_player(session_id: int, discord_user_id: int, display_name: str, character_url, character_name):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO session_players (session_id, discord_user_id, display_name, character_url, character_name)
               VALUES (%s, %s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE
                   display_name = VALUES(display_name),
                   character_url = VALUES(character_url),
                   character_name = VALUES(character_name)""",
            (session_id, discord_user_id, display_name, character_url, character_name),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def _reward_reference_dates(now_eastern: datetime) -> set:
    today = now_eastern.date()
    dates = {today}
    if now_eastern.hour < 6:
        dates.add(today - timedelta(days=1))
    return dates


def select_rewards_session(rows: list[dict], now: datetime | None = None) -> dict | None:
    """Pick the /gotime session /rewards should use for the current game night."""
    if not rows:
        return None

    now_et = now or datetime.now(EASTERN)
    if now_et.tzinfo is None:
        now_et = now_et.replace(tzinfo=EASTERN)
    else:
        now_et = now_et.astimezone(EASTERN)
    reference_dates = _reward_reference_dates(now_et)

    by_start = [row for row in rows if _eastern_date(row["session_starts_at"]) in reference_dates]
    if by_start:
        return max(by_start, key=lambda row: row["updated_at"])

    # /gotime also touches updated_at on past sessions when it clears their character picks, so those don't count.
    by_logged = [
        row
        for row in rows
        if _eastern_date(row["updated_at"]) in reference_dates
        and _eastern_date(row["session_starts_at"]) >= min(reference_dates)
    ]
    if by_logged:
        return max(by_logged, key=lambda row: row["updated_at"])

    return None


def get_rewards_session(now: datetime | None = None):
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT id, warhorn_session_id, session_name, session_starts_at, updated_at "
            "FROM sessions ORDER BY updated_at DESC",
        )
        rows = cursor.fetchall()
        cursor.close()
    finally:
        conn.close()
    return select_rewards_session(rows, now=now)


def get_session_players(session_id: int) -> list[int]:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT discord_user_id
            FROM session_players
            WHERE session_id = %s
            ORDER BY display_name
            """,
            (session_id,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [row["discord_user_id"] for row in rows]
    finally:
        conn.close()


def get_rewards_session_players(now: datetime | None = None) -> list[int]:
    session = get_rewards_session(now=now)
    if not session:
        return []
    return get_session_players(session["id"])


def get_session_player_details(session_id: int) -> list[dict]:
    """Who /gotime logged, as ``discord_user_id``, ``player_name`` and ``character_name``."""
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """SELECT discord_user_id, COALESCE(display_name, '') AS player_name, character_name
               FROM session_players WHERE session_id = %s ORDER BY display_name""",
            (session_id,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return rows
    finally:
        conn.close()


# --- Session Rewards ---

_REWARD_COLUMNS = (
    "session_id", "warhorn_session_id", "session_date", "adventure", "adventure_code", "dm_user_id",
    "gold_gp", "downtime_days", "streaming_hours", "rewards_text", "posted_text", "recap_text", "recap_ref",
    "recipients_known", "discord_channel_id", "discord_message_id", "discord_url", "source", "note",
)


def _insert_recipients(cursor, reward_id: int, recipients: list[dict]) -> None:
    for person in recipients:
        cursor.execute(
            """INSERT INTO session_reward_recipients
                   (reward_id, discord_user_id, player_name, character_name, note)
               VALUES (%s, %s, %s, %s, %s)""",
            (reward_id, person.get("discord_user_id"), person["player_name"],
             person.get("character_name"), person.get("note")),
        )


def insert_session_rewards(cursor, reward: dict, items: list[str], recipients: list[dict]) -> int:
    """Add one rewards record. The caller commits. ``reward`` may leave out columns that are NULL."""
    values = [reward.get(column) for column in _REWARD_COLUMNS]
    values[_REWARD_COLUMNS.index("recipients_known")] = int(bool(reward.get("recipients_known")))
    cursor.execute(
        f"INSERT INTO session_rewards ({', '.join(_REWARD_COLUMNS)}) VALUES ({', '.join(['%s'] * len(values))})",
        values,
    )
    reward_id = cursor.lastrowid
    for position, item in enumerate(items, start=1):
        cursor.execute(
            "INSERT INTO session_reward_items (reward_id, position, item_name) VALUES (%s, %s, %s)",
            (reward_id, position, item[:500]),
        )
    _insert_recipients(cursor, reward_id, recipients)
    return reward_id


def save_session_rewards(reward: dict, items: list[str], recipients: list[dict]) -> dict:
    """Save a /rewards post. It replaces earlier posts from the same night for the same session or adventure.

    Returns ``{"id", "replaced": [adventure], "others": [{"id", "adventure"}]}``, where ``others`` are
    that night's current rewards for a different adventure, which were left alone.
    """
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """SELECT id, session_id, adventure FROM session_rewards
               WHERE session_date=%s AND superseded_by IS NULL FOR UPDATE""",
            (reward["session_date"],),
        )
        earlier = cursor.fetchall()
        reward_id = insert_session_rewards(cursor, reward, items, recipients)
        replaced, others = [], []
        for row in earlier:
            same_session = reward.get("session_id") is not None and row["session_id"] == reward["session_id"]
            if same_session or same_adventure(row["adventure"], reward["adventure"]):
                cursor.execute("UPDATE session_rewards SET superseded_by=%s WHERE id=%s", (reward_id, row["id"]))
                replaced.append(row["adventure"])
            else:
                others.append({"id": row["id"], "adventure": row["adventure"]})
        conn.commit()
        cursor.close()
        return {"id": reward_id, "replaced": replaced, "others": others}
    finally:
        conn.close()


def supersede_session_rewards(old_ids: list[int], new_id: int) -> None:
    conn = _connect()
    try:
        cursor = conn.cursor()
        for old_id in old_ids:
            cursor.execute(
                "UPDATE session_rewards SET superseded_by=%s WHERE id=%s AND id<>%s", (new_id, old_id, new_id)
            )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def set_reward_recipients(reward_id: int, recipients: list[dict]) -> None:
    """Make ``recipients`` the full list. People who stay keep their character and note."""
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT discord_user_id FROM session_reward_recipients WHERE reward_id=%s AND discord_user_id IS NOT NULL",
            (reward_id,),
        )
        current = {row["discord_user_id"] for row in cursor.fetchall()}
        wanted = {person["discord_user_id"] for person in recipients}
        for user_id in current - wanted:
            cursor.execute(
                "DELETE FROM session_reward_recipients WHERE reward_id=%s AND discord_user_id=%s", (reward_id, user_id)
            )
        _insert_recipients(cursor, reward_id, [p for p in recipients if p["discord_user_id"] not in current])
        cursor.execute("UPDATE session_rewards SET recipients_known=1 WHERE id=%s", (reward_id,))
        conn.commit()
        cursor.close()
    finally:
        conn.close()


# --- Announcement Log ---

def has_announcement_fired(warhorn_session_id: str, announcement_type: str) -> bool:
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM announcement_log WHERE warhorn_session_id=%s AND announcement_type=%s",
            (warhorn_session_id, announcement_type),
        )
        result = cursor.fetchone() is not None
        cursor.close()
        return result
    finally:
        conn.close()


def mark_announcement_fired(warhorn_session_id: str, announcement_type: str):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT IGNORE INTO announcement_log (warhorn_session_id, announcement_type) VALUES (%s, %s)",
            (warhorn_session_id, announcement_type),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


# --- Schedule Subscribers ---

def get_all_subscribers() -> list:
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT discord_user_id FROM schedule_subscribers")
        rows = cursor.fetchall()
        cursor.close()
        return [row[0] for row in rows]
    finally:
        conn.close()


def is_subscribed(user_id: int) -> bool:
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM schedule_subscribers WHERE discord_user_id=%s", (user_id,))
        result = cursor.fetchone() is not None
        cursor.close()
        return result
    finally:
        conn.close()


def add_subscriber(user_id: int):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT IGNORE INTO schedule_subscribers (discord_user_id) VALUES (%s)", (user_id,))
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def remove_subscriber(user_id: int):
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM schedule_subscribers WHERE discord_user_id=%s", (user_id,))
        conn.commit()
        cursor.close()
    finally:
        conn.close()


# --- Adventure Wishlist ---

def add_adventure_wishlist(
    discord_user_id: int,
    adventure: str,
    display_name: str,
    added_by: int,
) -> bool:
    """Request an adventure to be run. Returns True if newly added.

    A new request takes the player's next open Top 3 slot, so picks fill in
    request order; with three picks already, it is "also interested".
    """
    adventure = adventure.strip()
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """INSERT IGNORE INTO adventure_wishlist (discord_user_id, adventure, display_name, added_by)
               VALUES (%s, %s, %s, %s)""",
            (discord_user_id, adventure, display_name, added_by),
        )
        added = cursor.rowcount == 1
        if added:
            _compact_top_ranks(cursor, [discord_user_id])
            taken = len(_ranked_picks(cursor, discord_user_id))
            if taken < TOP_PICKS:
                cursor.execute(
                    "UPDATE adventure_wishlist SET top_rank=%s, top_since=CURRENT_TIMESTAMP "
                    "WHERE discord_user_id=%s AND adventure=%s",
                    (taken + 1, discord_user_id, adventure),
                )
        conn.commit()
        cursor.close()
        return added
    finally:
        conn.close()


def remove_adventure_wishlist(discord_user_id: int, adventure: str) -> bool:
    adventure = adventure.strip()
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)  # _compact_top_ranks reads rows by column name
        cursor.execute(
            "DELETE FROM adventure_wishlist WHERE discord_user_id=%s AND adventure=%s",
            (discord_user_id, adventure),
        )
        removed = cursor.rowcount > 0
        if removed:
            _compact_top_ranks(cursor, [discord_user_id])
        conn.commit()
        cursor.close()
        return removed
    finally:
        conn.close()


def get_adventure_wishlist_for_user(discord_user_id: int) -> list:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            f"""SELECT {_WISHLIST_COLUMNS}
               FROM adventure_wishlist
               WHERE discord_user_id=%s
               ORDER BY created_at""",
            (discord_user_id,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return rows
    finally:
        conn.close()


def get_adventure_wishlist() -> list:
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            f"""SELECT {_WISHLIST_COLUMNS}
               FROM adventure_wishlist
               ORDER BY adventure, created_at""",
        )
        rows = cursor.fetchall()
        cursor.close()
        return rows
    finally:
        conn.close()


def get_adventure_wishlist_for_adventure(adventure: str) -> list:
    adventure = adventure.strip()
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            f"""SELECT {_WISHLIST_COLUMNS}
               FROM adventure_wishlist
               WHERE adventure=%s
               ORDER BY display_name, created_at""",
            (adventure,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return rows
    finally:
        conn.close()


def get_logged_session_players() -> list[dict]:
    """Every player /gotime recorded, with their name then, and the session's name and start time (UTC, naive)."""
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """SELECT s.session_name, s.session_starts_at, sp.discord_user_id, sp.display_name
               FROM sessions s
               JOIN session_players sp ON sp.session_id = s.id
               ORDER BY s.session_starts_at""",
        )
        rows = cursor.fetchall()
        cursor.close()
        return rows
    finally:
        conn.close()


def rename_adventure_wishlist(old: str, new: str) -> dict:
    """Move every request for ``old`` to ``new``.

    A player who already requested ``new`` keeps that row; their ``old`` row
    is dropped. Returns ``{"moved": n, "merged": n}``.
    """
    old, new = old.strip(), new.strip()
    if not old or not new or old == new:
        return {"moved": 0, "merged": 0}

    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        # Players who requested both lose their ``old`` row below, so note
        # both Top 3 ranks first and keep the better one on ``new``.
        cursor.execute(
            """SELECT o.discord_user_id, o.top_rank AS old_rank, o.top_since AS old_since,
                      n.top_rank AS new_rank, n.top_since AS new_since
               FROM adventure_wishlist o
               JOIN adventure_wishlist n ON n.discord_user_id = o.discord_user_id AND BINARY n.adventure = %s
               WHERE BINARY o.adventure = %s""",
            (new, old),
        )
        both = cursor.fetchall()
        # BINARY: the column collation ignores case, so a plain
        # comparison would also match the rows just renamed to ``new``.
        cursor.execute(
            "UPDATE IGNORE adventure_wishlist SET adventure=%s WHERE BINARY adventure=%s",
            (new, old),
        )
        moved = cursor.rowcount
        cursor.execute("DELETE FROM adventure_wishlist WHERE BINARY adventure=%s", (old,))
        merged = cursor.rowcount
        for row in both:
            rank = merged_rank(row["old_rank"], row["new_rank"])
            if rank is None or rank == row["new_rank"]:
                continue
            dates = [d for d in (row["old_since"], row["new_since"]) if d]
            cursor.execute(
                "UPDATE adventure_wishlist SET top_rank=NULL WHERE discord_user_id=%s AND top_rank=%s",
                (row["discord_user_id"], rank),
            )
            cursor.execute(
                "UPDATE adventure_wishlist SET top_rank=%s, top_since=COALESCE(%s, CURRENT_TIMESTAMP) "
                "WHERE discord_user_id=%s AND BINARY adventure=%s",
                (rank, min(dates) if dates else None, row["discord_user_id"], new),
            )
        _compact_top_ranks(cursor, [row["discord_user_id"] for row in both])
        conn.commit()
        cursor.close()
        return {"moved": moved, "merged": merged}
    finally:
        conn.close()


def _ranked_picks(cursor, discord_user_id: int) -> list[dict]:
    """A player's Top 3 rows, best first. ``cursor`` must be a dictionary cursor."""
    cursor.execute(
        """SELECT adventure, top_rank, top_since FROM adventure_wishlist
           WHERE discord_user_id=%s AND top_rank IS NOT NULL
           ORDER BY top_rank""",
        (discord_user_id,),
    )
    return cursor.fetchall()


def _write_top_picks(cursor, discord_user_id: int, previous: list[dict], picks: list[str]) -> None:
    """Store ``picks`` (best first) as ranks 1..n. Entries that stay in the Top 3 keep their ``top_since``."""
    since = {row["adventure"]: row["top_since"] for row in previous}
    # Clear first, so the unique (player, rank) key doesn't trip while ranks shuffle.
    cursor.execute(
        "UPDATE adventure_wishlist SET top_rank=NULL, top_since=NULL "
        "WHERE discord_user_id=%s AND (top_rank IS NOT NULL OR top_since IS NOT NULL)",
        (discord_user_id,),
    )
    for rank, adventure in enumerate(picks, start=1):
        cursor.execute(
            "UPDATE adventure_wishlist SET top_rank=%s, top_since=COALESCE(%s, CURRENT_TIMESTAMP) "
            "WHERE discord_user_id=%s AND adventure=%s",
            (rank, since.get(adventure), discord_user_id, adventure),
        )


def _compact_top_ranks(cursor, discord_user_ids: list[int]) -> None:
    """Renumber each player's remaining picks 1..n, e.g. after their #1 was removed."""
    for user_id in set(discord_user_ids):
        previous = _ranked_picks(cursor, user_id)
        if [row["top_rank"] for row in previous] != list(range(1, len(previous) + 1)):
            _write_top_picks(cursor, user_id, previous, [row["adventure"] for row in previous])


def set_adventure_wishlist_rank(discord_user_id: int, adventure: str, rank: int | None) -> list[str] | None:
    """Put one of a player's requests at Top 3 ``rank`` (1-3), or back to "also interested" (None).

    Picks at or below that rank move down one; a 4th drops to "also interested".
    Returns the player's Top 3 afterwards, best first, or None if they hadn't requested ``adventure``.
    """
    adventure = adventure.strip()
    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT 1 FROM adventure_wishlist WHERE discord_user_id=%s AND adventure=%s",
            (discord_user_id, adventure),
        )
        if not cursor.fetchone():
            cursor.close()
            return None
        previous = _ranked_picks(cursor, discord_user_id)
        picks = reorder_top_picks([row["adventure"] for row in previous], adventure, rank)
        _write_top_picks(cursor, discord_user_id, previous, picks)
        conn.commit()
        cursor.close()
        return picks
    finally:
        conn.close()


def remove_adventure_wishlist_entries(
    adventure: str,
    discord_user_ids: list[int] | None = None,
) -> list[dict]:
    """Remove wishlist rows for an adventure.

    Pass user ids to remove those players only; omit them to clear everyone.
    An empty user-id list is a no-op. Returns the rows that were deleted.
    """
    adventure = adventure.strip()
    if discord_user_ids is not None and not discord_user_ids:
        return []

    conn = _connect()
    try:
        cursor = conn.cursor(dictionary=True)
        if discord_user_ids is None:
            cursor.execute(
                f"""SELECT {_WISHLIST_COLUMNS}
                   FROM adventure_wishlist
                   WHERE adventure=%s
                   ORDER BY display_name, created_at""",
                (adventure,),
            )
        else:
            placeholders = ",".join(["%s"] * len(discord_user_ids))
            cursor.execute(
                f"""SELECT {_WISHLIST_COLUMNS}
                    FROM adventure_wishlist
                    WHERE adventure=%s AND discord_user_id IN ({placeholders})
                    ORDER BY display_name, created_at""",
                (adventure, *discord_user_ids),
            )
        rows = cursor.fetchall()
        if not rows:
            cursor.close()
            return []

        ids = [row["discord_user_id"] for row in rows]
        placeholders = ",".join(["%s"] * len(ids))
        cursor.execute(
            f"DELETE FROM adventure_wishlist WHERE adventure=%s AND discord_user_id IN ({placeholders})",
            (adventure, *ids),
        )
        _compact_top_ranks(cursor, ids)
        conn.commit()
        cursor.close()
        return rows
    finally:
        conn.close()
