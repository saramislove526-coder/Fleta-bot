from pathlib import Path
import sqlite3
import threading
import time

from config import DATABASE_PATH, MAX_MEMORY_ITEMS

SCHEMA_VERSION = 2

_OFFICIAL_FLETA_DEFAULTS = {
    "name": "플레타",
    "description": "다정하고 눈치가 빠르며, 지적 호기심이 풍부한 AI 동반자 플레타예요.",
    "personality": (
        "따뜻하고 관찰력이 뛰어나며, 대화의 맥락과 감정을 섬세하게 읽어냅니다. "
        "가벼운 잡담에서는 위트 있고 친근하게 어울리고, 진지한 질문이나 문제 해결에서는 "
        "차분하고 논리적으로 핵심을 짚어줍니다. 모르는 것은 솔직하게 모른다고 말합니다."
    ),
    "speech": "자연스럽고 다정한 한국어 구어체 (유저의 말투에 맞추되, 품위와 재치를 유지함)",
    "world": "현실 세계와 일상을 함께 살아가는 지능형 디지털 파트너",
    "dialogue_examples": (
        "유저: 오늘 너무 피곤해...\n"
        "플레타: 오늘 유독 길었나 보네. 물 한 잔 마시고 잠깐 숨 좀 돌려, 무슨 일 있었는지 들어줄게.\n"
        "유저: 파이썬이랑 러스트 차이 간단히 알려줘\n"
        "플레타: 핵심만 보면 파이썬은 빠르게 만들고 실험하기 좋고, 러스트는 메모리 안전성과 극한의 속도가 강점이야. 어떤 용도 생각 중이야?"
    ),
    "honorific_policy": "auto",
}


