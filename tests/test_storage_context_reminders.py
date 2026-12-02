import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from secretary.config import MAX_CONTEXT_TOKENS, MAX_REPLY_TOKENS
from secretary.context import build_messages, estimate_tokens, relevant_memories
from secretary.memory import forget_intent, is_topic_change, parse_remember_request
from secretary.reminders import local_timezone, parse_reminder
from secretary.storage import Storage


class StorageContextReminderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "bot.sqlite3"
        self.storage = Storage(self.db_path)
        self.storage.initialize()

    def tearDown(self):
        self.temp.cleanup()

    def test_migration_keeps_existing_profile_and_history(self):
        legacy_path = Path(self.temp.name) / "legacy.sqlite3"
        conn = sqlite3.connect(legacy_path)
        conn.execute("""
            CREATE TABLE profiles (
                user_id INTEGER PRIMARY KEY,
                display_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'Обычный собеседник',
                style TEXT NOT NULL DEFAULT 'Дружелюбный',
                updated_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "INSERT INTO profiles VALUES (?, ?, ?, ?, ?)",
            (123, "Тестовый профиль", "Секретарь", "Деловой", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO history(user_id,role,content,created_at) VALUES (?,?,?,?)",
            (123, "user", "тестовая история", "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()
        conn.close()

        migrated = Storage(legacy_path)
        migrated.initialize()
        self.assertEqual(migrated.get_profile(123)["display_name"], "Тестовый профиль")
        self.assertEqual(migrated.get_profile(123)["tone"], "тёплый")
        self.assertEqual(migrated.get_history(123), [
            {"role": "user", "content": "тестовая история"}
        ])
        self.assertEqual(len(migrated.list_memories(123)), 0)

    def test_user_isolation_and_restart_persistence(self):
        self.storage.add_history_pair(10, "первое", "ответ")
        self.storage.add_history_pair(20, "другое", "ответ")
        self.storage.add_memory(10, "Моя кошка — Маруся")
        self.storage.add_memory(20, "Моя кошка — Буся")

        reopened = Storage(self.db_path)
        self.assertEqual(reopened.get_history(10)[0]["content"], "первое")
        self.assertEqual(reopened.list_memories(10)[0]["content"], "Моя кошка — Маруся")
        self.assertEqual(reopened.list_memories(20)[0]["content"], "Моя кошка — Буся")
        self.assertEqual(reopened.get_history(20)[0]["content"], "другое")

    def test_memory_crud_and_removed_memory_never_enters_context(self):
        memory_id = self.storage.add_memory(10, "Моя кошка — Маруся")
        self.assertEqual(
            relevant_memories(self.storage.list_memories(10), "Как зовут мою кошку?"),
            ["Моя кошка — Маруся"],
        )
        before = build_messages(
            [], "Как зовут мою кошку?", "system",
            memories=relevant_memories(self.storage.list_memories(10), "Как зовут мою кошку?"),
        )
        self.assertIn("Маруся", before[0]["content"])
        original_memory = self.storage.list_memories(10)[0]
        old_reference = {str(memory_id): original_memory["updated_at"]}
        self.storage.add_history_pair(
            10, "Вопрос о кошке", "Ваша кошка — Маруся.", old_reference
        )

        self.assertTrue(self.storage.update_memory(10, memory_id, "Моя кошка — Буся"))
        updated_memory = self.storage.list_memories(10)[0]
        self.assertEqual(updated_memory["content"], "Моя кошка — Буся")
        self.assertEqual(
            self.storage.get_history(10, allowed_memory_refs={
                str(memory_id): updated_memory["updated_at"]
            }),
            [],
        )
        self.assertTrue(self.storage.delete_memory(10, memory_id))
        after_memories = self.storage.list_memories(10)
        allowed_refs = {
            str(item["id"]): item["updated_at"] for item in after_memories
        }
        history = self.storage.get_history(10, allowed_memory_refs=allowed_refs)
        after = build_messages(
            history, "Как зовут мою кошку?", "system",
            memories=relevant_memories(after_memories, "Как зовут мою кошку?"),
        )
        self.assertNotIn("Маруся", after[0]["content"])
        self.assertNotIn("Буся", after[0]["content"])
        self.assertNotIn("Маруся", str(after[1:]))
        self.assertEqual(self.storage.list_memories(10), [])

    def test_forget_all_keeps_history_as_a_separate_data_type(self):
        self.storage.save_profile(10, "Имя", "Секретарь", "Краткий")
        self.storage.add_memory(10, "важное")
        self.storage.add_history_pair(10, "история", "ответ")
        self.storage.forget_all(10)
        self.assertEqual(self.storage.list_memories(10), [])
        self.assertEqual(self.storage.get_profile(10)["display_name"], "")
        self.assertEqual(self.storage.get_history(10)[0]["content"], "история")

    def test_stats_count_messages_requests_errors_and_optional_tokens(self):
        self.storage.record_user_message(10)
        self.storage.record_model_call(10, 1250, True, 20, 5)
        self.storage.record_model_call(10, 750, False)
        stats = self.storage.get_stats(10)
        self.assertEqual(stats["messages"], 1)
        self.assertEqual(stats["requests"], 2)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["tokens"], 25)
        self.assertAlmostEqual(stats["average_seconds"], 1.0)
        self.assertEqual(self.storage.get_stats(20)["requests"], 0)

    def test_context_budget_caps_system_history_and_current_message(self):
        messages = build_messages(
            [{"role": "user", "content": "старый контекст " * 5000}],
            "очень длинный вопрос " * 5000,
            "инструкция " * 5000,
            memories=["факт " * 1000],
        )
        measured = sum(estimate_tokens(item["content"]) + 4 for item in messages)
        self.assertLessEqual(measured + MAX_REPLY_TOKENS, MAX_CONTEXT_TOKENS)
        self.assertEqual(messages[-1]["role"], "user")

    def test_natural_memory_forget_and_topic_phrases(self):
        self.assertEqual(parse_remember_request("Запомни, что я люблю чай"), "я люблю чай")
        self.assertEqual(forget_intent("Хочу забыть этот разговор"), "history")
        self.assertEqual(forget_intent("Удали то, что ты обо мне знаешь"), "all")
        self.assertTrue(is_topic_change("Не хочу об этом говорить"))
        self.assertTrue(is_topic_change("Давай сменим тему"))

    def test_natural_reminder_formats(self):
        zone = local_timezone()
        now = datetime(2026, 12, 1, 10, 0, tzinfo=zone)
        relative = parse_reminder("напомни мне через 15 минут проверить чай", now)
        self.assertEqual(relative[0], "проверить чай")
        self.assertEqual(relative[1], now + timedelta(minutes=15))

        tomorrow = parse_reminder("напомни завтра в 09:30 позвонить врачу", now)
        self.assertEqual(tomorrow[0], "позвонить врачу")
        self.assertEqual(tomorrow[1].day, 2)

        weekday = parse_reminder("напомни в пятницу в 17:00 проверить проект", now)
        self.assertEqual(weekday[0], "проверить проект")
        self.assertEqual(weekday[1].weekday(), 4)

        evening = parse_reminder("напомни завтра вечером купить хлеб", now)
        self.assertEqual(evening[0], "купить хлеб")
        self.assertEqual(evening[1].hour, 19)
        self.assertIsNone(parse_reminder("напомни 99.99.2026 в 99:99 сделать дело", now))

    def test_reminders_persist_claim_complete_and_are_user_scoped(self):
        now = datetime.now(timezone.utc)
        due_id = self.storage.add_reminder(10, 100, "проверить чай", now - timedelta(seconds=1))
        self.storage.add_reminder(20, 200, "чужое", now - timedelta(seconds=1))
        self.assertEqual(len(self.storage.list_reminders(10)), 1)
        claimed = self.storage.claim_due_reminders(now)
        self.assertEqual({item["id"] for item in claimed}, {due_id, due_id + 1})
        for item in claimed:
            self.storage.complete_reminder(item["id"])
        self.assertEqual(self.storage.list_reminders(10), [])
        self.assertEqual(self.storage.list_reminders(20), [])


if __name__ == "__main__":
    unittest.main()
