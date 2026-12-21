"""Определение пользователя по @username / id.

Порядок для @username:
  1. локальная база (все, кто когда-либо писал боту, + ранее найденные);
  2. Telethon (MTProto под токеном бота) — если заданы API_ID и API_HASH;
  3. Bot API getChat (работает редко, но бесплатно).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from .config import Config
from .db import Database
from .parsing import Ref

log = logging.getLogger(__name__)

POSITIVE_TTL = 600
NEGATIVE_TTL = 90


@dataclass(frozen=True)
class Resolved:
    user_id: int
    username: str | None = None


class Resolver:
    def __init__(self, bot: Bot, db: Database, cfg: Config) -> None:
        self._bot = bot
        self._db = db
        self._cfg = cfg
        self._tl = None
        self._cache: dict[str, tuple[float, Resolved | None]] = {}

    @property
    def has_mtproto(self) -> bool:
        return self._tl is not None

    async def start(self) -> None:
        await self.configure(self._cfg.api_id, self._cfg.api_hash)

    async def configure(self, api_id: int | None, api_hash: str | None) -> None:
        await self.stop()
        self._cache.clear()
        if not (api_id and api_hash):
            log.warning("API_ID/API_HASH не заданы: @username можно искать только среди тех, кто писал боту")
            return
        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession

            client = TelegramClient(StringSession(), api_id, api_hash, receive_updates=False)
            await client.start(bot_token=self._cfg.bot_token)
            self._tl = client
            log.info("Telethon подключён — поиск по @username доступен для любых аккаунтов")
        except Exception:  # noqa: BLE001
            log.exception("Не удалось запустить Telethon, продолжаю без него")
            self._tl = None

    async def stop(self) -> None:
        if self._tl is not None:
            try:
                await self._tl.disconnect()
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._tl = None

    async def resolve(self, ref: Ref) -> Resolved | None:
        if ref.user_id is not None:
            await self._enrich(ref.user_id)
            return Resolved(ref.user_id)

        assert ref.username
        name = ref.username
        key = name.lower()

        uid = await self._db.find_user_by_username(name)
        if uid is not None:
            return Resolved(uid, name)

        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]

        result = await self._resolve_remote(name)
        ttl = POSITIVE_TTL if result else NEGATIVE_TTL
        self._cache[key] = (time.monotonic() + ttl, result)
        if len(self._cache) > 5000:
            self._cache.clear()
        if result:
            await self._db.touch_user(result.user_id, result.username or name)
        return result

    async def _resolve_remote(self, name: str) -> Resolved | None:
        if self._tl is not None:
            from telethon import errors
            from telethon.tl.types import User

            try:
                ent = await asyncio.wait_for(self._tl.get_entity(name), timeout=10)
                if isinstance(ent, User):
                    return Resolved(int(ent.id), ent.username or name)
                return None  # канал/группа — это не пользователь
            except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError, ValueError):
                return None
            except errors.FloodWaitError as e:
                log.warning("Telethon FloodWait %ss при поиске @%s", e.seconds, name)
            except asyncio.TimeoutError:
                log.warning("Telethon: таймаут при поиске @%s", name)
            except Exception:  # noqa: BLE001
                log.exception("Telethon: ошибка при поиске @%s", name)

        try:
            chat = await self._bot.get_chat(f"@{name}")
        except TelegramAPIError:
            return None
        if chat.type == "private":
            return Resolved(int(chat.id), chat.username or name)
        return None

    async def _enrich(self, user_id: int) -> None:
        """Для числового id пробуем узнать username (если бот когда-то видел человека)."""
        if await self._db.usernames_of(user_id):
            return
        try:
            chat = await self._bot.get_chat(user_id)
        except TelegramAPIError:
            return
        if chat.username:
            await self._db.touch_user(user_id, chat.username)
