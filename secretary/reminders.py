import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import REMINDER_TIMEZONE


_RELATIVE = re.compile(
    r"\bчерез\s+(\d+)\s*(секунд\w*|минут\w*|час\w*|дн\w*|недел\w*)",
    re.IGNORECASE,
)
_CLOCK = re.compile(r"\b(?:в|на)\s*(\d{1,2})(?::(\d{2}))?\b", re.IGNORECASE)
_DATE_CLOCK = re.compile(
    r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?\s+(?:в\s*)?(\d{1,2}):(\d{2})\b"
)
_ISO_CLOCK = re.compile(r"\b(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})\b")
_WEEKDAY = re.compile(
    r"\b(понедельник\w*|вторник\w*|сред[ауеы]\w*|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)\b",
    re.IGNORECASE,
)
_DAYPART = re.compile(
    r"\b(сегодня|завтра|послезавтра)\s+(утром|днём|днем|вечером|ночью)\b",
    re.IGNORECASE,
)
_REMINDER_WORD = re.compile(r"\bнапомни(?:ть)?\b", re.IGNORECASE)


def local_timezone():
    try:
        return ZoneInfo(REMINDER_TIMEZONE)
    except ZoneInfoNotFoundError:
        return datetime.now().astimezone().tzinfo or timezone.utc


def parse_reminder(text, now=None):
    """Parse common Russian reminder phrasing; return (message, aware datetime) or None."""
    raw = (text or "").strip()
    if not _REMINDER_WORD.search(raw):
        return None
    zone = local_timezone()
    local_now = (now or datetime.now(zone)).astimezone(zone)

    match = _RELATIVE.search(raw)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        if unit.startswith("сек"):
            delta = timedelta(seconds=amount)
        elif unit.startswith("мин"):
            delta = timedelta(minutes=amount)
        elif unit.startswith("час"):
            delta = timedelta(hours=amount)
        elif unit.startswith("недел"):
            delta = timedelta(days=7 * amount)
        else:
            delta = timedelta(days=amount)
        due = local_now + delta
        text_without_date = raw[:match.start()] + raw[match.end():]
    else:
        match = _ISO_CLOCK.search(raw)
        if match:
            try:
                due = datetime.fromisoformat(
                    f"{match.group(1)}T{match.group(2)}:{match.group(3)}"
                ).replace(tzinfo=zone)
            except ValueError:
                return None
            text_without_date = raw[:match.start()] + raw[match.end():]
        else:
            match = _DATE_CLOCK.search(raw)
            if match:
                day, month, year, hour, minute = match.groups()
                try:
                    due = datetime(
                        int(year or local_now.year), int(month), int(day),
                        int(hour), int(minute), tzinfo=zone,
                    )
                except ValueError:
                    return None
                text_without_date = raw[:match.start()] + raw[match.end():]
            else:
                daypart = _DAYPART.search(raw)
                if daypart:
                    day_name, part = daypart.groups()
                    offset = {"сегодня": 0, "завтра": 1, "послезавтра": 2}[day_name.lower()]
                    hour = {"утром": 9, "днём": 14, "днем": 14, "вечером": 19, "ночью": 21}[part.lower()]
                    due = (local_now + timedelta(days=offset)).replace(
                        hour=hour, minute=0, second=0, microsecond=0
                    )
                    text_without_date = raw[:daypart.start()] + raw[daypart.end():]
                else:
                    weekday = _WEEKDAY.search(raw)
                    clock = _CLOCK.search(raw)
                    if weekday and clock:
                        word = weekday.group(1).lower()
                        prefixes = (
                            ("понедель", 0), ("втор", 1), ("сред", 2),
                            ("четверг", 3), ("пятниц", 4), ("суббот", 5),
                            ("воскрес", 6),
                        )
                        target = next(index for prefix, index in prefixes if word.startswith(prefix))
                        day_offset = (target - local_now.weekday()) % 7
                        prefix = raw[:weekday.start()].lower()
                        if "следующ" in prefix:
                            day_offset += 7
                        hour, minute = int(clock.group(1)), int(clock.group(2) or 0)
                        due = (local_now + timedelta(days=day_offset)).replace(
                            hour=hour, minute=minute, second=0, microsecond=0
                        )
                        if due <= local_now:
                            due += timedelta(days=7)
                        without_weekday = raw[:weekday.start()] + raw[weekday.end():]
                        clock_after = _CLOCK.search(without_weekday)
                        text_without_date = (
                            without_weekday[:clock_after.start()] + without_weekday[clock_after.end():]
                            if clock_after else without_weekday
                        )
                    else:
                        if not clock:
                            return None
                        hour, minute = int(clock.group(1)), int(clock.group(2) or 0)
                        prefix = raw[:clock.start()].lower()
                        day_offset = 1 if "завтра" in prefix else (2 if "послезавтра" in prefix else 0)
                        due = (local_now + timedelta(days=day_offset)).replace(
                            hour=hour, minute=minute, second=0, microsecond=0
                        )
                        if due <= local_now:
                            due += timedelta(days=1)
                        text_without_date = raw[:clock.start()] + raw[clock.end():]

    if due <= local_now:
        return None
    content = _REMINDER_WORD.sub("", text_without_date, count=1)
    content = re.sub(
        r"\b(?:сегодня|завтра|послезавтра)\b", "", content, flags=re.IGNORECASE
    )
    content = re.sub(r"^\s*(?:мне\s+)?(?:(?:о|про|что|чтобы)\s+)?", "", content, flags=re.IGNORECASE)
    content = re.sub(r"^(?:в|во|на)\s+", "", content, flags=re.IGNORECASE)
    content = re.sub(r"\s+", " ", content).strip(" ,.;:-")
    if not content:
        return None
    return content, due


def format_due(iso_text):
    dt = datetime.fromisoformat(iso_text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(local_timezone()).strftime("%d.%m.%Y %H:%M")
