from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from ..cards import NO_PREVIEW, esc, kb_card, not_found_text
from ..context import AppContext
from ..parsing import Ref, parse_ref
from ..resolver import Resolved

log = logging.getLogger(__name__)
router = Router(name="user")

CHECK_WORDS = {"чек", "check"}


def help_text(ctx: AppContext) -> str:
    return (
        f"👋 <b>{esc(ctx.cfg.brand)}</b> — проверка репутации Telegram-аккаунтов.\n\n"
        "Пришлите @username, ссылку t.me/username или числовой id — я покажу карточку "
        "репутации: статус в базе и оценки других пользователей.\n\n"
        "Команды:\n"
        "• /check @username — проверить пользователя\n"
        "• /me — моя репутация\n"
        "• /green — список гарантов\n"
        "• /appeals — к кому обращаться по апелляциям\n"
        "• /stats — статистика бота\n"
        "• /help — справка\n\n"
        "В группе: ответьте на сообщение словом «чек» или командой /check — проверю его автора. "
        f"Работаю и в инлайн-режиме: @{esc(ctx.bot_username)} @username в любом чате."
    )


def _is_private(message: Message) -> bool:
    return message.chat.type == "private"


async def _reply(message: Message, text: str, **kwargs):
    kwargs.setdefault("link_preview_options", NO_PREVIEW)
    send = message.answer if _is_private(message) else message.reply
    return await send(text, **kwargs)


async def show_profile(message: Message, ctx: AppContext, user_id: int) -> None:
    p = await ctx.db.profile(user_id, bump=True)
    private = _is_private(message)
    kb = kb_card(ctx.bot_link, user_id, p.up, p.down, voting=True, again=not private)
    send = message.answer if private else message.reply
    await ctx.send_card(send, p, reply_markup=kb)


async def check_resolved(message: Message, ctx: AppContext, res: Resolved) -> None:
    if res.username:
        await ctx.db.touch_user(res.user_id, res.username)
    await show_profile(message, ctx, res.user_id)


async def check_ref(message: Message, ctx: AppContext, ref: Ref) -> None:
    res = await ctx.resolver.resolve(ref)
    if res is None:
        label = f"@{ref.username}" if ref.username else str(ref.user_id)
        await _reply(message, not_found_text(label))
        return
    await check_resolved(message, ctx, res)


# ───────────────────────── команды ─────────────────────────
@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message, ctx: AppContext) -> None:
    await _reply(message, help_text(ctx))


@router.message(Command("check"))
async def cmd_check(message: Message, command: CommandObject, ctx: AppContext) -> None:
    arg = (command.args or "").strip()
    if arg:
        ref = parse_ref(arg, allow_bare=True)
        if ref is None:
            await _reply(message, "Не понял, кого проверять. Пример: <code>/check @username</code>")
            return
        await check_ref(message, ctx, ref)
        return

    replied = message.reply_to_message
    if replied and replied.forum_topic_created:  # в темах форума это не настоящий ответ
        replied = None
    if replied and replied.from_user:
        await check_resolved(message, ctx, Resolved(replied.from_user.id, replied.from_user.username))
        return
    if replied:
        await _reply(message, "Не могу определить автора этого сообщения.")
        return
    await _reply(message, "Пришлите @username, ссылку или id: <code>/check @username</code>")


@router.message(Command("me"))
async def cmd_me(message: Message, ctx: AppContext) -> None:
    if not message.from_user:
        return
    await check_resolved(message, ctx, Resolved(message.from_user.id, message.from_user.username))


@router.message(Command("green"))
async def cmd_green(message: Message, ctx: AppContext) -> None:
    items = await ctx.db.list_guarantors()
    if not items:
        await _reply(message, "Список гарантов пока пуст.")
        return
    names = await ctx.db.usernames_map(uid for uid, _ in items)

    # Длинный список делим на части: лимит одного сообщения Telegram — 4096 символов.
    chunks: list[list[str]] = [[]]
    for i, (uid, desc) in enumerate(items, 1):
        who = f"@{esc(names[uid][0])}" if names[uid] else f'<a href="tg://user?id={uid}">ID {uid}</a>'
        line = f"{i}. {who}" + (f" — {esc(desc)}" if desc else "")
        if chunks[-1] and sum(len(x) + 1 for x in chunks[-1]) + len(line) > 3800:
            chunks.append([])
        chunks[-1].append(line)

    send = message.answer if _is_private(message) else message.reply
    for number, chunk in enumerate(chunks):

        def build(premium: bool, number: int = number, chunk: list[str] = chunk):
            head = [f"{ctx.em(premium)('guarantor')} <b>Гаранты {esc(ctx.cfg.brand)}</b>", ""] if not number else []
            return "\n".join(head + chunk), NO_PREVIEW

        await ctx.send_html(send, build)


