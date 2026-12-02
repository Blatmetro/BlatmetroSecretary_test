import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from secretary.model import ask_model
from secretary.model_status import check_model_connection
from secretary.voice import transcribe_file, VoiceRecognitionUnavailable


class ModelAndVoiceTests(unittest.TestCase):
    def test_stream_model_reads_text_and_optional_token_usage(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                return None

            def iter_lines(self, chunk_size=1):
                return iter([
                    b'data: {"choices":[{"delta":{"content":"Qwen"}}]}',
                    b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":2}}',
                    b'data: [DONE]',
                ])

        chunks = []
        metrics = []
        with patch("secretary.model.requests.post", return_value=Response()):
            answer = ask_model(
                [{"role": "user", "content": "test"}],
                chunks.append,
                lambda prompt, completion: metrics.append((prompt, completion)),
            )
        self.assertEqual(answer, "Qwen")
        self.assertEqual("".join(chunks), "Qwen")
        self.assertEqual(metrics, [(5, 2)])

    def test_model_connection_checker_uses_health_then_models(self):
        response_ok = SimpleNamespace(ok=True)
        with patch("secretary.model_status.requests.get", return_value=response_ok) as get:
            self.assertTrue(check_model_connection())
            self.assertTrue(get.call_args.args[0].endswith("/health"))

    def test_voice_requires_local_binary_and_model(self):
        with self.assertRaises(VoiceRecognitionUnavailable):
            transcribe_file("unused.ogg", binary="", model_path="")

    def test_telegram_ogg_is_converted_to_wav_before_local_recognition(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = Path(temp_dir) / "voice.ogg"
            model = Path(temp_dir) / "ggml.bin"
            audio.write_bytes(b"opus")
            model.write_bytes(b"model")
            calls = []

            def fake_run(args, **kwargs):
                calls.append(args)
                if "-ar" in args:
                    Path(args[-1]).write_bytes(b"wav")
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="распознанный текст", stderr="")

            with patch("secretary.voice.subprocess.run", side_effect=fake_run):
                text = transcribe_file(
                    audio, binary=sys.executable, model_path=model,
                    ffmpeg_binary=sys.executable,
                )
            self.assertEqual(text, "распознанный текст")
            self.assertIn("16000", calls[0])
            converted = calls[1][calls[1].index("-f") + 1]
            self.assertTrue(converted.endswith(".wav"))
            self.assertFalse(Path(converted).exists())

    def test_telegram_ogg_requires_ffmpeg(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = Path(temp_dir) / "voice.ogg"
            model = Path(temp_dir) / "ggml.bin"
            audio.write_bytes(b"opus")
            model.write_bytes(b"model")
            with self.assertRaises(VoiceRecognitionUnavailable):
                transcribe_file(
                    audio, binary=sys.executable, model_path=model,
                    ffmpeg_binary="missing-ffmpeg-binary",
                )

    def test_voice_transcription_uses_local_cli_and_cleans_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = Path(temp_dir) / "voice.wav"
            model = Path(temp_dir) / "ggml.bin"
            audio.write_bytes(b"audio")
            model.write_bytes(b"model")
            result = SimpleNamespace(
                returncode=0,
                stdout="[00:00:00.000 --> 00:00:01.000] Привет мир",
                stderr="",
            )
            with patch("secretary.voice.subprocess.run", return_value=result) as run:
                text = transcribe_file(audio, binary=sys.executable, model_path=model)
            self.assertEqual(text, "Привет мир")
            self.assertIn("-l", run.call_args.args[0])
            self.assertIn("ru", run.call_args.args[0])


if __name__ == "__main__":
    unittest.main()