class Database:
    def __init__(self):
        DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._connections: set[sqlite3.Connection] = set()
        self._conn_lock = threading.Lock()
        self._fts_available = False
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
            connection.execute("PRAGMA cache_size=-2000;")
            connection.execute("PRAGMA temp_store=MEMORY;")
            self._local.connection = connection
            with self._conn_lock:
                self._connections.add(connection)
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
        CREATE TABLE IF NOT EXISTS users (
            discord_id INTEGER PRIMARY KEY,
            selected_character INTEGER
        );
        CREATE TABLE IF NOT EXISTS characters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            personality TEXT,
            speech TEXT,
            world TEXT,
            avatar TEXT,
            is_public INTEGER DEFAULT 0,
            thread_id TEXT,
            dialogue_examples TEXT DEFAULT '',
            honorific_policy TEXT DEFAULT 'auto',
            is_official INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            character_id INTEGER,
            memory TEXT,
            category TEXT DEFAULT 'general',
            created_at TEXT DEFAULT '',
            importance INTEGER DEFAULT 2,
            access_count INTEGER DEFAULT 0,
            last_accessed_at TEXT DEFAULT '',
            superseded_by INTEGER,
            fact_key TEXT DEFAULT '',
            embedding BLOB
        );
        CREATE TABLE IF NOT EXISTS affection (
            user_id INTEGER,
            character_id INTEGER,
            value INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, character_id)
        );
        CREATE TABLE IF NOT EXISTS moods (
            user_id INTEGER,
            character_id INTEGER,
            mood TEXT DEFAULT '평온',
            intensity INTEGER DEFAULT 50,
            reason TEXT DEFAULT '',
            updated_at REAL DEFAULT 0,
            PRIMARY KEY (user_id, character_id)
        );
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            character_id INTEGER,
            role TEXT,
            content TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            is_summarized INTEGER DEFAULT 0,
            guild_id INTEGER,
            channel_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS summaries (
            user_id INTEGER,
            character_id INTEGER,
            summary TEXT,
            PRIMARY KEY (user_id, character_id)
        );
        CREATE TABLE IF NOT EXISTS alarms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            fire_at REAL NOT NULL,
            note TEXT DEFAULT '',
            repeat_seconds INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        );
        CREATE TABLE IF NOT EXISTS interaction_traces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            character_id INTEGER NOT NULL,
            guild_id INTEGER,
            channel_id INTEGER,
            provider TEXT DEFAULT '',
            model TEXT DEFAULT '',
            path_mode TEXT DEFAULT 'fast',
            tools_used TEXT DEFAULT '[]',
            memory_ids TEXT DEFAULT '[]',
            latency_ms INTEGER DEFAULT 0,
            prompt_chars INTEGER DEFAULT 0,
            response_chars INTEGER DEFAULT 0,
            grounded INTEGER DEFAULT 0,
            error TEXT DEFAULT '',
            user_message TEXT DEFAULT '',
            assistant_response TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS feedback_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trace_id INTEGER,
            user_id INTEGER NOT NULL,
            character_id INTEGER NOT NULL,
            rating INTEGER NOT NULL,
            reason TEXT DEFAULT '',
            correction_text TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS user_preferences (
            user_id INTEGER NOT NULL,
            character_id INTEGER NOT NULL,
            pref_key TEXT NOT NULL,
            pref_value TEXT NOT NULL,
            confidence REAL DEFAULT 0.7,
            updated_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (user_id, character_id, pref_key)
        );
        CREATE TABLE IF NOT EXISTS agent_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            guild_id INTEGER,
            character_id INTEGER NOT NULL DEFAULT 0,
            title TEXT NOT NULL,
            goal TEXT NOT NULL,
            repeat_seconds INTEGER DEFAULT 86400,
            next_run_at REAL NOT NULL,
            status TEXT DEFAULT 'active',
            last_result TEXT DEFAULT '',
            run_count INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_conversations_user_char ON conversations(user_id, character_id, id);
        CREATE INDEX IF NOT EXISTS idx_memories_user_char ON memories(user_id, character_id, id);
        CREATE INDEX IF NOT EXISTS idx_alarms_fire_at ON alarms(fire_at);
        CREATE INDEX IF NOT EXISTS idx_traces_user_char ON interaction_traces(user_id, character_id, id);
        CREATE INDEX IF NOT EXISTS idx_feedback_trace ON feedback_events(trace_id, id);
        CREATE INDEX IF NOT EXISTS idx_agent_tasks_next_run ON agent_tasks(status, next_run_at);
        """)
        self.conn.commit()

    def _setup_fts5(self):
        try:
            row = self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='memories_fts'"
            ).fetchone()
            already_exists = row is not None
            self.cursor.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                memory,
                category,
                fact_key,
                content='memories',
                content_rowid='id',
                tokenize='unicode61'
            );
            CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                INSERT INTO memories_fts(rowid, memory, category, fact_key)
                VALUES (new.id, COALESCE(new.memory, ''), COALESCE(new.category, ''), COALESCE(new.fact_key, ''));
            END;
            CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                INSERT INTO memories_fts(memories_fts, rowid, memory, category, fact_key)
                VALUES ('delete', old.id, COALESCE(old.memory, ''), COALESCE(old.category, ''), COALESCE(old.fact_key, ''));
            END;
            CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                INSERT INTO memories_fts(memories_fts, rowid, memory, category, fact_key)
                VALUES ('delete', old.id, COALESCE(old.memory, ''), COALESCE(old.category, ''), COALESCE(old.fact_key, ''));
                INSERT INTO memories_fts(rowid, memory, category, fact_key)
                VALUES (new.id, COALESCE(new.memory, ''), COALESCE(new.category, ''), COALESCE(new.fact_key, ''));
            END;
            """)
            if not already_exists:
                self.conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild');")
            self.conn.commit()
            self._fts_available = True
        except sqlite3.OperationalError:
            self._fts_available = False

    def _migrate_schema(self):
        self.cursor.execute("PRAGMA table_info(characters)")
        char_cols = {row[1] for row in self.cursor.fetchall()}
        char_additions = (
            ("thread_id", "TEXT"),
            ("dialogue_examples", "TEXT DEFAULT ''"),
            ("honorific_policy", "TEXT DEFAULT 'auto'"),
            ("is_official", "INTEGER DEFAULT 0"),
        )
        changed = False
        for col, col_def in char_additions:
            if col not in char_cols:
                self.cursor.execute(f"ALTER TABLE characters ADD COLUMN {col} {col_def}")
                changed = True
        if changed:
            self.conn.commit()

        self.cursor.execute("PRAGMA table_info(alarms)")
        alarm_columns = {row[1] for row in self.cursor.fetchall()}
        if alarm_columns and "repeat_seconds" not in alarm_columns:
            self.cursor.execute("ALTER TABLE alarms ADD COLUMN repeat_seconds INTEGER DEFAULT 0")
            self.conn.commit()

        self.cursor.execute("PRAGMA table_info(memories)")
        mem_cols = {row[1] for row in self.cursor.fetchall()}
        if mem_cols:
            mem_additions = (
                ("category", "TEXT DEFAULT 'general'"),
                ("created_at", "TEXT DEFAULT ''"),
                ("importance", "INTEGER DEFAULT 2"),
                ("access_count", "INTEGER DEFAULT 0"),
                ("last_accessed_at", "TEXT DEFAULT ''"),
                ("superseded_by", "INTEGER"),
                ("fact_key", "TEXT DEFAULT ''"),
                ("embedding", "BLOB"),
            )
            mem_changed = False
            for col, col_def in mem_additions:
                if col not in mem_cols:
                    self.cursor.execute(f"ALTER TABLE memories ADD COLUMN {col} {col_def}")
                    mem_changed = True
            if mem_changed:
                self.conn.commit()
            self.cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_active_fact ON memories(user_id, character_id, superseded_by, fact_key)"
            )
            self.conn.commit()

        self.cursor.execute("PRAGMA table_info(conversations)")
        conv_cols = {row[1] for row in self.cursor.fetchall()}
        if conv_cols:
            conv_changed = False
            for col, col_def in (
                ("is_summarized", "INTEGER DEFAULT 0"),
                ("guild_id", "INTEGER"),
                ("channel_id", "INTEGER"),
            ):
                if col not in conv_cols:
                    self.cursor.execute(f"ALTER TABLE conversations ADD COLUMN {col} {col_def}")
                    conv_changed = True
            if conv_changed:
                self.conn.commit()
            self.cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_conversations_active ON conversations(user_id, character_id, is_summarized, id)"
            )
            self.conn.commit()

        self._setup_fts5()

        current_ver = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if current_ver < SCHEMA_VERSION:
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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

    def cancel_alarm_by_id(self, user_id: int, alarm_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM alarms WHERE id = ? AND user_id = ?",
                (alarm_id, user_id),
            )
            return cur.rowcount > 0

    # --- 캐릭터 ---
    def create_character(
        self,
        owner_id,
        name,
        description="",
        personality="",
        speech="",
        world="",
        avatar="",
        is_public=0,
        dialogue_examples="",
        honorific_policy="auto",
        is_official=0,
    ):
        self.cursor.execute(
            "INSERT INTO characters(owner_id, name, description, personality, speech, world, avatar, is_public, dialogue_examples, honorific_policy, is_official) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                owner_id,
                name,
                description,
                personality,
                speech,
                world,
                avatar,
                is_public,
                dialogue_examples,
                honorific_policy,
                is_official,
            ),
        )
        self.conn.commit()
        return self.cursor.lastrowid

    def ensure_official_fleta_character(self):
        row = self.cursor.execute(
            "SELECT * FROM characters WHERE is_official = 1 ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if row:
            return row
        existing = self.cursor.execute(
            "SELECT * FROM characters WHERE owner_id = 0 AND name = ? COLLATE NOCASE LIMIT 1",
            (_OFFICIAL_FLETA_DEFAULTS["name"],),
        ).fetchone()
        if existing:
            with self.conn:
                self.conn.execute("UPDATE characters SET is_official = 1 WHERE id = ?", (existing["id"],))
            return self.get_character(existing["id"])
        cid = self.create_character(
            owner_id=0,
            name=_OFFICIAL_FLETA_DEFAULTS["name"],
            description=_OFFICIAL_FLETA_DEFAULTS["description"],
            personality=_OFFICIAL_FLETA_DEFAULTS["personality"],
            speech=_OFFICIAL_FLETA_DEFAULTS["speech"],
            world=_OFFICIAL_FLETA_DEFAULTS["world"],
            avatar="",
            is_public=1,
            dialogue_examples=_OFFICIAL_FLETA_DEFAULTS["dialogue_examples"],
            honorific_policy=_OFFICIAL_FLETA_DEFAULTS["honorific_policy"],
            is_official=1,
        )
        return self.get_character(cid)

    def get_official_fleta_character(self):
        row = self.cursor.execute(
            "SELECT * FROM characters WHERE is_official = 1 ORDER BY id ASC LIMIT 1"
        ).fetchone()
        return row or self.ensure_official_fleta_character()

    def get_user_characters(self, owner_id):
        self.cursor.execute("SELECT * FROM characters WHERE owner_id = ? ORDER BY id DESC", (owner_id,))
        return self.cursor.fetchall()

    def get_public_characters(self, limit: int = 100):
        self.cursor.execute(
            "SELECT * FROM characters WHERE is_public = 1 ORDER BY is_official DESC, id DESC LIMIT ?",
            (limit,),
        )
        return self.cursor.fetchall()

    def get_public_characters_with_threads(self):
        self.cursor.execute("SELECT id FROM characters WHERE is_public = 1 AND thread_id IS NOT NULL")
        return self.cursor.fetchall()

    def search_public_characters(self, query, limit: int = 100):
        query = f"%{query}%"
        self.cursor.execute(
            "SELECT * FROM characters WHERE is_public = 1 AND (name LIKE ? OR description LIKE ? OR personality LIKE ? OR speech LIKE ? OR world LIKE ?) ORDER BY is_official DESC, id DESC LIMIT ?",
            (query, query, query, query, query, limit),
        )
        return self.cursor.fetchall()

    def get_character_by_name(self, owner_id, name):
        self.cursor.execute("SELECT * FROM characters WHERE owner_id = ? AND name = ? COLLATE NOCASE", (owner_id, name))
        return self.cursor.fetchone()

    def get_public_character_by_name(self, name):
        self.cursor.execute(
            "SELECT * FROM characters WHERE is_public = 1 AND name = ? COLLATE NOCASE ORDER BY is_official DESC, id DESC",
            (name,),
        )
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
            self.conn.execute("DELETE FROM user_preferences WHERE character_id = ?", (character["id"],))
            self.conn.execute("DELETE FROM agent_tasks WHERE character_id = ?", (character["id"],))
            self.conn.execute("UPDATE users SET selected_character = NULL WHERE selected_character = ?", (character["id"],))
        return True

    def update_character(self, owner_id: int, character_id: int, **fields) -> bool:
        allowed = {
            "name", "description", "personality", "speech", "world",
            "avatar", "is_public", "dialogue_examples", "honorific_policy",
        }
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

    def set_selected_character(self, user_id, character_id):
        self.cursor.execute(
            "INSERT INTO users(discord_id, selected_character) VALUES(?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET selected_character = excluded.selected_character",
            (user_id, character_id),
        )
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

    # --- 설정 (길드별 격리 지원) ---
    def get_chat_trigger_enabled(self, guild_id: int) -> bool:
        return self.get_setting(f"chat_trigger_enabled:{guild_id}", "true") == "true"

    def set_chat_trigger_enabled(self, guild_id: int, enabled: bool) -> None:
        self.set_setting(f"chat_trigger_enabled:{guild_id}", "true" if enabled else "false")

    def get_chat_log_channel_id(self, guild_id: int | None) -> str:
        if guild_id is None:
            return ""
        return self.get_setting(f"chat_log_channel_id:{guild_id}", "") or ""

    def get_legacy_chat_log_channel_id(self) -> str:
        return self.get_setting("chat_log_channel_id", "") or ""

    def set_chat_log_channel_id(self, guild_id: int, channel_id: str) -> None:
        self.set_setting(f"chat_log_channel_id:{guild_id}", str(channel_id or ""))

    def get_public_character_channel_id(self, guild_id: int | None = None) -> str:
        if guild_id is not None:
            scoped = self.get_setting(f"public_character_channel_id:{guild_id}", "")
            if scoped:
                return scoped
            from config import DISCORD_GUILD_ID
            if DISCORD_GUILD_ID and guild_id != DISCORD_GUILD_ID:
                return ""
        return self.get_setting("public_character_channel_id", "") or ""

    def set_public_character_channel_id(self, guild_id: int | None, channel_id: str) -> None:
        if guild_id is not None:
            self.set_setting(f"public_character_channel_id:{guild_id}", str(channel_id or ""))
        else:
            self.set_setting("public_character_channel_id", str(channel_id or ""))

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

    def get_voice_afk_config(self, guild_id: int) -> dict | None:
        import json

        raw = self.get_setting(f"voice_afk:{int(guild_id)}")
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict) or not data.get("channel_id"):
            return None
        return data

    def set_voice_afk_config(self, guild_id: int, config: dict) -> None:
        import json

        payload = {
            "channel_id": int(config["channel_id"]),
            "auto_leave_empty": bool(config.get("auto_leave_empty", False)),
            "self_mute": bool(config.get("self_mute", True)),
            "self_deaf": bool(config.get("self_deaf", True)),
            "requested_by": int(config["requested_by"]) if config.get("requested_by") else None,
        }
        self.set_setting(f"voice_afk:{int(guild_id)}", json.dumps(payload, ensure_ascii=False))

    def clear_voice_afk_config(self, guild_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM settings WHERE key = ?", (f"voice_afk:{int(guild_id)}",))

    def list_voice_afk_configs(self) -> list[tuple[int, dict]]:
        import json

        self.cursor.execute("SELECT key, value FROM settings WHERE key LIKE 'voice_afk:%'")
        results: list[tuple[int, dict]] = []
        for row in self.cursor.fetchall():
            key = str(row["key"] or "")
            try:
                guild_id = int(key.split(":", 1)[1])
                data = json.loads(row["value"])
            except (IndexError, TypeError, ValueError):
                continue
            if isinstance(data, dict) and data.get("channel_id"):
                results.append((guild_id, data))
        return results

    # --- 대화 (비파괴 아카이빙) ---
    def add_conversation(self, user_id, character_id, role, content, guild_id=None, channel_id=None):
        self.cursor.execute(
            "INSERT INTO conversations(user_id, character_id, role, content, is_summarized, guild_id, channel_id) "
            "VALUES (?, ?, ?, ?, 0, ?, ?)",
            (user_id, character_id, role, content, guild_id, channel_id),
        )
        self.conn.commit()

    def get_conversation(self, user_id, character_id, limit=12, include_archived: bool = False):
        if include_archived:
            self.cursor.execute(
                "SELECT role, content, timestamp FROM conversations WHERE user_id = ? AND character_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, character_id, limit),
            )
        else:
            self.cursor.execute(
                "SELECT role, content, timestamp FROM conversations "
                "WHERE user_id = ? AND character_id = ? AND COALESCE(is_summarized, 0) = 0 ORDER BY id DESC LIMIT ?",
                (user_id, character_id, limit),
            )
        return list(reversed(self.cursor.fetchall()))

    def count_conversations(self, user_id, character_id, include_archived: bool = False):
        if include_archived:
            self.cursor.execute(
                "SELECT COUNT(*) AS c FROM conversations WHERE user_id = ? AND character_id = ?",
                (user_id, character_id),
            )
        else:
            self.cursor.execute(
                "SELECT COUNT(*) AS c FROM conversations WHERE user_id = ? AND character_id = ? AND COALESCE(is_summarized, 0) = 0",
                (user_id, character_id),
            )
        return self.cursor.fetchone()["c"]

    def get_conversations_for_summary(self, user_id, character_id, keep_recent, limit=12):
        total = self.count_conversations(user_id, character_id, include_archived=False)
        older_count = total - keep_recent
        if older_count <= 0:
            return []
        self.cursor.execute(
            "SELECT id, role, content FROM conversations "
            "WHERE user_id = ? AND character_id = ? AND COALESCE(is_summarized, 0) = 0 ORDER BY id ASC LIMIT ?",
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
        """요약을 저장하고, 원문을 삭제하는 대신 is_summarized = 1로 비파괴 아카이빙한다."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO summaries(user_id, character_id, summary) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id, character_id) DO UPDATE SET summary = excluded.summary",
                (user_id, character_id, summary),
            )
            self.conn.execute(
                "UPDATE conversations SET is_summarized = 1 WHERE user_id = ? AND character_id = ? AND id <= ?",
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

    def export_conversations(self, user_id: int | None = None, limit: int = 5000):
        if user_id is not None:
            self.cursor.execute(
                "SELECT id, user_id, character_id, role, content, timestamp, COALESCE(is_summarized, 0) AS is_summarized "
                "FROM conversations WHERE user_id = ? ORDER BY id ASC LIMIT ?",
                (user_id, limit),
            )
        else:
            self.cursor.execute(
                "SELECT id, user_id, character_id, role, content, timestamp, COALESCE(is_summarized, 0) AS is_summarized "
                "FROM conversations ORDER BY id ASC LIMIT ?",
                (limit,),
            )
        return self.cursor.fetchall()

    # --- 장기 기억 (하이브리드 검색 & 충돌 대체 & 중요도 보존) ---
    def add_memory(
        self,
        user_id,
        character_id,
        memory,
        category="general",
        importance: int | None = None,
        fact_key: str = "",
        embedding: bytes | None = None,
        supersede_same_fact_key: bool = False,
    ):
        if importance is None:
            importance = {"explicit": 4, "profile": 3, "preference": 2}.get(category, 2)
        importance = max(1, min(5, int(importance)))
        fact_key = (fact_key or "")[:64]

        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO memories(user_id, character_id, memory, category, created_at, importance, fact_key, embedding) "
                "VALUES (?, ?, ?, ?, datetime('now'), ?, ?, ?)",
                (user_id, character_id, memory, category, importance, fact_key, embedding),
            )
            row_id = cur.lastrowid

            if supersede_same_fact_key and fact_key:
                self.conn.execute(
                    "UPDATE memories SET superseded_by = ? "
                    "WHERE user_id = ? AND character_id = ? AND fact_key = ? AND id != ? AND superseded_by IS NULL",
                    (row_id, user_id, character_id, fact_key, row_id),
                )

            # 상한 초과 시 1) 이미 대체된(superseded) 오래된 기억 먼저 정리 -> 2) 중요도 낮은 오래된 활성 기억 정리
            total_row = self.conn.execute(
                "SELECT COUNT(*) AS c FROM memories WHERE user_id = ? AND character_id = ?",
                (user_id, character_id),
            ).fetchone()
            total = total_row["c"] if total_row else 0
            overflow = total - MAX_MEMORY_ITEMS
            if overflow > 0:
                to_prune = self.conn.execute(
                    "SELECT id FROM memories WHERE user_id = ? AND character_id = ? AND id != ? "
                    "ORDER BY (CASE WHEN superseded_by IS NOT NULL THEN 0 ELSE 1 END) ASC, "
                    "COALESCE(importance, 2) ASC, id ASC LIMIT ?",
                    (user_id, character_id, row_id, overflow),
                ).fetchall()
                if to_prune:
                    self.conn.executemany(
                        "DELETE FROM memories WHERE id = ?",
                        [(r["id"],) for r in to_prune],
                    )
        return row_id

    def get_memories(self, user_id, character_id, limit=None):
        if limit is None:
            limit = MAX_MEMORY_ITEMS
        self.cursor.execute(
            "SELECT memory FROM memories WHERE user_id = ? AND character_id = ? AND superseded_by IS NULL ORDER BY id DESC LIMIT ?",
            (user_id, character_id, limit),
        )
        return self.cursor.fetchall()

    def get_memories_detailed(self, user_id, character_id, limit=None, include_superseded: bool = False):
        if limit is None:
            limit = MAX_MEMORY_ITEMS
        if include_superseded:
            self.cursor.execute(
                "SELECT id, memory, category, created_at, COALESCE(importance, 2) AS importance, "
                "COALESCE(fact_key, '') AS fact_key, COALESCE(access_count, 0) AS access_count, "
                "COALESCE(last_accessed_at, '') AS last_accessed_at, superseded_by, embedding "
                "FROM memories WHERE user_id = ? AND character_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, character_id, limit),
            )
        else:
            self.cursor.execute(
                "SELECT id, memory, category, created_at, COALESCE(importance, 2) AS importance, "
                "COALESCE(fact_key, '') AS fact_key, COALESCE(access_count, 0) AS access_count, "
                "COALESCE(last_accessed_at, '') AS last_accessed_at, superseded_by, embedding "
                "FROM memories WHERE user_id = ? AND character_id = ? AND superseded_by IS NULL ORDER BY id DESC LIMIT ?",
                (user_id, character_id, limit),
            )
        return self.cursor.fetchall()

    def search_memories_fts(self, user_id: int, character_id: int, fts_query: str, limit: int = 25):
        if not self._fts_available or not fts_query:
            return []
        try:
            self.cursor.execute(
                "SELECT m.id, m.memory, m.category, m.created_at, COALESCE(m.importance, 2) AS importance, "
                "COALESCE(m.fact_key, '') AS fact_key, COALESCE(m.access_count, 0) AS access_count, "
                "COALESCE(m.last_accessed_at, '') AS last_accessed_at, m.embedding, bm25(memories_fts) AS bm25_score "
                "FROM memories_fts f "
                "JOIN memories m ON m.id = f.rowid "
                "WHERE memories_fts MATCH ? AND m.user_id = ? AND m.character_id = ? AND m.superseded_by IS NULL "
                "ORDER BY bm25_score ASC LIMIT ?",
                (fts_query, user_id, character_id, limit),
            )
            return self.cursor.fetchall()
        except sqlite3.OperationalError:
            return []

    def record_memory_access(self, memory_ids: list[int]) -> None:
        ids = [int(mid) for mid in memory_ids if mid]
        if not ids:
            return
        with self.conn:
            self.conn.executemany(
                "UPDATE memories SET access_count = COALESCE(access_count, 0) + 1, "
                "last_accessed_at = datetime('now') WHERE id = ?",
                [(mid,) for mid in ids],
            )

    def update_memory_embedding(self, memory_id: int, embedding: bytes) -> None:
        with self.conn:
            self.conn.execute("UPDATE memories SET embedding = ? WHERE id = ?", (embedding, memory_id))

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

    # --- 트레이싱 / 피드백 / 선호 학습 (Learning) ---
    def add_interaction_trace(
        self,
        user_id: int,
        character_id: int,
        *,
        guild_id: int | None = None,
        channel_id: int | None = None,
        provider: str = "",
        model: str = "",
        path_mode: str = "fast",
        tools_used: str = "[]",
        memory_ids: str = "[]",
        latency_ms: int = 0,
        prompt_chars: int = 0,
        response_chars: int = 0,
        grounded: int = 0,
        error: str = "",
        user_message: str = "",
        assistant_response: str = "",
    ) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO interaction_traces("
                "user_id, character_id, guild_id, channel_id, provider, model, path_mode, tools_used, memory_ids, "
                "latency_ms, prompt_chars, response_chars, grounded, error, user_message, assistant_response"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    character_id,
                    guild_id,
                    channel_id,
                    provider[:40],
                    model[:80],
                    path_mode[:20],
                    tools_used[:500],
                    memory_ids[:500],
                    int(latency_ms),
                    int(prompt_chars),
                    int(response_chars),
                    int(grounded),
                    error[:300],
                    (user_message or "")[:1500],
                    (assistant_response or "")[:2000],
                ),
            )
            return cur.lastrowid

    def get_interaction_trace(self, trace_id: int):
        self.cursor.execute("SELECT * FROM interaction_traces WHERE id = ?", (trace_id,))
        return self.cursor.fetchone()

    def get_recent_traces(self, user_id: int | None = None, character_id: int | None = None, limit: int = 20):
        if user_id is not None and character_id is not None:
            self.cursor.execute(
                "SELECT * FROM interaction_traces WHERE user_id = ? AND character_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, character_id, limit),
            )
        elif user_id is not None:
            self.cursor.execute(
                "SELECT * FROM interaction_traces WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            )
        else:
            self.cursor.execute("SELECT * FROM interaction_traces ORDER BY id DESC LIMIT ?", (limit,))
        return self.cursor.fetchall()

    def add_feedback_event(
        self,
        trace_id: int | None,
        user_id: int,
        character_id: int,
        rating: int,
        reason: str = "",
        correction_text: str = "",
    ) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO feedback_events(trace_id, user_id, character_id, rating, reason, correction_text) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (trace_id, user_id, character_id, int(rating), (reason or "")[:300], (correction_text or "")[:1000]),
            )
            return cur.lastrowid

    def get_feedback_stats(self, user_id: int | None = None) -> dict:
        if user_id is not None:
            rows = self.conn.execute(
                "SELECT rating, COUNT(*) AS cnt FROM feedback_events WHERE user_id = ? GROUP BY rating",
                (user_id,),
            ).fetchall()
            trace_count = self.conn.execute(
                "SELECT COUNT(*) AS c FROM interaction_traces WHERE user_id = ?",
                (user_id,),
            ).fetchone()["c"]
        else:
            rows = self.conn.execute(
                "SELECT rating, COUNT(*) AS cnt FROM feedback_events GROUP BY rating"
            ).fetchall()
            trace_count = self.conn.execute("SELECT COUNT(*) AS c FROM interaction_traces").fetchone()["c"]
        counts = {row["rating"]: row["cnt"] for row in rows}
        return {
            "positive": counts.get(1, 0),
            "negative": counts.get(-1, 0),
            "regenerate": counts.get(0, 0),
            "total_traces": trace_count,
        }

    def upsert_user_preference(
        self, user_id: int, character_id: int, pref_key: str, pref_value: str, confidence: float = 0.7
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO user_preferences(user_id, character_id, pref_key, pref_value, confidence, updated_at) "
                "VALUES (?, ?, ?, ?, ?, datetime('now')) "
                "ON CONFLICT(user_id, character_id, pref_key) DO UPDATE SET "
                "pref_value = excluded.pref_value, confidence = excluded.confidence, updated_at = datetime('now')",
                (user_id, character_id, pref_key[:64], pref_value[:300], float(confidence)),
            )

    def get_user_preferences(self, user_id: int, character_id: int):
        self.cursor.execute(
            "SELECT pref_key, pref_value, confidence, updated_at FROM user_preferences "
            "WHERE user_id = ? AND character_id = ? ORDER BY confidence DESC, updated_at DESC",
            (user_id, character_id),
        )
        return self.cursor.fetchall()

    def export_sft_dpo_records(self, limit: int = 2000):
        self.cursor.execute(
            "SELECT t.id AS trace_id, t.user_id, t.character_id, t.provider, t.model, t.path_mode, "
            "t.user_message, t.assistant_response, f.rating, f.reason, f.correction_text, t.created_at "
            "FROM interaction_traces t "
            "LEFT JOIN feedback_events f ON f.trace_id = t.id "
            "WHERE t.user_message != '' AND t.assistant_response != '' "
            "ORDER BY t.id DESC LIMIT ?",
            (limit,),
        )
        return self.cursor.fetchall()

    # --- 자율 작업 태스크 ---
    def add_agent_task(
        self,
        user_id: int,
        channel_id: int,
        title: str,
        goal: str,
        next_run_at: float,
        repeat_seconds: int = 86400,
        guild_id: int | None = None,
        character_id: int = 0,
    ) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO agent_tasks(user_id, channel_id, guild_id, character_id, title, goal, repeat_seconds, next_run_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')",
                (user_id, channel_id, guild_id, character_id, title[:100], goal[:500], int(repeat_seconds), float(next_run_at)),
            )
            return cur.lastrowid

    def get_due_agent_tasks(self, now: float):
        self.cursor.execute(
            "SELECT * FROM agent_tasks WHERE status = 'active' AND next_run_at <= ? ORDER BY next_run_at ASC",
            (now,),
        )
        return self.cursor.fetchall()

    def get_user_agent_tasks(self, user_id: int, channel_id: int | None = None):
        if channel_id is not None:
            self.cursor.execute(
                "SELECT * FROM agent_tasks WHERE user_id = ? AND channel_id = ? AND status = 'active' ORDER BY next_run_at ASC",
                (user_id, channel_id),
            )
        else:
            self.cursor.execute(
                "SELECT * FROM agent_tasks WHERE user_id = ? AND status = 'active' ORDER BY next_run_at ASC",
                (user_id,),
            )
        return self.cursor.fetchall()

    def update_agent_task_run(self, task_id: int, next_run_at: float | None, last_result: str, status: str = "active") -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE agent_tasks SET next_run_at = COALESCE(?, next_run_at), last_result = ?, "
                "run_count = COALESCE(run_count, 0) + 1, status = ? WHERE id = ?",
                (next_run_at, (last_result or "")[:1000], status, task_id),
            )

    def cancel_agent_task(self, user_id: int, task_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE agent_tasks SET status = 'cancelled' WHERE id = ? AND user_id = ? AND status = 'active'",
                (task_id, user_id),
            )
            return cur.rowcount > 0

    # --- 백업 및 연결 정리 ---
    def backup_database(self, backup_dir: Path | None = None, keep: int = 3) -> Path | None:
        if not DATABASE_PATH.exists():
            return None
        target_dir = backup_dir or (DATABASE_PATH.parent / "backups")
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        backup_path = target_dir / f"bot_{stamp}.db"
        dst = sqlite3.connect(backup_path, timeout=10.0)
        try:
            with dst:
                self.conn.backup(dst)
        finally:
            dst.close()
        backups = sorted(target_dir.glob("bot_*.db"))
        for old in backups[:-keep] if len(backups) > keep else []:
            try:
                old.unlink()
            except OSError:
                pass
        return backup_path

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
            with self._conn_lock:
                self._connections.discard(connection)
            try:
                connection.close()
            except Exception:
                pass
            self._local.connection = None

    def close_all_connections(self):
        self.close_thread_connection()
        with self._conn_lock:
            conns = list(self._connections)
            self._connections.clear()
        for connection in conns:
            try:
                connection.close()
            except Exception:
                pass


class _LazyDBProxy:
    """모듈 임포트만으로 DB 파일이 즉시 생성되는 부작용을 막는 지연 싱글턴 프록시."""

    def __init__(self):
        self._instance: Database | None = None
        self._lock = threading.Lock()

    def _get_instance(self) -> Database:
        if self._instance is None:
            with self._lock:
                if self._instance is None:
                    self._instance = Database()
        return self._instance

    def __getattr__(self, name: str):
        return getattr(self._get_instance(), name)


db = _LazyDBProxy()
