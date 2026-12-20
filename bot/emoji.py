"""Слоты премиум-эмодзи.

Каждый слот — это место в карточке, где стоит иконка. Если в админ-панели для слота
задан ID кастомного эмодзи, в сообщение подставляется <tg-emoji>, иначе — обычный
эмодзи-заглушка (fallback).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Slot:
    key: str
    fallback: str
    title: str


SLOTS: tuple[Slot, ...] = (
    Slot("user", "🪪", "Иконка «Информация о …»"),
    Slot("shield", "🛡", "Щит у «Репутация»"),
    Slot("sad", "😞", "Грустный смайл у «Скамер»"),
    Slot("info", "ℹ️", "Иконка «Описание»"),
    Slot("proof", "📎", "Иконка «Доказательства»"),
    Slot("search", "🔍", "Иконка «Пользователя искали»"),
    Slot("admin", "🏅", "Значок администратора"),
    Slot("guarantor", "✅", "Значок гаранта"),
    Slot("warn", "☢️", "Иконка «Нет в базе»"),
    Slot("hand", "✋", "Иконка предупреждения"),
)
SLOT_BY_KEY: dict[str, Slot] = {s.key: s for s in SLOTS}


class Em:
    """Возвращает HTML для иконки слота."""

    def __init__(self, ids: dict[str, str], premium: bool) -> None:
        self._ids = ids
        self._premium = premium

    def __call__(self, key: str) -> str:
        slot = SLOT_BY_KEY[key]
        emoji_id = self._ids.get(key) if self._premium else None
        if emoji_id:
            return f'<tg-emoji emoji-id="{emoji_id}">{slot.fallback}</tg-emoji>'
        return slot.fallback
