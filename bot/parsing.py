from __future__ import annotations

import re
from dataclasses import dataclass

from aiogram.types import Message

USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/([A-Za-z][A-Za-z0-9_]{4,31})/?(?:\?.*)?$",
    re.IGNORECASE,
)
TG_USER_RE = re.compile(r"^tg://user\?id=(\d{5,16})$", re.IGNORECASE)
ID_RE = re.compile(r"^\d{5,16}$")


@dataclass(frozen=True)
class Ref:
    user_id: int | None = None
    username: str | None = None


def parse_ref(text: str | None, *, allow_bare: bool) -> Ref | None:
    """Разбирает @username, t.me-ссылку, tg://user?id= или числовой id.

    allow_bare=True разрешает «голый» username без @ (для команд и админ-панели).
    В свободном тексте личных сообщений его нельзя принимать — иначе любое слово
    из пяти букв стало бы запросом.
    """
    if not text:
        return None
    parts = text.strip().split()
    if not parts:
        return None
    token = parts[0].strip(".,;:!?()[]<>\"'«»")

    if ID_RE.match(token):
        return Ref(user_id=int(token))

    m = TG_USER_RE.match(token)
    if m:
        return Ref(user_id=int(m.group(1)))

    m = LINK_RE.match(token)
    if m:
        return Ref(username=m.group(1))

    if token.startswith("@") and USERNAME_RE.match(token[1:]):
        return Ref(username=token[1:])

    if allow_bare and USERNAME_RE.match(token):
        return Ref(username=token)

    return None


def custom_emoji_id_from_message(message: Message) -> str | None:
    """Достаёт ID премиум-эмодзи, если админ прислал само эмодзи."""
    for ent in message.entities or []:
        if ent.type == "custom_emoji" and ent.custom_emoji_id:
            return ent.custom_emoji_id
    return None
