from pathlib import Path
import os
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
MODEL_URL = os.getenv("MODEL_URL", "http://127.0.0.1:9931/v1/chat/completions")
MODEL_NAME = os.getenv("MODEL_NAME", "local-model")
MAX_HISTORY_MESSAGES = max(0, int(os.getenv("MAX_HISTORY_MESSAGES", "8")))
MAX_REPLY_TOKENS = max(1, int(os.getenv("MAX_REPLY_TOKENS", "160")))
MAX_CONTEXT_TOKENS = max(MAX_REPLY_TOKENS + 64, int(os.getenv("MAX_CONTEXT_TOKENS", "1792")))
DATABASE_PATH = Path(os.getenv("DATABASE_PATH", str(ROOT / "data" / "secretary.sqlite3"))).expanduser()
WHISPER_CPP_BINARY = os.getenv("WHISPER_CPP_BINARY", "").strip()
WHISPER_MODEL_PATH = os.getenv("WHISPER_MODEL_PATH", "").strip()
FFMPEG_BINARY = os.getenv("FFMPEG_BINARY", "ffmpeg").strip()
REMINDER_TIMEZONE = os.getenv("REMINDER_TIMEZONE", "Europe/Moscow")
MODEL_TIMEOUT_SECONDS = max(5, int(os.getenv("MODEL_TIMEOUT_SECONDS", "180")))

VERSION = "0.2.0"
