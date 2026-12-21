"""Сквозной тест без реального Telegram: подменяем HTTP-сессию бота и скармливаем диспетчеру апдейты.

    python -m tests.smoke_test
"""
from __future__ import annotations

import asyncio
import tempfile
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, Message, Sticker, User

from bot.config import Config
from bot.context import AppContext
from bot.db import Database
from bot.main import build_dispatcher
from bot.parsing import parse_ref
from bot.resolver import Resolver

OWNER, ADMIN2, USER, SCAMMER, GUAR = 100000001, 222000222, 500000005, 777000111, 555000333
EMOJI_ID = "5368324170671202286"


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list = []
        self.reject_custom_emoji = False

    async def close(self) -> None:  # noqa: D401
        pass

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if name == "SendMessage" and self.reject_custom_emoji and "tg-emoji" in (method.text or ""):
            raise TelegramBadRequest(method, "Bad Request: can't parse entities")
        self.calls.append(method)
        if name == "GetMe":
            return User(id=999, is_bot=True, first_name="TopSafe", username="topsafe_bot")
        if name in ("SendMessage", "EditMessageText"):
            chat_id = method.chat_id if isinstance(getattr(method, "chat_id", None), int) else 1
            return Message(message_id=100 + len(self.calls), date=datetime.now(), chat=Chat(id=chat_id, type="private"), text=method.text)
        if name == "GetCustomEmojiStickers":
            return [Sticker(file_id="f", file_unique_id="u", type="custom_emoji", width=1, height=1, is_animated=False, is_video=False)]
        if name == "GetChat":
            raise TelegramBadRequest(method, "Bad Request: chat not found")
        return True


