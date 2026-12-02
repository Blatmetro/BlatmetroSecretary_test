import os
import re
import subprocess
import tempfile
from pathlib import Path
from shutil import which

from .config import WHISPER_CPP_BINARY, WHISPER_MODEL_PATH, FFMPEG_BINARY


class VoiceRecognitionUnavailable(RuntimeError):
    pass


def _available(binary):
    return bool(binary and (Path(binary).exists() or which(binary)))


def transcribe_file(audio_path, binary=None, model_path=None, ffmpeg_binary=None, timeout=120):
    binary = binary or WHISPER_CPP_BINARY
    model_path = model_path or WHISPER_MODEL_PATH
    ffmpeg_binary = ffmpeg_binary or FFMPEG_BINARY
    if not binary or not model_path:
        raise VoiceRecognitionUnavailable(
            "Локальное распознавание не настроено. Укажи WHISPER_CPP_BINARY и WHISPER_MODEL_PATH в .env."
        )
    if not _available(binary):
        raise VoiceRecognitionUnavailable("Не найден исполняемый файл whisper.cpp.")
    if not Path(model_path).is_file():
        raise VoiceRecognitionUnavailable("Не найден файл локальной модели распознавания.")

    source = Path(audio_path)
    converted_path = None
    input_path = source
    try:
        if source.suffix.lower() not in {".wav", ".wave"}:
            if not _available(ffmpeg_binary):
                raise VoiceRecognitionUnavailable(
                    "Для голосовых сообщений Telegram нужен FFmpeg. Установи его или укажи FFMPEG_BINARY в .env."
                )
            with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as wav:
                converted_path = wav.name
            conversion = subprocess.run(
                [ffmpeg_binary, "-y", "-i", str(source), "-ar", "16000",
                 "-ac", "1", "-c:a", "pcm_s16le", converted_path],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, check=False,
            )
            if conversion.returncode or not Path(converted_path).is_file():
                raise RuntimeError("Не удалось преобразовать голосовое сообщение в WAV.")
            input_path = Path(converted_path)

        result = subprocess.run(
            [binary, "-m", str(model_path), "-f", str(input_path), "-l", "ru", "-nt", "-np"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
        )
        if result.returncode:
            raise RuntimeError("Локальная модель не смогла распознать голосовое сообщение.")
        text = result.stdout.strip()
        text = re.sub(r"(?m)^\s*\[[^\]]+\]\s*", "", text).strip()
        if not text:
            raise RuntimeError("В голосовом сообщении не удалось распознать речь.")
        return text
    finally:
        if converted_path:
            try:
                os.unlink(converted_path)
            except OSError:
                pass


def transcribe_bytes(audio_bytes, suffix=".ogg"):
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as audio:
        audio.write(audio_bytes)
        path = audio.name
    try:
        return transcribe_file(path)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
