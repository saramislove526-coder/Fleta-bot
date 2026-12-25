import sqlite3
import threading
import time

from config import DATABASE_PATH, MAX_MEMORY_ITEMS

DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)


class Database:
    def __init__(self):
        self._local = threading.local()
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.create_tables()
        self._migrate_schema()

    @property
    def conn(self):
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(DATABASE_PATH, timeout=10.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=5000;")
            self._local.connection = connection
        return connection

    @property
    def cursor(self):
        cursor = getattr(self._local, "cursor", None)
        if cursor is None:
            cursor = self.conn.cursor()
            self._local.cursor = cursor
        return cursor

    def create_tables(self):
        self.cursor.executescript("""
        CREATE TABLE IF NOT EXISTS users (discord_id INTEGER PRIMARY KEY, selected_character INTEGER);
        CREATE TABLE IF NOT EXISTS characters (
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL, name TEXT NOT NULL,
            description TEXT, personality TEXT, speech TEXT, world TEXT, avatar TEXT, is_public INTEGER DEFAULT 0,
            thread_id TEXT
        );
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, character_id INTEGER, memory TEXT,
            category TEXT DEFAULT 'general', created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS affection (
            user_id INTEGER, character_id INTEGER, value INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, character_id)
        );
        CREATE TABLE IF NOT EXISTS moods (
            user_id INTEGER, character_id INTEGER,
            mood TEXT DEFAULT '평온', intensity INTEGER DEFAULT 50,
            reason TEXT DEFAULT '', updated_at REAL DEFAULT 0,
            PRIMARY KEY (user_id, character_id)
        );
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, character_id INTEGER,
            role TEXT, content TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS summaries (
            user_id INTEGER, character_id INTEGER, summary TEXT,
            PRIMARY KEY (user_id, character_id)
        );
        CREATE TABLE IF NOT EXISTS alarms (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL, fire_at REAL NOT NULL,
            note TEXT DEFAULT '', repeat_seconds INTEGER DEFAULT 0,
            attempts INTEGER DEFAULT 0, last_error TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_conversations_user_char ON conversations(user_id, character_id, id);
        CREATE INDEX IF NOT EXISTS idx_memories_user_char ON memories(user_id, character_id, id);
        CREATE INDEX IF NOT EXISTS idx_alarms_fire_at ON alarms(fire_at);
        CREATE TABLE IF NOT EXISTS moderation_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            reason TEXT DEFAULT '',
            moderator_id INTEGER NOT NULL,
            rule_code TEXT DEFAULT '',
            evidence TEXT DEFAULT '',
            status TEXT DEFAULT 'applied',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        );
        CREATE TABLE IF NOT EXISTS moderation_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            message_id INTEGER,
            channel_id INTEGER,
            rule_code TEXT DEFAULT '',
            severity TEXT DEFAULT 'medium',
            excerpt TEXT DEFAULT '',
            moderator_id INTEGER,
            status TEXT DEFAULT 'open',
            note TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_mod_actions_guild ON moderation_actions(guild_id, id);
        CREATE INDEX IF NOT EXISTS idx_mod_reviews_open ON moderation_reviews(guild_id, status, id);
        """)
        self.conn.commit()

    # --- 알람 ---
    def add_alarm(self, user_id, channel_id, fire_at, note="", repeat_seconds=0):
        self.cursor.execute(
            "INSERT INTO alarms(user_id, channel_id, fire_at, note, repeat_seconds) VALUES (?, ?, ?, ?, ?)",
            (user_id, channel_id, fire_at, note, repeat_seconds),
        )
        self.conn.commit()
        return self.cursor.lastrowid

    def get_due_alarms(self, now):
        self.cursor.execute("SELECT * FROM alarms WHERE fire_at <= ? ORDER BY fire_at ASC", (now,))
        return self.cursor.fetchall()

    def delete_alarm(self, alarm_id):
        self.cursor.execute("DELETE FROM alarms WHERE id = ?", (alarm_id,))
        self.conn.commit()

    def reschedule_alarm(self, alarm_id, fire_at):
        self.cursor.execute("UPDATE alarms SET fire_at = ? WHERE id = ?", (fire_at, alarm_id))
        self.conn.commit()

    def bump_alarm_attempt(self, alarm_id: int, error: str = "") -> int:
        """실행 시도 횟수를 늘리고 실패 사유를 남긴 뒤 현재 횟수를 반환한다."""
        self.cursor.execute(
            "UPDATE alarms SET attempts = attempts + 1, last_error = ? WHERE id = ?",
            ((error or "")[:500], alarm_id),
        )
        self.conn.commit()
        self.cursor.execute("SELECT attempts FROM alarms WHERE id = ?", (alarm_id,))
        row = self.cursor.fetchone()
        return int(row["attempts"]) if row else 0

    def reset_alarm_attempts(self, alarm_id: int) -> None:
        self.cursor.execute("UPDATE alarms SET attempts = 0, last_error = '' WHERE id = ?", (alarm_id,))
        self.conn.commit()

    def get_user_alarms(self, user_id, channel_id=None):
        """아직 울리지 않은 예약 알람 목록 (곧 울릴 순)."""
        if channel_id is not None:
            self.cursor.execute(
                "SELECT * FROM alarms WHERE user_id = ? AND channel_id = ? AND fire_at > ? ORDER BY fire_at ASC",
                (user_id, channel_id, time.time()),
            )
        else:
            self.cursor.execute(
                "SELECT * FROM alarms WHERE user_id = ? AND fire_at > ? ORDER BY fire_at ASC",
                (user_id, time.time()),
            )
        return self.cursor.fetchall()

    def cancel_user_alarms(self, user_id, channel_id=None):
        """예약 알람을 취소하고 취소된 개수를 반환."""
        if channel_id is not None:
            self.cursor.execute(
                "SELECT id FROM alarms WHERE user_id = ? AND channel_id = ? AND fire_at > ?",
                (user_id, channel_id, time.time()),
            )
        else:
            self.cursor.execute(
                "SELECT id FROM alarms WHERE user_id = ? AND fire_at > ?",
                (user_id, time.time()),
            )
        ids = [row["id"] for row in self.cursor.fetchall()]
        if ids:
            self.cursor.executemany("DELETE FROM alarms WHERE id = ?", [(i,) for i in ids])
            self.conn.commit()
        return len(ids)

    def get_alarm(self, alarm_id: int, user_id: int | None = None):
        if user_id is None:
            self.cursor.execute("SELECT * FROM alarms WHERE id = ?", (alarm_id,))
        else:
            self.cursor.execute("SELECT * FROM alarms WHERE id = ? AND user_id = ?", (alarm_id, user_id))
        return self.cursor.fetchone()

    def update_alarm(
        self,
        alarm_id: int,
        user_id: int,
        fire_at: float | None = None,
        note: str | None = None,
        repeat_seconds: int | None = None,
    ) -> bool:
        row = self.get_alarm(alarm_id, user_id)
        if row is None:
            return False
        if fire_at is not None and fire_at <= time.time():
            return False
        sets, params = [], []
        if fire_at is not None:
            sets.append("fire_at = ?")
            params.append(float(fire_at))
        if note is not None:
            sets.append("note = ?")
            params.append((note or "")[:200])
        if repeat_seconds is not None:
            sets.append("repeat_seconds = ?")
            params.append(int(repeat_seconds))
        if not sets:
            return False
        params.extend([alarm_id, user_id])
        with self.conn:
            cur = self.conn.execute(
                f"UPDATE alarms SET {', '.join(sets)} WHERE id = ? AND user_id = ?",
                params,
            )
            return cur.rowcount > 0

    def cancel_alarm_by_id(self, user_id: int, alarm_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM alarms WHERE id = ? AND user_id = ?",
                (alarm_id, user_id),
            )
            return cur.rowcount > 0

    def create_character(self, owner_id, name, description="", personality="", speech="", world="", avatar="", is_public=0):
        self.cursor.execute(
            "INSERT INTO characters(owner_id, name, description, personality, speech, world, avatar, is_public) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (owner_id, name, description, personality, speech, world, avatar, is_public),
        )
        self.conn.commit()
        return self.cursor.lastrowid

    def get_user_characters(self, owner_id):
        self.cursor.execute("SELECT * FROM characters WHERE owner_id = ? ORDER BY id DESC", (owner_id,))
        return self.cursor.fetchall()

    def get_public_characters(self, limit: int = 100):
        self.cursor.execute("SELECT * FROM characters WHERE is_public = 1 ORDER BY id DESC LIMIT ?", (limit,))
        return self.cursor.fetchall()

    def get_public_characters_with_threads(self):
        self.cursor.execute("SELECT id FROM characters WHERE is_public = 1 AND thread_id IS NOT NULL")
        return self.cursor.fetchall()

    def search_public_characters(self, query, limit: int = 100):
        query = f"%{query}%"
        self.cursor.execute(
            "SELECT * FROM characters WHERE is_public = 1 AND (name LIKE ? OR description LIKE ? OR personality LIKE ? OR speech LIKE ? OR world LIKE ?) ORDER BY id DESC LIMIT ?",
            (query, query, query, query, query, limit),
        )
        return self.cursor.fetchall()

    def get_character_by_name(self, owner_id, name):
        self.cursor.execute("SELECT * FROM characters WHERE owner_id = ? AND name = ? COLLATE NOCASE", (owner_id, name))
        return self.cursor.fetchone()

    def get_public_character_by_name(self, name):
        self.cursor.execute("SELECT * FROM characters WHERE is_public = 1 AND name = ? COLLATE NOCASE ORDER BY id DESC", (name,))
        return self.cursor.fetchall()

    def get_character(self, character_id):
        self.cursor.execute("SELECT * FROM characters WHERE id = ?", (character_id,))
        return self.cursor.fetchone()

    def delete_character(self, owner_id, name):
        character = self.get_character_by_name(owner_id, name)
        if not character:
            return False
        with self.conn:
            self.conn.execute("DELETE FROM characters WHERE id = ?", (character["id"],))
            self.conn.execute("DELETE FROM memories WHERE character_id = ?", (character["id"],))
            self.conn.execute("DELETE FROM conversations WHERE character_id = ?", (character["id"],))
            self.conn.execute("DELETE FROM summaries WHERE character_id = ?", (character["id"],))
            self.conn.execute("DELETE FROM affection WHERE character_id = ?", (character["id"],))
            self.conn.execute("DELETE FROM moods WHERE character_id = ?", (character["id"],))
            self.conn.execute("UPDATE users SET selected_character = NULL WHERE selected_character = ?", (character["id"],))
        return True

    def update_character(self, owner_id: int, character_id: int, **fields) -> bool:
        allowed = {"name", "description", "personality", "speech", "world", "avatar", "is_public"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return False
        assignments = ", ".join(f"{col} = ?" for col in updates)
        params = [*updates.values(), character_id, owner_id]
        with self.conn:
            cur = self.conn.execute(
                f"UPDATE characters SET {assignments} WHERE id = ? AND owner_id = ?",
                params,
            )
            return cur.rowcount > 0

    def set_character_thread(self, character_id, thread_id):
        self.cursor.execute(
            "UPDATE characters SET thread_id = ? WHERE id = ?",
            (str(thread_id) if thread_id is not None else None, character_id),
        )
        self.conn.commit()

    def update_character_avatar(self, character_id: int, avatar_url: str):
        self.cursor.execute("UPDATE characters SET avatar = ? WHERE id = ?", (avatar_url, character_id))
        self.conn.commit()

    # --- 제재 / 검토 기록 ---
    def record_moderation_action(
        self,
        guild_id: int,
        user_id: int,
        action: str,
        reason: str = "",
        moderator_id: int = 0,
        rule_code: str = "",
        evidence: str = "",
        status: str = "applied",
    ) -> int:
        self.cursor.execute(
            "INSERT INTO moderation_actions(guild_id, user_id, action, reason, moderator_id, rule_code, evidence, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, action, (reason or "")[:1000], moderator_id, rule_code or "", (evidence or "")[:1000], status),
        )
        self.conn.commit()
        return self.cursor.lastrowid

    def get_moderation_action(self, action_id: int):
        self.cursor.execute("SELECT * FROM moderation_actions WHERE id = ?", (action_id,))
        return self.cursor.fetchone()

    def list_moderation_actions(self, guild_id: int, limit: int = 20):
        self.cursor.execute(
            "SELECT * FROM moderation_actions WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, max(1, min(100, int(limit)))),
        )
        return self.cursor.fetchall()

    def add_moderation_review(
        self,
        guild_id: int,
        user_id: int,
        rule_code: str = "",
        severity: str = "medium",
        excerpt: str = "",
        message_id: int | None = None,
        channel_id: int | None = None,
        moderator_id: int | None = None,
    ) -> int:
        self.cursor.execute(
            "INSERT INTO moderation_reviews(guild_id, user_id, message_id, channel_id, rule_code, severity, excerpt, moderator_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, message_id, channel_id, rule_code or "", severity or "medium", (excerpt or "")[:1000], moderator_id),
        )
        self.conn.commit()
        return self.cursor.lastrowid

    def list_moderation_reviews(self, guild_id: int, status: str = "open", limit: int = 20):
        self.cursor.execute(
            "SELECT * FROM moderation_reviews WHERE guild_id = ? AND status = ? ORDER BY id DESC LIMIT ?",
            (guild_id, status, max(1, min(100, int(limit)))),
        )
        return self.cursor.fetchall()

    def resolve_moderation_review(
        self,
        review_id: int,
        moderator_id: int,
        note: str = "",
        status: str = "resolved",
        guild_id: int | None = None,
    ) -> bool:
        query = (
            "UPDATE moderation_reviews SET moderator_id = ?, note = ?, status = ?, "
            "resolved_at = datetime('now', 'localtime') WHERE "
        )
        params: list[object] = [moderator_id, (note or "")[:1000], status]
        if guild_id is None:
            query += "id = ? AND status = 'open'"
            params.append(review_id)
        else:
            query += "guild_id = ? AND id = ? AND status = 'open'"
            params.extend([guild_id, review_id])
        with self.conn:
            cur = self.conn.execute(query, params)
        return cur.rowcount > 0

    def _migrate_schema(self):
        self.cursor.execute("PRAGMA table_info(characters)")
        columns = [row[1] for row in self.cursor.fetchall()]
        if "thread_id" not in columns:
            self.cursor.execute("ALTER TABLE characters ADD COLUMN thread_id TEXT")
            self.conn.commit()
        self.cursor.execute("PRAGMA table_info(alarms)")
        alarm_columns = [row[1] for row in self.cursor.fetchall()]
        if alarm_columns and "repeat_seconds" not in alarm_columns:
            self.cursor.execute("ALTER TABLE alarms ADD COLUMN repeat_seconds INTEGER DEFAULT 0")
            self.conn.commit()
        if alarm_columns and "attempts" not in alarm_columns:
            self.cursor.execute("ALTER TABLE alarms ADD COLUMN attempts INTEGER DEFAULT 0")
            self.conn.commit()
        if alarm_columns and "last_error" not in alarm_columns:
            self.cursor.execute("ALTER TABLE alarms ADD COLUMN last_error TEXT DEFAULT ''")
            self.conn.commit()
        self.cursor.execute("PRAGMA table_info(memories)")
        memory_columns = [row[1] for row in self.cursor.fetchall()]
        if memory_columns:
            changed = False
            if "category" not in memory_columns:
                self.cursor.execute("ALTER TABLE memories ADD COLUMN category TEXT DEFAULT 'general'")
                changed = True
            if "created_at" not in memory_columns:
                self.cursor.execute("ALTER TABLE memories ADD COLUMN created_at TEXT DEFAULT ''")
                changed = True
            if changed:
                self.conn.commit()

    def set_selected_character(self, user_id, character_id):
        self.cursor.execute("INSERT INTO users(discord_id, selected_character) VALUES(?, ?) ON CONFLICT(discord_id) DO UPDATE SET selected_character = excluded.selected_character", (user_id, character_id))
        self.conn.commit()

    def get_selected_character(self, user_id):
        self.cursor.execute("SELECT selected_character FROM users WHERE discord_id = ?", (user_id,))
        row = self.cursor.fetchone()
        return self.get_character(row["selected_character"]) if row and row["selected_character"] else None

    def get_mood(self, user_id: int, character_id: int):
        self.cursor.execute(
            "SELECT mood, intensity, reason, updated_at FROM moods WHERE user_id = ? AND character_id = ?",
            (user_id, character_id),
        )
        return self.cursor.fetchone()

    def set_mood(self, user_id: int, character_id: int, mood: str, intensity: int, reason: str = "", updated_at: float | None = None):
        ts = time.time() if updated_at is None else float(updated_at)
        intensity = max(0, min(100, int(intensity)))
        self.cursor.execute(
            "INSERT INTO moods(user_id, character_id, mood, intensity, reason, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, character_id) DO UPDATE SET mood = excluded.mood, intensity = excluded.intensity, "
            "reason = excluded.reason, updated_at = excluded.updated_at",
            (user_id, character_id, mood, intensity, reason[:200], ts),
        )
        self.conn.commit()

    def get_chat_trigger_enabled(self, guild_id: int) -> bool:
        return self.get_setting(f"chat_trigger_enabled:{guild_id}", "true") == "true"

    def set_chat_trigger_enabled(self, guild_id: int, enabled: bool) -> None:
        self.set_setting(f"chat_trigger_enabled:{guild_id}", "true" if enabled else "false")

    def get_setting(self, key, default=None):
        self.cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = self.cursor.fetchone()
        return row["value"] if row else default

    def set_setting(self, key, value):
        self.cursor.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def add_conversation(self, user_id, character_id, role, content):
        self.cursor.execute("INSERT INTO conversations(user_id, character_id, role, content) VALUES (?, ?, ?, ?)", (user_id, character_id, role, content))
        self.conn.commit()

    def get_conversation(self, user_id, character_id, limit=12):
        self.cursor.execute("SELECT role, content, timestamp FROM conversations WHERE user_id = ? AND character_id = ? ORDER BY id DESC LIMIT ?", (user_id, character_id, limit))
        return list(reversed(self.cursor.fetchall()))

    def count_conversations(self, user_id, character_id):
        self.cursor.execute("SELECT COUNT(*) AS c FROM conversations WHERE user_id = ? AND character_id = ?", (user_id, character_id))
        return self.cursor.fetchone()["c"]

    def get_conversations_for_summary(self, user_id, character_id, keep_recent, limit=12):
        total = self.count_conversations(user_id, character_id)
        older_count = total - keep_recent
        if older_count <= 0:
            return []
        self.cursor.execute(
            "SELECT id, role, content FROM conversations WHERE user_id = ? AND character_id = ? ORDER BY id ASC LIMIT ?",
            (user_id, character_id, min(older_count, limit)),
        )
        return self.cursor.fetchall()

    def delete_summarized_conversations(self, user_id, character_id, last_id):
        self.cursor.execute(
            "DELETE FROM conversations WHERE user_id = ? AND character_id = ? AND id <= ?",
            (user_id, character_id, last_id),
        )
        self.conn.commit()

    def commit_summary_batch(self, user_id, character_id, summary, last_id):
        with self.conn:
            self.conn.execute(
                "INSERT INTO summaries(user_id, character_id, summary) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id, character_id) DO UPDATE SET summary = excluded.summary",
                (user_id, character_id, summary),
            )
            self.conn.execute(
                "DELETE FROM conversations WHERE user_id = ? AND character_id = ? AND id <= ?",
                (user_id, character_id, last_id),
            )

    def get_summary(self, user_id, character_id):
        self.cursor.execute("SELECT summary FROM summaries WHERE user_id = ? AND character_id = ?", (user_id, character_id))
        row = self.cursor.fetchone()
        return row["summary"] if row else ""

    def set_summary(self, user_id, character_id, summary):
        self.cursor.execute(
            "INSERT INTO summaries(user_id, character_id, summary) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, character_id) DO UPDATE SET summary = excluded.summary",
            (user_id, character_id, summary),
        )
        self.conn.commit()

    def add_memory(self, user_id, character_id, memory, category="general"):
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO memories(user_id, character_id, memory, category, created_at) "
                "VALUES (?, ?, ?, ?, datetime('now'))",
                (user_id, character_id, memory, category),
            )
            row_id = cur.lastrowid
            self.conn.execute(
                f"DELETE FROM memories WHERE user_id = ? AND character_id = ? AND id NOT IN "
                f"(SELECT id FROM memories WHERE user_id = ? AND character_id = ? ORDER BY id DESC LIMIT {MAX_MEMORY_ITEMS})",
                (user_id, character_id, user_id, character_id),
            )
        return row_id

    def get_memories(self, user_id, character_id, limit=None):
        if limit is None: limit = MAX_MEMORY_ITEMS
        self.cursor.execute("SELECT memory FROM memories WHERE user_id = ? AND character_id = ? ORDER BY id DESC LIMIT ?", (user_id, character_id, limit))
        return self.cursor.fetchall()

    def get_memories_detailed(self, user_id, character_id, limit=None):
        if limit is None:
            limit = MAX_MEMORY_ITEMS
        self.cursor.execute(
            "SELECT id, memory, category, created_at FROM memories WHERE user_id = ? AND character_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, character_id, limit),
        )
        return self.cursor.fetchall()

    def delete_memory(self, user_id, character_id, memory_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM memories WHERE id = ? AND user_id = ? AND character_id = ?",
                (memory_id, user_id, character_id),
            )
            return cur.rowcount > 0

    def clear_memories(self, user_id, character_id) -> int:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM memories WHERE user_id = ? AND character_id = ?",
                (user_id, character_id),
            )
            return cur.rowcount

    def clear_conversation(self, user_id, character_id):
        with self.conn:
            self.conn.execute("DELETE FROM conversations WHERE user_id = ? AND character_id = ?", (user_id, character_id))
            self.conn.execute("DELETE FROM summaries WHERE user_id = ? AND character_id = ?", (user_id, character_id))

    def close_thread_connection(self):
        cursor = getattr(self._local, "cursor", None)
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
            self._local.cursor = None
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
            self._local.connection = None


db = Database()