class TagChecker(HTMLParser):
    """Проверяет, что HTML сбалансирован и использует только теги, разрешённые Telegram."""

    ALLOWED = {"a", "b", "i", "u", "s", "code", "pre", "tg-emoji"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        assert tag in self.ALLOWED, f"тег <{tag}> не поддерживается Telegram"
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack and self.stack.pop() == tag, f"несбалансированный </{tag}>"


def assert_html_ok(text: str) -> None:
    c = TagChecker()
    c.feed(text)
    assert not c.stack, f"незакрытые теги: {c.stack}"


def user_dict(uid: int) -> dict:
    return {"id": uid, "is_bot": False, "first_name": f"U{uid}", "username": f"user{uid}"}


_mid = 1000


def msg(uid: int, text: str, *, chat: dict | None = None, reply: dict | None = None) -> dict:
    global _mid
    _mid += 1
    d = {
        "message_id": _mid,
        "date": 1_700_000_000,
        "chat": chat or {"id": uid, "type": "private"},
        "from": user_dict(uid),
        "text": text,
    }
    if text.startswith("/"):
        d["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    if reply:
        d["reply_to_message"] = reply
    return d


def cb(uid: int, data: str) -> dict:
    return {
        "id": f"cb{_mid}",
        "from": user_dict(uid),
        "chat_instance": "ci",
        "data": data,
        "message": {
            "message_id": 5000,
            "date": 1_700_000_000,
            "chat": {"id": uid, "type": "private"},
            "from": {"id": 999, "is_bot": True, "first_name": "TopSafe", "username": "topsafe_bot"},
            "text": "panel",
        },
    }


async def main() -> None:
    tmp = Path(tempfile.mkdtemp())
    cfg = Config(
        bot_token="123456:TESTTOKEN",
        owner_ids=frozenset({OWNER}),
        base_url="https://topsafe.example.com",
        webhook_secret="s",
        database_url=f"sqlite+aiosqlite:///{tmp/'t.db'}",
        brand="TopSafe",
        banner_version="1",
        api_id=None,
        api_hash=None,
        port=10000,
    )
    session = FakeSession()
    bot = Bot(cfg.bot_token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    db = Database(cfg.database_url, cfg.owner_ids)
    await db.init()
    ctx = AppContext(cfg, db, Resolver(bot, db, cfg))
    ctx.bot_username = "topsafe_bot"
    dp = build_dispatcher(ctx)

    async def feed(**kw) -> None:
        await dp.feed_raw_update(bot, {"update_id": 1, **kw})

    def calls(name: str) -> list:
        return [c for c in session.calls if type(c).__name__ == name]

    def reset() -> None:
        session.calls.clear()

    # 0. парсер
    assert parse_ref("@abcde", allow_bare=False).username == "abcde"
    assert parse_ref("https://t.me/abcde", allow_bare=False).username == "abcde"
    assert parse_ref("12345678", allow_bare=False).user_id == 12345678
    assert parse_ref("привет", allow_bare=True) is None
    assert parse_ref("hello", allow_bare=False) is None and parse_ref("hello", allow_bare=True).username == "hello"
    print("ok parse_ref")

    # 1. /admin у обычного пользователя — тишина
    await feed(message=msg(USER, "/admin"))
    assert not calls("SendMessage"), "обычный пользователь не должен получать ответ на /admin"
    await feed(callback_query=cb(USER, "adm:scam:add"))
    assert not calls("SendMessage") and not calls("EditMessageText")
    print("ok /admin скрыт от не-админов")

    # 2. /admin у владельца
    reset()
    await feed(message=msg(OWNER, "/admin"))
    sent = calls("SendMessage")
    assert len(sent) == 1 and "Админ-панель" in sent[0].text and "Владелец" in sent[0].text
    labels = [b.text for row in sent[0].reply_markup.inline_keyboard for b in row]
    assert any("Премиум" in t for t in labels) and any("Администраторы" in t for t in labels), labels
    print("ok /admin у владельца:", labels)

    # 3. занесение в скам-базу (описание + доказательства)
    reset()
    await feed(callback_query=cb(OWNER, "adm:scam:add"))
    await feed(message=msg(OWNER, str(SCAMMER)))
    await feed(message=msg(OWNER, "Продаёт ручательства <скамерам> & кидает"))
    await feed(message=msg(OWNER, "https://t.me/proofs/42"))
    preview = [c for c in calls("SendMessage") if c.reply_markup and "Сохранить" in str(c.reply_markup)]
    assert preview, "нет карточки предпросмотра с кнопкой «Сохранить»"
    assert_html_ok(preview[-1].text)
    await feed(callback_query=cb(OWNER, "adm:scam:save"))
    row = await db.get_scammer(SCAMMER)
    assert row and row.proofs == "https://t.me/proofs/42" and "скамерам" in row.description
    print("ok занесение в скам-базу")

    # 4. проверка пользователем: статус, баннер-ссылка, превью под текстом
    reset()
    await feed(message=msg(USER, f"/check {SCAMMER}"))
    card = calls("SendMessage")[-1]
    assert_html_ok(card.text)
    assert "Скамер" in card.text and "&lt;скамерам&gt; &amp;" in card.text and "Доказательства" in card.text
    assert 'href="https://topsafe.example.com/banners/scam.png?v=1">.</a>' in card.text, card.text
    lp = card.link_preview_options
    assert lp.url.endswith("/banners/scam.png?v=1") and lp.show_above_text is False
    buttons = [b.text for r in card.reply_markup.inline_keyboard for b in r]
    assert "👍 0" in buttons and "👎 0" in buttons
    print("ok /check скамера\n" + card.text)

    # 5. «не в базе», голосование, «не найден»
    reset()
    await feed(message=msg(USER, "424242424"))
    card = calls("SendMessage")[-1]
    assert "нет записей" in card.text and card.link_preview_options.url.endswith("clean.png?v=1")
    await feed(callback_query=cb(USER, "v:u:424242424"))
    assert "👍 1" in str(calls("EditMessageReplyMarkup")[-1].reply_markup)
    reset()
    await feed(message=msg(USER, "@nobodyhere"))
    assert "Не удалось найти" in calls("SendMessage")[-1].text
    await feed(message=msg(USER, "просто болтовня"))
    assert "Пришлите" in calls("SendMessage")[-1].text
    print("ok clean / голосование / не найден")

    # 6. поиск по @username среди тех, кого бот видел (user5 писал выше)
    reset()
    await feed(message=msg(OWNER, f"/check @user{USER}"))
    assert f"@user{USER}" in calls("SendMessage")[-1].text
    print("ok локальный поиск по @username")

    # 7. inline-режим
    reset()
    await feed(inline_query={"id": "iq1", "from": user_dict(USER), "query": str(SCAMMER), "offset": ""})
    ans = calls("AnswerInlineQuery")[-1]
    r = ans.results[0]
    assert r.title == f"❌ {SCAMMER} — Скамер", r.title
    assert r.thumbnail_url.endswith("thumb_scam.png?v=1")
    again = r.reply_markup.inline_keyboard[0][0]
    assert again.url == "https://t.me/topsafe_bot" and "Проверить ещё" in again.text
    assert r.input_message_content.link_preview_options.show_above_text is False
    assert_html_ok(r.input_message_content.message_text)
    assert "tg-emoji" in r.input_message_content.message_text, "inline должен отправлять премиум-эмодзи"
    reset()
    await feed(chosen_inline_result={"result_id": f"u:{SCAMMER}", "from": user_dict(USER), "query": "x", "inline_message_id": "im1"})
    edited = calls("EditMessageText")[-1]
    assert edited.inline_message_id == "im1" and "tg-emoji" in edited.text
    reset()
    await feed(inline_query={"id": "iq2", "from": user_dict(USER), "query": "", "offset": ""})
    assert "Введите @username" in calls("AnswerInlineQuery")[-1].results[0].description
    print("ok inline")

    # 8. гарант + /green + карточка гаранта
    reset()
    await feed(callback_query=cb(OWNER, "adm:gar:add"))
    await feed(message=msg(OWNER, str(GUAR)))
    await feed(message=msg(OWNER, "Комиссия 5%"))
    assert await db.get_guarantor(GUAR)
    reset()
    await feed(message=msg(USER, "/green"))
    assert str(GUAR) in calls("SendMessage")[-1].text and "Комиссия 5%" in calls("SendMessage")[-1].text
    await feed(message=msg(USER, f"/check {GUAR}"))
    assert "Гарантом" in calls("SendMessage")[-1].text
    # команда посреди ввода не должна сохраняться как описание
    await feed(callback_query=cb(OWNER, "adm:gar:add"))
    await feed(message=msg(OWNER, "888000888"))
    reset()
    await feed(message=msg(OWNER, "/help"))
    assert not await db.get_guarantor(888000888) and "Команды" in calls("SendMessage")[-1].text
    print("ok гаранты")

    # 9. добавление админа: только владелец; админ получает /admin без кнопки «Администраторы»
    await feed(callback_query=cb(OWNER, "adm:adm:add"))
    await feed(message=msg(OWNER, str(ADMIN2)))
    assert await db.is_admin(ADMIN2)
    reset()
    await feed(message=msg(ADMIN2, "/admin"))
    labels = [b.text for row in calls("SendMessage")[0].reply_markup.inline_keyboard for b in row]
    assert not any("Администраторы" in t or "Премиум" in t for t in labels), labels
    reset()
    await feed(callback_query=cb(ADMIN2, "adm:emo"))
    assert calls("AnswerCallbackQuery")[-1].show_alert is True
    await feed(callback_query=cb(ADMIN2, "adm:adm"))
    assert calls("AnswerCallbackQuery")[-1].show_alert is True
    await feed(message=msg(USER, "/admin"))
    assert not calls("SendMessage")
    print("ok роли")

    # 10. премиум-эмодзи по ID и по самому эмодзи; fallback при отказе Telegram
    reset()
    await feed(callback_query=cb(OWNER, "adm:emo:s:shield"))
    await feed(message=msg(OWNER, EMOJI_ID))
    assert db.emoji.get("shield") == EMOJI_ID
    await feed(callback_query=cb(OWNER, "adm:emo:s:sad"))
    m = msg(OWNER, "😞")
    m["entities"] = [{"type": "custom_emoji", "offset": 0, "length": 2, "custom_emoji_id": "5111111111111111111"}]
    await feed(message=m)
    assert db.emoji.get("sad") == "5111111111111111111"
    reset()
    await feed(message=msg(USER, f"/check {SCAMMER}"))
    text = calls("SendMessage")[-1].text
    assert f'<tg-emoji emoji-id="{EMOJI_ID}">🛡</tg-emoji>' in text
    assert_html_ok(text)
    session.reject_custom_emoji = True
    reset()
    await feed(message=msg(USER, f"/check {SCAMMER}"))
    text = calls("SendMessage")[-1].text
    assert "tg-emoji" not in text and "🛡" in text, "нет отката на обычные эмодзи"
    session.reject_custom_emoji = False
    await feed(callback_query=cb(OWNER, "adm:emo:c:shield"))
    assert db.emoji.get("shield") == "5368358169632353320", "сброс должен возвращать встроенный ID"
    print("ok премиум-эмодзи + fallback")

    # 11. группа: ответ словом «чек» и кнопка «Проверить ещё»
    reset()
    group = {"id": -100123, "type": "supergroup", "title": "G"}
    replied = msg(SCAMMER, "всем привет", chat=group)
    await feed(message=msg(USER, "чек", chat=group, reply=replied))
    card = calls("SendMessage")[-1]
    assert "Скамер" in card.text and card.reply_parameters is not None
    assert any(b.url == "https://t.me/topsafe_bot" for r in card.reply_markup.inline_keyboard for b in r if b.url)
    reset()
    await feed(message=msg(USER, "/admin", chat=group))
    await feed(message=msg(OWNER, "/admin", chat=group))
    assert not calls("SendMessage"), "/admin не должен работать в группах"
    print("ok группа")

    # 12. удаление из базы
    reset()
    await feed(callback_query=cb(OWNER, "adm:scam:del"))
    await feed(message=msg(OWNER, str(SCAMMER)))
    assert await db.get_scammer(SCAMMER) is None
    print("ok удаление из скам-базы")

    # 13. ручная настройка статистики сохраняет значения и учитывает реальные голоса
    await db.set_user_stats(USER, 37, 12, 4)
    assert await db.get_lookups(USER) == 37
    assert await db.votes_of(USER) == (12, 4)
    await db.toggle_vote(USER, ADMIN2, 1)
    assert await db.votes_of(USER) == (13, 4)
    print("ok ручное редактирование статистики")

    # 14. данные переживают переподключение к БД
    await db.close()
    db2 = Database(cfg.database_url, cfg.owner_ids)
    await db2.init()
    assert db2.emoji["shield"] == "5368358169632353320", "встроенные ID должны переживать перезапуск"
    assert await db2.get_guarantor(GUAR) and "sad" in db2.emoji and await db2.is_admin(ADMIN2)
    assert await db2.votes_of(USER) == (13, 4) and await db2.get_lookups(USER) == 37
    await db2.close()
    print("ok персистентность")
    print("\nВСЕ ТЕСТЫ ПРОЙДЕНЫ")


if __name__ == "__main__":
    asyncio.run(main())
