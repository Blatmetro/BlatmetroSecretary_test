import re

def parse_remember_request(text):
    """Return explicitly supplied memory text, or None."""
    match = re.match(r"^\s*(?:запомни|сохрани\s+в\s+памяти)\s*[, :]?\s*(.+?)\s*$", text or "", re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    content = match.group(1).strip()
    content = re.sub(r"^(?:что|:)\s*", "", content, flags=re.IGNORECASE).strip()
    return content or None


def forget_intent(text):
    normalized = re.sub(r"\s+", " ", (text or "").lower().strip())
    if any(phrase in normalized for phrase in (
        "удали то, что ты обо мне знаешь", "удали все, что ты обо мне знаешь",
        "удали всё, что ты обо мне знаешь", "забудь всё обо мне", "забудь все обо мне",
    )):
        return "all"
    if any(phrase in normalized for phrase in (
        "хочу забыть этот разговор", "забудь предыдущую тему",
        "давай забудем эту тему", "не запоминай этот разговор",
    )):
        return "history"
    return None


def is_topic_change(text):
    normalized = re.sub(r"\s+", " ", (text or "").lower().strip())
    return any(phrase in normalized for phrase in (
        "не хочу об этом говорить", "давай сменим тему", "сменим тему",
    ))
