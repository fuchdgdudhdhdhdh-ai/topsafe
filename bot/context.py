from __future__ import annotations

import html
from typing import Awaitable, Callable

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import LinkPreviewOptions

from . import cards
from .config import Config
from .db import Database, Profile
from .emoji import Em
from .resolver import Resolver


def is_emoji_error(error: Exception) -> bool:
    """Ошибка Telegram из-за кастомного эмодзи: сообщение стоит повторить без него."""
    text = str(error).lower()
    return any(mark in text for mark in ("entit", "emoji", "document_invalid"))


class AppContext:
    """Общие сервисы, которые aiogram подставляет в хендлеры по имени `ctx`."""

    def __init__(self, cfg: Config, db: Database, resolver: Resolver) -> None:
        self.cfg = cfg
        self.db = db
        self.resolver = resolver
        self.bot_username = ""
        self.inline_seq: dict[int, str] = {}

    @property
    def bot_link(self) -> str:
        return f"https://t.me/{self.bot_username}"

    @property
    def has_premium_ids(self) -> bool:
        return bool(self.db.emoji)

    def em(self, premium: bool) -> Em:
        return Em(self.db.emoji, premium)

    def banner(self, status: str) -> str | None:
        return cards.banner_url(self.cfg.base_url, status, self.cfg.banner_version)

    def thumb(self, status: str) -> str | None:
        return cards.thumb_url(self.cfg.base_url, status, self.cfg.banner_version)

    def render(self, p: Profile, *, premium: bool, count: int | None = None) -> tuple[str, LinkPreviewOptions]:
        banner = self.banner(cards.status_of(p))
        text = cards.render_card(p, self.em(premium), self.cfg.brand, banner, count)
        return text, cards.link_preview(banner)

    async def send_html(
        self,
        send: Callable[..., Awaitable],
        build: Callable[[bool], tuple[str, LinkPreviewOptions]],
        **kwargs,
    ):
        """Отправляет HTML; если Telegram не принял премиум-эмодзи — повторяет с обычными.

        build(premium) возвращает (текст, параметры превью).
        """
        variants = (True, False) if self.has_premium_ids else (False,)
        last_error: Exception | None = None
        for premium in variants:
            text, lp = build(premium)
            try:
                return await send(text, link_preview_options=lp, **kwargs)
            except TelegramBadRequest as e:
                last_error = e
                if premium and is_emoji_error(e):
                    continue
                raise
        assert last_error is not None
        raise last_error

    async def send_card(
        self,
        send: Callable[..., Awaitable],
        p: Profile,
        *,
        count: int | None = None,
        **kwargs,
    ):
        return await self.send_html(send, lambda premium: self.render(p, premium=premium, count=count), **kwargs)

    async def label(self, user_id: int) -> str:
        names = await self.db.usernames_of(user_id)
        return f"@{names[0]}" if names else str(user_id)

    async def mention(self, user_id: int) -> str:
        names = await self.db.usernames_of(user_id)
        if names:
            return f"@{html.escape(names[0])}"
        return f'<a href="tg://user?id={user_id}">ID {user_id}</a>'
