from __future__ import annotations

import asyncio
import hashlib
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import (
    ChosenInlineResult,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
)

from ..cards import (
    NO_PREVIEW,
    esc,
    inline_meta,
    kb_card,
    not_found_text,
    status_of,
)
from ..context import AppContext, is_emoji_error
from ..parsing import parse_ref
from ..resolver import Resolved

log = logging.getLogger(__name__)
router = Router(name="inline")

DEBOUNCE_SECONDS = 0.7
PLACEHOLDER_TITLE_SUFFIX = "Введите @username или числовой id"


def _help_result(ctx: AppContext) -> InlineQueryResultArticle:
    return InlineQueryResultArticle(
        id="help",
        title=f"Проверка репутации {ctx.cfg.brand}",
        description=PLACEHOLDER_TITLE_SUFFIX,
        thumbnail_url=ctx.thumb("admin"),
        input_message_content=InputTextMessageContent(
            message_text=(
                f"👋 <b>{esc(ctx.cfg.brand)}</b> — проверка репутации Telegram-аккаунтов.\n"
                f"Напишите @{esc(ctx.bot_username)} и @username или числовой id в любом чате."
            ),
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        ),
    )


async def _answer(q: InlineQuery, results: list, **kwargs) -> None:
    await q.answer(results, cache_time=3, is_personal=True, **kwargs)


@router.inline_query()
async def on_inline_query(q: InlineQuery, ctx: AppContext) -> None:
    text = q.query.strip()
    if not text:
        await _answer(q, [_help_result(ctx)])
        return

    ref = parse_ref(text, allow_bare=True)
    if ref is None:
        await _answer(q, [_help_result(ctx)])
        return

    # Пока человек печатает, не дёргаем Telegram на каждую букву: ждём паузу.
    needs_remote = ref.username is not None and await ctx.db.find_user_by_username(ref.username) is None
    if needs_remote:
        ctx.inline_seq[q.from_user.id] = q.id
        await asyncio.sleep(DEBOUNCE_SECONDS)
        if ctx.inline_seq.get(q.from_user.id) != q.id:
            return  # пришёл более свежий запрос

    res: Resolved | None = await ctx.resolver.resolve(ref)

    if res is None:
        label = f"@{ref.username}" if ref.username else str(ref.user_id)
        rid = "nf:" + hashlib.md5(label.encode()).hexdigest()[:16]
        result = InlineQueryResultArticle(
            id=rid,
            title="❌ Пользователь не найден",
            description="Ни в базе, ни в Telegram",
            thumbnail_url=ctx.thumb("clean"),
            input_message_content=InputTextMessageContent(
                message_text=not_found_text(label), parse_mode="HTML", link_preview_options=NO_PREVIEW
            ),
        )
        await _answer(q, [result])
        return

    p = await ctx.db.profile(res.user_id, bump=False)
    shown_count = p.lookups + 1  # счётчик реально увеличится, когда результат выберут
    title, description = inline_meta(p)
    kb = kb_card(ctx.bot_link, res.user_id, p.up, p.down, voting=False, again=True)

    def build(premium: bool) -> InlineQueryResultArticle:
        card_text, lp = ctx.render(p, premium=premium, count=shown_count)
        return InlineQueryResultArticle(
            id=f"u:{res.user_id}",
            title=title,
            description=description,
            thumbnail_url=ctx.thumb(status_of(p)),
            reply_markup=kb,
            input_message_content=InputTextMessageContent(
                message_text=card_text, parse_mode="HTML", link_preview_options=lp
            ),
        )

    # Сначала всегда пробуем премиум-эмодзи. Если у бота нет права на них в inline,
    # Telegram сам оставит обычные эмодзи или вернёт ошибку — тогда повторяем без них.
    variants = (True, False) if ctx.has_premium_ids else (False,)
    for premium in variants:
        try:
            await _answer(q, [build(premium)])
            return
        except TelegramBadRequest as e:
            if premium and is_emoji_error(e):
                continue
            log.warning("inline answer failed: %s", e)
            return


@router.chosen_inline_result(F.result_id.startswith("u:"))
async def on_chosen(result: ChosenInlineResult, ctx: AppContext, bot: Bot) -> None:
    """Нужен включённый «Inline feedback» в BotFather: считаем реально отправленные проверки."""
    try:
        user_id = int(result.result_id.split(":", 1)[1])
    except (ValueError, IndexError):
        return
    await ctx.db.bump_lookup(user_id)

    # Пробуем вернуть премиум-эмодзи редактированием уже отправленного сообщения:
    # при отправке inline-результата Telegram может их вырезать. Успех не гарантирован.
    if not (result.inline_message_id and ctx.has_premium_ids):
        return
    p = await ctx.db.profile(user_id, bump=False)
    text, lp = ctx.render(p, premium=True)
    try:
        await bot.edit_message_text(
            text=text,
            inline_message_id=result.inline_message_id,
            parse_mode="HTML",
            link_preview_options=lp,
            reply_markup=kb_card(ctx.bot_link, user_id, p.up, p.down, voting=False, again=True),
        )
    except TelegramAPIError as e:
        log.info("inline emoji edit skipped: %s", e)
