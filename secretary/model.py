import json
import re
import requests
from .config import MODEL_NAME, MODEL_URL, MAX_REPLY_TOKENS, MODEL_TIMEOUT_SECONDS


class ReasoningStreamFilter:
    """Filter internal reasoning blocks without exposing partial blocks."""

    _TAG_RE = re.compile(
        r"</?(?:think|analysis|reasoning)\b[^>]*>",
        re.IGNORECASE,
    )
    _TAG_PREFIXES = tuple(
        prefix
        for name in ("think", "analysis", "reasoning")
        for prefix in (f"<{name}", f"</{name}")
    )

    def __init__(self):
        self.buffer = ""
        self.hidden_depth = 0
        self.code_marker = None

    @classmethod
    def _could_be_tag_prefix(cls, text):
        lowered = text.lower()
        if any(prefix.startswith(lowered) for prefix in cls._TAG_PREFIXES):
            return True
        return bool(
            re.match(r"</?(?:think|analysis|reasoning)\b", text, re.IGNORECASE)
            and ">" not in text
        )

    def feed(self, text):
        self.buffer += text
        return self._drain(final=False)

    def finish(self):
        return self._drain(final=True)

    def _drain(self, final):
        visible = []

        while self.buffer:
            if self.code_marker:
                close_at = self.buffer.find(self.code_marker)
                if close_at >= 0:
                    end = close_at + len(self.code_marker)
                    visible.append(self.buffer[:end])
                    self.buffer = self.buffer[end:]
                    self.code_marker = None
                    continue

                keep = len(self.code_marker) - 1
                safe_length = max(0, len(self.buffer) - keep)
                if final:
                    safe_length = len(self.buffer)
                if safe_length:
                    visible.append(self.buffer[:safe_length])
                    self.buffer = self.buffer[safe_length:]
                break

            if self.hidden_depth:
                tag_at = self.buffer.find("<")
                if tag_at < 0:
                    self.buffer = ""
                    break
                self.buffer = self.buffer[tag_at:]
                match = self._TAG_RE.match(self.buffer)
                if match:
                    tag = match.group(0)
                    if tag.startswith("</"):
                        self.hidden_depth = max(0, self.hidden_depth - 1)
                    else:
                        self.hidden_depth += 1
                    self.buffer = self.buffer[match.end():]
                    continue
                if self._could_be_tag_prefix(self.buffer) and not final:
                    break
                self.buffer = self.buffer[1:]
                continue

            special_positions = [
                position
                for position in (self.buffer.find("`"), self.buffer.find("<"))
                if position >= 0
            ]
            if not special_positions:
                visible.append(self.buffer)
                self.buffer = ""
                break

            special_at = min(special_positions)
            if special_at:
                visible.append(self.buffer[:special_at])
                self.buffer = self.buffer[special_at:]

            if self.buffer.startswith("`"):
                run_length = len(self.buffer) - len(self.buffer.lstrip("`"))
                if run_length < 3 and run_length == len(self.buffer) and not final:
                    break
                delimiter = "```" if run_length >= 3 else "`"
                visible.append(delimiter)
                self.buffer = self.buffer[len(delimiter):]
                self.code_marker = delimiter
                continue

            match = self._TAG_RE.match(self.buffer)
            if match:
                tag = match.group(0)
                if not tag.startswith("</"):
                    self.hidden_depth = 1
                self.buffer = self.buffer[match.end():]
                continue

            if self._could_be_tag_prefix(self.buffer) and not final:
                break
            visible.append("<")
            self.buffer = self.buffer[1:]

        return "".join(visible)


def ask_model(messages, on_chunk=None, on_metrics=None):
    payload = {
        "model": MODEL_NAME,
        "messages": messages,
        "max_tokens": MAX_REPLY_TOKENS,
        "temperature": 0.7,
        "stream": True,
    }

    response_parts = []
    reasoning_filter = ReasoningStreamFilter()

    def accept_text(text):
        if not text:
            return
        response_parts.append(text)
        if on_chunk:
            on_chunk(text)

    with requests.post(
        MODEL_URL,
        json=payload,
        timeout=MODEL_TIMEOUT_SECONDS,
        stream=True,
    ) as response:
        response.raise_for_status()

        for raw_line in response.iter_lines(chunk_size=1):
            if not raw_line:
                continue
            if isinstance(raw_line, bytes):
                line = raw_line.decode("utf-8", errors="replace")
            else:
                line = raw_line
            if not line.startswith("data:"):
                continue

            event_data = line[5:].strip()
            if event_data == "[DONE]":
                break
            try:
                data = json.loads(event_data)
            except json.JSONDecodeError:
                continue

            usage = data.get("usage") or {}
            if on_metrics and usage:
                prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
                completion_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
                try:
                    on_metrics(
                        int(prompt_tokens) if prompt_tokens is not None else None,
                        int(completion_tokens) if completion_tokens is not None else None,
                    )
                except (TypeError, ValueError):
                    pass

            choices = data.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            content = delta.get("content")
            if isinstance(content, str):
                accept_text(reasoning_filter.feed(content))
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        accept_text(reasoning_filter.feed(part.get("text", "")))

    accept_text(reasoning_filter.finish())
    return "".join(response_parts).strip()