@router.message(Command("appeals"))
async def cmd_appeals(message: Message, ctx: AppContext) -> None:
    ids = sorted(ctx.db.owner_ids) + [a for a in await ctx.db.list_admins() if a not in ctx.db.owner_ids]
    names = await ctx.db.usernames_map(ids)
    lines = ["<b>Принимающие апелляции</b>", "", "Если вас внесли в базу ошибочно, напишите администратору:", ""]
    for uid in ids:
        who = f"@{esc(names[uid][0])}" if names[uid] else f'<a href="tg://user?id={uid}">ID {uid}</a>'
        lines.append(f"• {who}")
    await _reply(message, "\n".join(lines))


@router.message(Command("stats"))
async def cmd_stats(message: Message, ctx: AppContext) -> None:
    s = await ctx.db.stats()
    await _reply(
        message,
        f"📊 <b>Статистика {esc(ctx.cfg.brand)}</b>\n\n"
        f"Пользователей видел: {s['users']}\n"
        f"Проверок выполнено: {s['checks']}\n"
        f"Скамеров в базе: {s['scammers']}\n"
        f"Гарантов: {s['guarantors']}\n"
        f"Администраторов: {s['admins']}",
    )


# ───────────────────────── проверка по тексту ─────────────────────────
@router.message(F.chat.type.in_({"group", "supergroup"}), F.reply_to_message, F.text.func(lambda t: t.strip().lower() in CHECK_WORDS))
async def group_check_word(message: Message, ctx: AppContext) -> None:
    replied = message.reply_to_message
    if replied is None or replied.from_user is None:
        return
    await check_resolved(message, ctx, Resolved(replied.from_user.id, replied.from_user.username))


@router.message(F.chat.type == "private", F.forward_origin)
async def private_forward(message: Message, ctx: AppContext) -> None:
    origin = message.forward_origin
    sender = getattr(origin, "sender_user", None) if origin and origin.type == "user" else None
    if sender is None:
        await _reply(message, "Автор пересланного сообщения скрыт настройками приватности — проверить его нельзя.")
        return
    await ctx.db.touch_user(sender.id, sender.username)
    await check_resolved(message, ctx, Resolved(sender.id, sender.username))


@router.message(F.chat.type == "private", F.text, ~F.text.startswith("/"), ~F.via_bot)
async def private_text(message: Message, ctx: AppContext) -> None:
    ref = parse_ref(message.text, allow_bare=False)
    if ref is None:
        await _reply(message, "Пришлите @username, ссылку t.me/username или числовой id.")
        return
    await check_ref(message, ctx, ref)


# ───────────────────────── оценки 👍 / 👎 ─────────────────────────
@router.callback_query(F.data.regexp(r"^v:[ud]:\d+$"))
async def on_vote(cb: CallbackQuery, ctx: AppContext) -> None:
    _, direction, raw_id = cb.data.split(":")
    target = int(raw_id)
    if cb.from_user.id == target:
        await cb.answer("Нельзя оценивать самого себя", show_alert=True)
        return
    placed = await ctx.db.toggle_vote(target, cb.from_user.id, 1 if direction == "u" else -1)
    up, down = await ctx.db.votes_of(target)
    if isinstance(cb.message, Message):
        again = cb.message.chat.type != "private"
        try:
            await cb.message.edit_reply_markup(
                reply_markup=kb_card(ctx.bot_link, target, up, down, voting=True, again=again)
            )
        except TelegramBadRequest:
            pass
    await cb.answer("Голос учтён" if placed else "Голос снят")


# Нажатия на кнопки админ-панели от не-админов: тихо гасим «часики».
@router.callback_query(F.data.startswith("adm:"))
async def silent_admin_callbacks(cb: CallbackQuery) -> None:
    await cb.answer()
