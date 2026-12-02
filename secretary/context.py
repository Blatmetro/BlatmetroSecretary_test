import math
import re
from .config import MAX_CONTEXT_TOKENS, MAX_HISTORY_MESSAGES, MAX_REPLY_TOKENS

_WORD_RE = re.compile(r"[a-zа-яё0-9]{3,}", re.IGNORECASE)


def estimate_tokens(text):
    # Conservative for Russian text and small local models; framing adds a little headroom.
    return max(1, math.ceil(len(text or "") / 2))


def _normalized_words(text):
    suffixes = (
        "иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими",
        "ая", "яя", "ое", "ее", "ые", "ие", "ий", "ый", "ой", "ую", "юю",
        "ам", "ям", "ом", "ем", "ах", "ях", "ов", "ев", "ей", "а", "я",
        "ы", "и", "е", "у", "ю", "о",
    )
    words = []
    for word in _WORD_RE.findall(text.lower()):
        if re.search(r"[а-яё]", word):
            for suffix in suffixes:
                if word.endswith(suffix) and len(word) - len(suffix) >= 3:
                    word = word[:-len(suffix)]
                    break
        words.append(word)
    return set(words)


def select_relevant_memories(memories, query, limit=8):
    words = _normalized_words(query)
    ranked = []
    for memory in memories:
        content = memory.get("content", "")
        overlap = len(words.intersection(_normalized_words(content)))
        if overlap:
            ranked.append((overlap, memory.get("id", 0), memory))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in ranked[:limit]]


def relevant_memories(memories, query, limit=8):
    return [item["content"] for item in select_relevant_memories(memories, query, limit)]


def build_messages(history, user_text, system_prompt, memories=None):
    memories = memories or []
    base_prompt = system_prompt.strip()
    selected_memory = []
    # Keep the instructions at the front of the prompt; leave room for a user message
    # and Telegram/OpenAI message framing even when a custom instruction is long.
    prompt_budget = max(1, MAX_CONTEXT_TOKENS - MAX_REPLY_TOKENS - 16)
    if estimate_tokens(base_prompt) > prompt_budget:
        base_prompt = base_prompt[:prompt_budget * 2 - 1].rstrip() + "…"
    history_budget = MAX_CONTEXT_TOKENS - MAX_REPLY_TOKENS
    prompt = base_prompt

    for memory in memories:
        candidate = selected_memory + [memory]
        candidate_prompt = base_prompt + "\n\nСОХРАНЁННЫЕ СВЕДЕНИЯ О ПОЛЬЗОВАТЕЛЕ:\n" + "\n".join(
            f"- {item}" for item in candidate
        )
        if estimate_tokens(candidate_prompt) + MAX_REPLY_TOKENS + 16 > MAX_CONTEXT_TOKENS:
            continue
        selected_memory = candidate
        prompt = candidate_prompt

    used = estimate_tokens(prompt) + 4
    kept = []
    history_limit = history[-MAX_HISTORY_MESSAGES:] if MAX_HISTORY_MESSAGES else []
    for item in reversed(history_limit):
        cost = estimate_tokens(item.get("content", "")) + 4
        if used + cost + 4 > history_budget:
            break
        kept.append({"role": item["role"], "content": item["content"]})
        used += cost
    kept.reverse()

    remaining = max(1, history_budget - used - 4)
    current_text = user_text or ""
    max_chars = remaining * 2
    if len(current_text) > max_chars:
        current_text = current_text[:max(1, max_chars - 1)].rstrip() + "…"

    return [{"role": "system", "content": prompt}, *kept,
            {"role": "user", "content": current_text}]
