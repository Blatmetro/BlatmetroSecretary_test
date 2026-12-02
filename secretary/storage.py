from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3


class Storage:
    """SQLite repository for user-scoped bot data."""

    def __init__(self, database_path):
        self.path = Path(database_path)

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA secure_delete=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS profiles (
                    user_id INTEGER PRIMARY KEY,
                    display_name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'Обычный собеседник',
                    style TEXT NOT NULL DEFAULT 'Дружелюбный',
                    updated_at TEXT NOT NULL
                )
            """)
            profile_columns = {row["name"] for row in conn.execute("PRAGMA table_info(profiles)")}
            additions = {
                "tone": "TEXT NOT NULL DEFAULT 'тёплый'",
                "verbosity": "TEXT NOT NULL DEFAULT 'кратко'",
                "formality": "TEXT NOT NULL DEFAULT 'нейтрально'",
                "custom_prompt": "TEXT NOT NULL DEFAULT ''",
            }
            for name, definition in additions.items():
                if name not in profile_columns:
                    conn.execute(f"ALTER TABLE profiles ADD COLUMN {name} {definition}")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    memory_refs TEXT NOT NULL DEFAULT '[]'
                )
            """)
            history_columns = {row["name"] for row in conn.execute("PRAGMA table_info(history)")}
            if "memory_refs" not in history_columns:
                conn.execute("ALTER TABLE history ADD COLUMN memory_refs TEXT NOT NULL DEFAULT '[]'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_history_user_id_id ON history(user_id, id)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_user_id_id ON memories(user_id, id)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending', 'sending', 'sent', 'failed', 'deleted')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    retry_at TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, due_at, retry_at)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS usage_stats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    success INTEGER NOT NULL,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_user_id ON usage_stats(user_id, id)")
            conn.execute("PRAGMA user_version = 1")

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def get_profile(self, user_id):
        defaults = {
            "display_name": "", "role": "Обычный собеседник",
            "style": "Дружелюбный", "tone": "тёплый",
            "verbosity": "кратко", "formality": "нейтрально",
            "custom_prompt": "",
        }
        with self.connect() as conn:
            row = conn.execute(
                "SELECT display_name, role, style, tone, verbosity, formality, custom_prompt "
                "FROM profiles WHERE user_id=?", (int(user_id),)
            ).fetchone()
        if row:
            defaults.update(dict(row))
        return defaults

    def save_profile(self, user_id, display_name, role, style):
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO profiles(user_id, display_name, role, style, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    display_name=excluded.display_name, role=excluded.role,
                    style=excluded.style, updated_at=excluded.updated_at
            """, (int(user_id), display_name, role, style, self._now()))

    def save_personality(self, user_id, tone, verbosity, formality, custom_prompt):
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO profiles(user_id, updated_at, tone, verbosity, formality, custom_prompt)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    tone=excluded.tone, verbosity=excluded.verbosity,
                    formality=excluded.formality, custom_prompt=excluded.custom_prompt,
                    updated_at=excluded.updated_at
            """, (int(user_id), self._now(), tone, verbosity, formality, custom_prompt[:1000]))

    def reset_profile(self, user_id):
        with self.connect() as conn:
            conn.execute("DELETE FROM profiles WHERE user_id=?", (int(user_id),))

    def get_history(self, user_id, limit=8, allowed_memory_refs=None):
        with self.connect() as conn:
            rows = conn.execute("""
                SELECT role, content, memory_refs FROM (
                    SELECT id, role, content, memory_refs FROM history
                    WHERE user_id=? ORDER BY id DESC LIMIT 40
                ) ORDER BY id ASC
            """, (int(user_id),)).fetchall()
        allowed = None if allowed_memory_refs is None else {
            str(key): str(value) for key, value in allowed_memory_refs.items()
        }
        messages = []
        for row in rows:
            try:
                references = json.loads(row["memory_refs"] or "[]")
            except (TypeError, ValueError, json.JSONDecodeError):
                references = []
            if allowed is not None:
                if isinstance(references, dict):
                    if any(allowed.get(str(key)) != str(value) for key, value in references.items()):
                        continue
                elif any(str(memory_id) not in allowed for memory_id in references):
                    continue
            messages.append({"role": row["role"], "content": row["content"]})
        return messages[-max(0, int(limit)):] if limit else []

    def add_history_pair(self, user_id, user_text, answer, memory_refs=None):
        now = self._now()
        if isinstance(memory_refs, dict):
            refs = json.dumps(
                {str(key): str(value) for key, value in memory_refs.items()},
                sort_keys=True,
            )
        else:
            refs = json.dumps(sorted({int(item) for item in (memory_refs or [])}))
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "INSERT INTO history(user_id, role, content, created_at, memory_refs) "
                "VALUES (?, ?, ?, ?, ?)",
                [(int(user_id), "user", user_text, now, refs),
                 (int(user_id), "assistant", answer, now, refs)],
            )
            conn.execute("""
                DELETE FROM history WHERE user_id=? AND id NOT IN (
                    SELECT id FROM history WHERE user_id=? ORDER BY id DESC LIMIT 40
                )
            """, (int(user_id), int(user_id)))

    def clear_history(self, user_id):
        with self.connect() as conn:
            cursor = conn.execute("DELETE FROM history WHERE user_id=?", (int(user_id),))
            return cursor.rowcount

    def add_memory(self, user_id, content):
        content = content.strip()
        if not content:
            raise ValueError("Воспоминание не может быть пустым.")
        now = self._now()
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO memories(user_id, content, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (int(user_id), content[:1000], now, now),
            )
            return cursor.lastrowid

    def list_memories(self, user_id):
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, content, created_at, updated_at FROM memories "
                "WHERE user_id=? ORDER BY id", (int(user_id),)
            ).fetchall()
        return [dict(row) for row in rows]

    def update_memory(self, user_id, memory_id, content):
        content = content.strip()
        if not content:
            raise ValueError("Воспоминание не может быть пустым.")
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE memories SET content=?, updated_at=? WHERE id=? AND user_id=?",
                (content[:1000], self._now(), int(memory_id), int(user_id)),
            )
            return cursor.rowcount == 1

    def delete_memory(self, user_id, memory_id):
        with self.connect() as conn:
            cursor = conn.execute(
                "DELETE FROM memories WHERE id=? AND user_id=?",
                (int(memory_id), int(user_id)),
            )
            return cursor.rowcount == 1

    def forget_all(self, user_id):
        """Remove durable memories and profile settings; keep conversation history separate."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            memories = conn.execute("DELETE FROM memories WHERE user_id=?", (int(user_id),)).rowcount
            conn.execute("DELETE FROM profiles WHERE user_id=?", (int(user_id),))
            return memories

    def add_reminder(self, user_id, chat_id, content, due_at):
        due = due_at.astimezone(timezone.utc).isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO reminders(user_id, chat_id, content, due_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (int(user_id), int(chat_id), content.strip()[:500], due, self._now()),
            )
            return cursor.lastrowid

    def list_reminders(self, user_id):
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, content, due_at, status FROM reminders "
                "WHERE user_id=? AND status IN ('pending', 'sending') ORDER BY due_at, id",
                (int(user_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_reminder(self, user_id, reminder_id):
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE reminders SET status='deleted' WHERE id=? AND user_id=? "
                "AND status IN ('pending', 'sending')",
                (int(reminder_id), int(user_id)),
            )
            return cursor.rowcount == 1

    def claim_due_reminders(self, now=None, limit=20):
        now_text = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("""
                SELECT id, user_id, chat_id, content, due_at FROM reminders
                WHERE status='pending' AND due_at<=? AND (retry_at IS NULL OR retry_at<=?)
                ORDER BY due_at, id LIMIT ?
            """, (now_text, now_text, int(limit))).fetchall()
            ids = [row["id"] for row in rows]
            for reminder_id in ids:
                conn.execute(
                    "UPDATE reminders SET status='sending', attempts=attempts+1 "
                    "WHERE id=? AND status='pending'", (reminder_id,)
                )
        return [dict(row) for row in rows]

    def complete_reminder(self, reminder_id):
        with self.connect() as conn:
            conn.execute(
                "UPDATE reminders SET status='sent', retry_at=NULL WHERE id=? AND status='sending'",
                (int(reminder_id),),
            )

    def retry_reminder(self, reminder_id):
        with self.connect() as conn:
            conn.execute("""
                UPDATE reminders SET
                    status=CASE WHEN attempts>=5 THEN 'failed' ELSE 'pending' END,
                    retry_at=CASE WHEN attempts>=5 THEN NULL
                        ELSE ? END
                WHERE id=? AND status='sending'
            """, ((datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(), int(reminder_id)))

    def recover_sending_reminders(self):
        with self.connect() as conn:
            conn.execute(
                "UPDATE reminders SET status='pending', retry_at=NULL WHERE status='sending'"
            )

    def record_user_message(self, user_id):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO user_messages(user_id, created_at) VALUES (?, ?)",
                (int(user_id), self._now()),
            )

    def record_model_call(self, user_id, duration_ms, success, prompt_tokens=None, completion_tokens=None):
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO usage_stats(
                    user_id, duration_ms, success, prompt_tokens, completion_tokens, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (int(user_id), max(0, int(duration_ms)), int(bool(success)),
                  prompt_tokens, completion_tokens, self._now()))

    def get_stats(self, user_id):
        with self.connect() as conn:
            messages = conn.execute(
                "SELECT COUNT(*) FROM user_messages WHERE user_id=?", (int(user_id),)
            ).fetchone()[0]
            row = conn.execute("""
                SELECT COUNT(*) AS requests,
                       COALESCE(AVG(duration_ms), 0) AS average_ms,
                       COALESCE(SUM(CASE WHEN success=0 THEN 1 ELSE 0 END), 0) AS errors,
                       SUM(CASE WHEN prompt_tokens IS NOT NULL OR completion_tokens IS NOT NULL
                                THEN COALESCE(prompt_tokens, 0) + COALESCE(completion_tokens, 0)
                                ELSE NULL END) AS tokens
                FROM usage_stats WHERE user_id=?
            """, (int(user_id),)).fetchone()
        return {
            "messages": messages, "requests": row["requests"],
            "average_seconds": row["average_ms"] / 1000,
            "errors": row["errors"], "tokens": row["tokens"],
        }
