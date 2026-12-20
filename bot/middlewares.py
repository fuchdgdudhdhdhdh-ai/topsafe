from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

log = logging.getLogger(__name__)


class TouchUserMiddleware(BaseMiddleware):
    """Запоминает связку id ↔ @username для каждого, кого бот видит.

    Благодаря этому @username ищется локально, а у карточки копится история юзернеймов.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        ctx = data["ctx"]
        try:
            user = data.get("event_from_user")
            if user and not user.is_bot:
                await ctx.db.touch_user(user.id, user.username)
            if isinstance(event, Message) and event.reply_to_message:
                replied = event.reply_to_message.from_user
                if replied and not replied.is_bot:
                    await ctx.db.touch_user(replied.id, replied.username)
        except Exception:  # noqa: BLE001 — сбой учёта не должен ломать ответ
            log.exception("touch_user failed")
        return await handler(event, data)
