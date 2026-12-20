"""Карточки репутации: текст, превью-баннер, клавиатуры, данные для inline-режима."""
from __future__ import annotations

from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from .db import Profile
from .emoji import Em

SCAM, ADMIN, GUARANTOR, CLEAN = "scam", "admin", "guarantor", "clean"

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def esc(text: str) -> str:
    return escape(text, quote=False)


def status_of(p: Profile) -> str:
    if p.scam:
        return SCAM
    if p.is_admin:
        return ADMIN
    if p.guarantor:
        return GUARANTOR
    return CLEAN


def display_name(p: Profile) -> str:
    return f"@{p.usernames[0]}" if p.usernames else str(p.user_id)


def banner_url(base_url: str, status: str, version: str) -> str | None:
    if not base_url:
        return None
    return f"{base_url}/banners/{status}.png?v={version}"


def thumb_url(base_url: str, status: str, version: str) -> str | None:
    if not base_url:
        return None
    return f"{base_url}/banners/thumb_{status}.png?v={version}"


def link_preview(banner: str | None) -> LinkPreviewOptions:
    """Картинка показывается превью-ссылкой под текстом, а не над ним."""
    if not banner:
        return NO_PREVIEW
    return LinkPreviewOptions(url=banner, show_above_text=False, prefer_large_media=True)


def _header(p: Profile, em: Em) -> str:
    if p.usernames:
        names = ", ".join(f"@{escape(u)}" for u in p.usernames[:10])
    else:
        names = f'<a href="tg://user?id={p.user_id}">Пользователь</a>'
    return f"{em('user')} <b>Информация о {names}</b> [<code>{p.user_id}</code>]"


def render_card(p: Profile, em: Em, brand: str, banner: str | None, count: int | None = None) -> str:
    status = status_of(p)
    lines: list[str] = [_header(p, em), ""]

    if status == SCAM:
        assert p.scam
        lines.append(f"{em('shield')} <b>Репутация:</b> Скамер {em('sad')}")
        lines.append(f"{em('info')} <b>Описание:</b> {esc(p.scam.description)}")
        if p.scam.proofs:
            lines.append(f"{em('proof')} <b>Доказательства:</b> {esc(p.scam.proofs)}")
    elif status == CLEAN:
        lines.append(f"{em('warn')} В нашей базе данных нет записей об этом аккаунте. Возможно, человек не скам.")
        lines.append("")
        lines.append(
            f"{em('hand')} Будьте аккуратны и всегда используйте проверенных гарантов, не ведитесь на обман!"
        )
    else:
        if p.is_admin:
            lines.append(
                f"{em('admin')} Данный пользователь является <b>Администратором</b> базы {esc(brand)} — "
                f"может помочь вам занести скамера в базу."
            )
        if p.guarantor:
            if p.is_admin:
                lines.append("")
            lines.append(
                f"{em('guarantor')} Данный пользователь является <b>Гарантом</b> базы {esc(brand)}. "
                f"Сделки через проверенного гаранта безопаснее, но всё равно проверяйте условия."
            )
            if p.guarantor.description:
                lines.append(f"{em('info')} <b>О гаранте:</b> {esc(p.guarantor.description)}")

    n = p.lookups if count is None else count
    # Точка в конце — гиперссылка на баннер; Telegram показывает его превью под сообщением.
    dot = f'<a href="{escape(banner, quote=True)}">.</a>' if banner else "."
    lines.append("")
    lines.append(f"{em('search')} Пользователя искали {n} раз{dot}")
    return "\n".join(lines)


def not_found_text(label: str) -> str:
    return (
        f"🔎 Не удалось найти <b>{esc(label)}</b>: ни в базе, ни в Telegram. "
        f"Проверьте написание или пришлите числовой id."
    )


def inline_meta(p: Profile) -> tuple[str, str]:
    """(заголовок для списка inline-результатов, подзаголовок)."""
    name = display_name(p)
    status = status_of(p)
    if status == SCAM:
        return f"❌ {name} — Скамер", "Скамер"
    if status == ADMIN:
        return f"🛡 {name} — Админ базы", "Админ базы"
    if status == GUARANTOR:
        return f"✅ {name} — Гарант", "Проверенный гарант"
    return f"❔ {name} — Нет в базе / чисто", "Нет в базе / чисто"


def kb_card(bot_link: str, user_id: int, up: int, down: int, *, voting: bool, again: bool) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    if voting:
        rows.append(
            [
                InlineKeyboardButton(text=f"👍 {up}", callback_data=f"v:u:{user_id}"),
                InlineKeyboardButton(text=f"👎 {down}", callback_data=f"v:d:{user_id}"),
            ]
        )
    if again:
        # Кнопка ведёт в самого бота.
        rows.append([InlineKeyboardButton(text="🔎 Проверить ещё", url=bot_link)])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
