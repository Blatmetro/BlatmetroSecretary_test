import asyncio
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
import requests
from types import SimpleNamespace

import bot
from secretary.storage import Storage


class FakeUser:
    id = 101


class FakeChat:
    id = 501

    async def send_action(self, action):
        return None


class FakeBot:
    def __init__(self):
        self.edits = []

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)
        return None

    async def send_message(self, **kwargs):
        return None

    async def get_file(self, file_id):
        return FakeTelegramFile()


class FakeApplication:
    def __init__(self):
        self.bot_data = {}
        self.bot = FakeBot()

    def create_task(self, coroutine, name=None):
        return asyncio.create_task(coroutine, name=name)


class FakeTelegramFile:
    async def download_to_drive(self, custom_path):
        Path(custom_path).write_bytes(b"fake audio")


class FakeMessage:
    def __init__(self):
        self.text = ""
        self.voice = None
        self.chat_id = 501
        self.message_id = 1
        self.chat = FakeChat()
        self.sent = []

    async def reply_text(self, text, reply_markup=None):
        self.sent.append((text, reply_markup))
        return self


class FakeQuery:
    def __init__(self, data, user_id=101):
        self.data = data
        self.from_user = type("User", (), {"id": user_id})()
        self.edited = None
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text):
        self.edited = text


class FakeContext:
    def __init__(self):
        self.args = []
        self.user_data = {}
        self.application = FakeApplication()
        self.bot = self.application.bot
        self.bot_data = self.application.bot_data


class FakeUpdate:
    def __init__(self):
        self.effective_user = FakeUser()
        self.effective_chat = FakeChat()
        self.message = FakeMessage()
        self.callback_query = None


class BotCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_storage = bot.storage
        bot.storage = Storage(Path(self.temp.name) / "commands.sqlite3")
        bot.storage.initialize()
        self.update = FakeUpdate()
        self.context = FakeContext()

    def tearDown(self):
        bot.storage = self.old_storage
        self.temp.cleanup()

    async def confirm(self, action):
        self.update.callback_query = FakeQuery(action)
        await bot.handle_confirmation(self.update, self.context)
        return self.update.callback_query.edited

    async def test_existing_profile_commands_and_personality_settings(self):
        self.assertEqual(await bot.setuser_start(self.update, self.context), bot.NAME)
        self.update.message.text = "Алекс"
        self.assertEqual(await bot.setuser_name(self.update, self.context), bot.ROLE)
        self.update.message.text = "Секретарь"
        self.assertEqual(await bot.setuser_role(self.update, self.context), bot.STYLE)
        self.update.message.text = "Дружелюбный"
        self.assertEqual(
            await bot.setuser_style(self.update, self.context),
            bot.ConversationHandler.END,
        )
        profile = bot.storage.get_profile(101)
        self.assertEqual(profile["display_name"], "Алекс")

        self.assertEqual(await bot.set_personality_start(self.update, self.context), bot.TONE)
        self.update.message.text = "спокойный"
        await bot.set_personality_tone(self.update, self.context)
        self.update.message.text = "подробно"
        await bot.set_personality_verbosity(self.update, self.context)
        self.update.message.text = "формально"
        await bot.set_personality_formality(self.update, self.context)
        self.update.message.text = "Отвечай списком."
        self.assertEqual(
            await bot.set_personality_prompt(self.update, self.context),
            bot.ConversationHandler.END,
        )
        profile = bot.storage.get_profile(101)
        self.assertEqual(profile["tone"], "спокойный")
        self.assertEqual(profile["verbosity"], "подробно")
        self.assertEqual(profile["formality"], "формально")
        self.assertEqual(profile["custom_prompt"], "Отвечай списком.")

        await bot.personality_command(self.update, self.context)
        await bot.myprofile(self.update, self.context)
        self.assertIn("Отвечай списком", self.update.message.sent[-2][0])
        self.assertIn("спокойный", self.update.message.sent[-1][0])

    async def test_memory_commands_confirm_delete_and_preserve_user_scope(self):
        self.context.args = ["любит", "чай"]
        await bot.remember_command(self.update, self.context)
        self.assertEqual(len(bot.storage.list_memories(101)), 1)
        await bot.memory_command(self.update, self.context)
        self.assertIn("любит чай", self.update.message.sent[-1][0])

        self.context.args = ["1", "любит", "кофе"]
        await bot.edit_memory_command(self.update, self.context)
        self.assertEqual(bot.storage.list_memories(101)[0]["content"], "любит кофе")

        self.context.args = ["1"]
        await bot.forget_command(self.update, self.context)
        self.assertIsNotNone(self.update.message.sent[-1][1])
        result = await self.confirm(f"c:m:101:1")
        self.assertEqual(result, "Воспоминание удалено.")
        self.assertEqual(bot.storage.list_memories(101), [])

        bot.storage.add_memory(101, "личный факт")
        bot.storage.save_profile(101, "Имя", "Секретарь", "Деловой")
        bot.storage.add_history_pair(101, "история", "ответ")
        await bot.forget_all_command(self.update, self.context)
        result = await self.confirm("c:a:101")
        self.assertIn("История и напоминания не затронуты", result)
        self.assertEqual(bot.storage.list_memories(101), [])
        self.assertEqual(bot.storage.get_profile(101)["display_name"], "")
        self.assertEqual(bot.storage.get_history(101)[0]["content"], "история")

    async def test_history_clear_reset_and_profile_reset_require_confirmation(self):
        bot.storage.add_history_pair(101, "старый текст", "ответ")
        await bot.clear_history_command(self.update, self.context)
        self.assertEqual(await self.confirm("c:h:101"), "История переписки очищена. Удалено сообщений: 2.")
        self.assertEqual(bot.storage.get_history(101), [])

        bot.storage.add_history_pair(101, "ещё", "ответ")
        await bot.reset(self.update, self.context)
        await self.confirm("c:h:101")
        self.assertEqual(bot.storage.get_history(101), [])

        await bot.resetprofile(self.update, self.context)
        self.assertEqual(await self.confirm("c:p:101"), "Настройки профиля сброшены.")

    async def test_reminder_commands_persist_list_and_confirm_delete(self):
        self.context.args = ["через", "15", "минут", "проверить", "чай"]
        await bot.remind_command(self.update, self.context)
        self.assertEqual(len(bot.storage.list_reminders(101)), 1)
        self.assertIn("проверить чай", bot.storage.list_reminders(101)[0]["content"])

        await bot.reminders_command(self.update, self.context)
        self.assertIn("проверить чай", self.update.message.sent[-1][0])
        self.context.args = ["1"]
        await bot.delete_reminder_command(self.update, self.context)
        self.assertIsNotNone(self.update.message.sent[-1][1])
        self.assertEqual(await self.confirm("c:r:101:1"), "Напоминание удалено.")
        self.assertEqual(bot.storage.list_reminders(101), [])

    async def test_deleted_memory_and_its_answer_are_not_sent_to_model(self):
        memory_id = bot.storage.add_memory(101, "Моя кошка — Маруся")
        captured = []

        async def fake_model(messages, on_chunk=None, on_metrics=None):
            captured.append(messages)
            if on_chunk:
                on_chunk("Маруся")
            if on_metrics:
                on_metrics(None, None)
            return "Маруся"

        self.context.application.bot_data["model_executor"] = fake_model
        self.update.message.text = "Как зовут мою кошку?"
        with patch.object(bot, "MIN_TELEGRAM_EDIT_INTERVAL", 0):
            await bot.process_text(self.update, self.context, self.update.message.text)
        self.assertIn("Маруся", captured[0][0]["content"])

        self.assertTrue(bot.storage.delete_memory(101, memory_id))
        self.update.message.text = "Как зовут мою кошку?"
        with patch.object(bot, "MIN_TELEGRAM_EDIT_INTERVAL", 0):
            await bot.process_text(self.update, self.context, self.update.message.text)
        self.assertNotIn("Маруся", str(captured[1]))

    async def test_unavailable_qwen_is_reported_and_counted(self):
        async def offline_model(messages, on_chunk=None, on_metrics=None):
            raise requests.exceptions.ConnectionError("connection refused")

        self.context.application.bot_data["model_executor"] = offline_model
        self.update.message.text = "Проверка подключения"
        with patch.object(bot, "MIN_TELEGRAM_EDIT_INTERVAL", 0):
            await bot.process_text(self.update, self.context, self.update.message.text)
        self.assertIn("Не удалось подключиться к серверу Qwen", self.context.bot.edits[-1]["text"])
        self.assertEqual(bot.storage.get_stats(101)["errors"], 1)

    async def test_voice_handler_passes_local_transcript_to_text_flow(self):
        self.update.message.voice = SimpleNamespace(file_id="voice-file")
        process = AsyncMock()
        with patch.object(bot, "transcribe_file", return_value="распознанный текст"), patch.object(bot, "process_text", process):
            await bot.handle_voice(self.update, self.context)
        process.assert_awaited_once_with(self.update, self.context, "распознанный текст")

    async def test_reminder_worker_sends_due_persistent_reminder(self):
        due = bot.storage.add_reminder(
            101, 501, "проверить задачу",
            datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        sent = asyncio.Event()

        async def send_message(**kwargs):
            self.assertEqual(kwargs["chat_id"], 501)
            self.assertIn("проверить задачу", kwargs["text"])
            sent.set()

        self.context.bot.send_message = send_message
        task = asyncio.create_task(bot.reminder_worker(self.context.application))
        try:
            await asyncio.wait_for(sent.wait(), timeout=2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(bot.storage.list_reminders(101), [])

    async def test_natural_language_flows_and_stats_command(self):
        self.update.message.text = "Запомни, что я предпочитаю чай"
        await bot.process_text(self.update, self.context, self.update.message.text)
        self.assertEqual(bot.storage.list_memories(101)[0]["content"], "я предпочитаю чай")

        self.update.message.text = "Давай сменим тему"
        await bot.process_text(self.update, self.context, self.update.message.text)
        self.assertTrue(self.context.user_data["start_fresh_context"])
        self.assertEqual(self.update.message.sent[-1][0], "Конечно. О чём поговорим?")

        self.update.message.text = "Хочу забыть этот разговор"
        await bot.process_text(self.update, self.context, self.update.message.text)
        self.assertIsNotNone(self.update.message.sent[-1][1])

        with patch.object(bot, "check_model_connection", return_value=False):
            await bot.stats_command(self.update, self.context)
        report = self.update.message.sent[-1][0]
        self.assertIn("Сообщений:", report)
        self.assertIn("llama.cpp: не отвечает", report)

    async def test_cancel_and_help_still_work(self):
        await bot.cancel_setup(self.update, self.context)
        await bot.start(self.update, self.context)
        await bot.help_command(self.update, self.context)
        self.assertIn("/memory", self.update.message.sent[-1][0])
        self.assertIn("/setuser", self.update.message.sent[-2][0])


if __name__ == "__main__":
    unittest.main()
