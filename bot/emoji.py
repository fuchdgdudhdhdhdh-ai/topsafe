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
    Slot("user", "📨", "Иконка «Информация о …»"),
    Slot("shield", "🛡", "Щит у «Репутация»"),
    Slot("sad", "😞", "Грустный смайл у «Скамер»"),
    Slot("info", "ℹ️", "Иконка «Описание»"),
    Slot("proof", "📎", "Иконка «Доказательства»"),
    Slot("search", "🔍", "Иконка «Пользователя искали»"),
    Slot("admin", "👑", "Значок администратора"),
    Slot("guarantor", "✅", "Значок гаранта"),
    Slot("warn", "⚠️", "Иконка «Нет в базе»"),
    Slot("hand", "👍", "Иконка предупреждения"),
)
SLOT_BY_KEY: dict[str, Slot] = {s.key: s for s in SLOTS}

# Базовые ID кастомных эмодзи TopSafe. Значения из БД могут переопределять их.
DEFAULT_EMOJI_IDS: dict[str, str] = {
    "user": "5370748709774595415",       # 📨
    "shield": "5368358169632353320",     # 🛡
    "warn": "5370751183675761020",       # ⚠️
    "info": "5371052591595694315",       # ℹ️
    "hand": "5370820740671118661",       # 👍
    "guarantor": "5370806550099172331",  # ✅
    "search": "5368651769301737239",     # 🔍
    "proof": "5371054940942800952",      # 📎
    "admin": "5371095519793813305",      # 👑
}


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
