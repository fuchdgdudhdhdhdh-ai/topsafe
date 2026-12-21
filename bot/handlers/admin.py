"""Админ-панель. Команда /admin работает только у админов: у остальных — тишина."""
from __future__ import annotations

import dataclasses
import logging
import unicodedata

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import BaseFilter, Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message, TelegramObject
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..cards import NO_PREVIEW, esc
from ..context import AppContext
from ..db import ScamRow
from ..emoji import SLOT_BY_KEY, SLOTS
from ..parsing import custom_emoji_id_from_message, parse_ref
from ..resolver import Resolved

log = logging.getLogger(__name__)

MAX_DESC = 1000
MAX_PROOFS = 1500


class IsAdmin(BaseFilter):
    async def __call__(self, event: TelegramObject, ctx: AppContext) -> bool:
        user = getattr(event, "from_user", None)
        return bool(user) and await ctx.db.is_admin(user.id)


class Flow(StatesGroup):
    scam_target = State()
    scam_desc = State()
    scam_proofs = State()
    scam_confirm = State()
    scam_del = State()
    gar_target = State()
    gar_desc = State()
    adm_target = State()
    stats_target = State()
    stats_values = State()
    emo_value = State()
    api_id = State()
    api_hash = State()


router = Router(name="admin")
# Для не-админов (и вне личных сообщений) все хендлеры ниже просто не срабатывают.
router.message.filter(IsAdmin(), F.chat.type == "private")
router.callback_query.filter(IsAdmin())


@router.message.outer_middleware()
async def leave_flow_on_command(handler, message: Message, data: dict):
    """Любая команда прерывает незаконченный ввод, а не сохраняется как описание."""
    if data.get("raw_state") and (message.text or "").startswith("/"):
        await data["state"].clear()
        data["raw_state"] = None  # фильтры состояний читают именно это значение
    return await handler(message, data)


# ───────────────────────── вспомогательное ─────────────────────────
def kb_from(builder: InlineKeyboardBuilder, *adjust: int) -> InlineKeyboardMarkup:
    builder.adjust(*adjust)
    return builder.as_markup()


def kb_cancel() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✖️ Отмена", callback_data="adm:home")
    return kb_from(b, 1)


def kb_back(target: str = "adm:home") -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="‹ Назад", callback_data=target)
    return kb_from(b, 1)


def home_text(ctx: AppContext, user_id: int) -> str:
    role = "Владелец" if ctx.db.is_owner(user_id) else "Администратор"
    return f"🛠 <b>Админ-панель {esc(ctx.cfg.brand)}</b>\nВаша роль: {role}\n\nВыберите действие:"


def home_kb(ctx: AppContext, user_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🚫 Занести в скам-базу", callback_data="adm:scam:add")
    b.button(text="🗑 Убрать из скам-базы", callback_data="adm:scam:del")
    b.button(text="✅ Гаранты", callback_data="adm:gar")
    b.button(text="👤 Статистика пользователя", callback_data="adm:userstats")
    if ctx.db.is_owner(user_id):
        b.button(text="👮 Администраторы", callback_data="adm:adm")
        b.button(text="😀 Премиум-эмодзи", callback_data="adm:emo")
        b.button(text="🔑 API Telegram", callback_data="adm:api")
    b.button(text="📊 Статистика", callback_data="adm:stats")
    return kb_from(b, 1, 1, 1, 1, 2, 1, 1) if ctx.db.is_owner(user_id) else kb_from(b, 1, 1, 1, 1, 1)


async def edit(cb: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    if not isinstance(cb.message, Message):  # сообщение слишком старое для редактирования
        return
    try:
        await cb.message.edit_text(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return
        await cb.message.answer(text, reply_markup=markup, link_preview_options=NO_PREVIEW)


async def show_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await edit(cb, home_text(ctx, cb.from_user.id), home_kb(ctx, cb.from_user.id))


async def read_target(message: Message, ctx: AppContext) -> Resolved | None:
    origin = message.forward_origin
    if origin is not None:
        sender = getattr(origin, "sender_user", None) if origin.type == "user" else None
        if sender is None:
            return None
        await ctx.db.touch_user(sender.id, sender.username)
        return Resolved(sender.id, sender.username)
    ref = parse_ref(message.text, allow_bare=True)
    if ref is None:
        return None
    return await ctx.resolver.resolve(ref)


def target_error(ctx: AppContext) -> str:
    text = (
        "Не удалось определить пользователя. Пришлите @username, ссылку t.me/…, числовой id "
        "или перешлите сообщение этого человека."
    )
    if not ctx.resolver.has_mtproto:
        text += (
            "\n\nПодсказка: сейчас @username находится только у тех, кто уже писал боту. "
            "Для поиска любых аккаунтов задайте API_ID и API_HASH, либо присылайте числовой id."
        )
    return text


# ───────────────────────── вход и навигация ─────────────────────────
@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await message.answer(home_text(ctx, message.from_user.id), reply_markup=home_kb(ctx, message.from_user.id))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await message.answer(home_text(ctx, message.from_user.id), reply_markup=home_kb(ctx, message.from_user.id))


@router.message(Command("emojiids"))
async def cmd_emojiids(message: Message, command: CommandObject, bot: Bot, ctx: AppContext) -> None:
    """Экспорт ID кастомных эмодзи из набора или из сообщения, на которое ответили."""
    if not ctx.db.is_owner(message.from_user.id):
        return

    import re

    raw = (command.args or "").strip()
    ids: list[str] = []
    labels: dict[str, str] = {}
    source = "сообщения"

    if raw:
        match = re.search(r"(?:https?://)?t\.me/addemoji/([A-Za-z0-9_]+)", raw)
        set_name = match.group(1) if match else raw.strip().strip("/")
        set_name = set_name.split("/")[-1]
        try:
            sticker_set = await bot.get_sticker_set(set_name)
        except TelegramAPIError as e:
            await message.answer(
                "Не удалось открыть набор эмодзи. Пришлите ссылку вида "
                "<code>https://t.me/addemoji/ИМЯ_НАБОРА</code> или проверьте его имя.\n"
                f"<code>{esc(str(e)[:500])}</code>"
            )
            return
        for sticker in sticker_set.stickers:
            emoji_id = getattr(sticker, "custom_emoji_id", None)
            if emoji_id:
                ids.append(str(emoji_id))
                labels[str(emoji_id)] = getattr(sticker, "emoji", None) or "—"
        source = f"набора {set_name}"
    elif message.reply_to_message:
        target = message.reply_to_message
        entities = list(target.entities or []) + list(target.caption_entities or [])
        ids = [
            str(entity.custom_emoji_id)
            for entity in entities
            if entity.type == "custom_emoji" and entity.custom_emoji_id
        ]
        source = "сообщения, на которое дан ответ"
    else:
        ids = list(ctx.db.emoji.values())
        for key, emoji_id in ctx.db.emoji.items():
            slot = SLOT_BY_KEY.get(key)
            labels[emoji_id] = slot.fallback if slot else "—"
        source = "слотов Premium-эмодзи, настроенных в TopSafe"

    ids = list(dict.fromkeys(ids))
    if not ids:
        await message.answer(
            "Не нашёл кастомных эмодзи.\n"
            "Варианты:\n"
            "• ответьте командой <code>/emojiids</code> на сообщение с Premium-эмодзи;\n"
            "• или укажите набор: <code>/emojiids https://t.me/addemoji/ИМЯ_НАБОРА</code>."
        )
        return

    # Проверяем ID через Bot API небольшими пачками; один неверный ID не ломает весь экспорт.
    valid: list[str] = []
    for start in range(0, len(ids), 200):
        batch = ids[start:start + 200]
        try:
            stickers = await bot.get_custom_emoji_stickers(batch)
            valid.extend(str(s.custom_emoji_id) for s in stickers if s.custom_emoji_id)
            for sticker in stickers:
                if sticker.custom_emoji_id and sticker.emoji:
                    labels[str(sticker.custom_emoji_id)] = sticker.emoji
        except TelegramAPIError as e:
            log.warning("getCustomEmojiStickers failed during /emojiids: %s", e)

    valid = list(dict.fromkeys(valid))
    if not valid:
        await message.answer(
            "ID извлечены, но Telegram не подтвердил их через getCustomEmojiStickers. "
            "Проверьте, что набор публичный и ID ещё действительны."
        )
        return

    lines = [f"{labels.get(emoji_id, '—')}  {emoji_id}" for emoji_id in valid]
    payload = "\n".join(lines)
    file = BufferedInputFile(payload.encode("utf-8"), filename="topsafe_emoji_ids.txt")
    await message.answer_document(
        file,
        caption=(
            f"✅ Найдено и проверено ID: <b>{len(valid)}</b>\n"
            f"Источник: {esc(source)}. Отправь мне этот файл."
        ),
    )
    if len(payload) <= 3500:
        await message.answer(f"<code>{esc(chr(10).join(valid))}</code>")


@router.callback_query(F.data == "adm:home")
async def cb_home(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await show_home(cb, ctx)
    await cb.answer()


@router.callback_query(F.data == "adm:stats")
async def cb_stats(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    s = await ctx.db.stats()
    await edit(
        cb,
        f"📊 <b>Статистика {esc(ctx.cfg.brand)}</b>\n\n"
        f"Пользователей видел: {s['users']}\n"
        f"Проверок выполнено: {s['checks']}\n"
        f"Скамеров в базе: {s['scammers']}\n"
        f"Гарантов: {s['guarantors']}\n"
        f"Администраторов: {s['admins']}\n"
        f"Поиск по @username любых аккаунтов: {'включён' if ctx.resolver.has_mtproto else 'выключен (нет API_ID/API_HASH)'}",
        kb_back(),
    )
    await cb.answer()


# ───────────────────────── редактирование статистики пользователя ─────────────────────────
@router.callback_query(F.data == "adm:userstats")
async def cb_userstats(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Flow.stats_target)
    await edit(
        cb,
        "👤 <b>Статистика пользователя</b>\n\nПришлите @username, ссылку t.me/… или числовой Telegram ID.",
        kb_cancel(),
    )
    await cb.answer()


@router.message(StateFilter(Flow.stats_target), F.text)
async def st_stats_target(message: Message, state: FSMContext, ctx: AppContext) -> None:
    res = await read_target(message, ctx)
    if res is None:
        await message.answer(target_error(ctx), reply_markup=kb_cancel())
        return
    await state.update_data(target=res.user_id)
    await state.set_state(Flow.stats_values)
    p = await ctx.db.profile(res.user_id, bump=False)
    label = await ctx.label(res.user_id)
    await message.answer(
        f"Пользователь: <b>{esc(label)}</b> [<code>{res.user_id}</code>]\n"
        f"Сейчас: поисков — <b>{p.lookups}</b>, лайков — <b>{p.up}</b>, дизлайков — <b>{p.down}</b>.\n\n"
        "Пришлите три целых неотрицательных числа через пробел в порядке: "
        "<b>поиски лайки дизлайки</b>. Например: <code>25 10 2</code>.",
        reply_markup=kb_cancel(),
    )


@router.message(StateFilter(Flow.stats_values), F.text)
async def st_stats_values(message: Message, state: FSMContext, ctx: AppContext) -> None:
    import re
    raw = message.text.strip()
    if not re.fullmatch(r"\d+\s+\d+\s+\d+", raw):
        await message.answer(
            "Нужно отправить ровно три неотрицательных целых числа через пробел: поиски лайки дизлайки.",
            reply_markup=kb_cancel(),
        )
        return
    searches, likes, dislikes = map(int, raw.split())
    if max(searches, likes, dislikes) > 2_000_000_000:
        await message.answer("Слишком большое значение. Максимум — 2 000 000 000.", reply_markup=kb_cancel())
        return
    target = int((await state.get_data())["target"])
    await ctx.db.set_user_stats(target, searches, likes, dislikes)
    await state.clear()
    p = await ctx.db.profile(target, bump=False)
    label = await ctx.label(target)
    await message.answer(
        f"✅ <b>Статистика обновлена</b>\n"
        f"Пользователь: {esc(label)} [<code>{target}</code>]\n"
        f"Поиски: <b>{p.lookups}</b>\nЛайки: <b>{p.up}</b>\nДизлайки: <b>{p.down}</b>",
        reply_markup=home_kb(ctx, message.from_user.id),
    )


# ───────────────────────── скам-база: добавить ─────────────────────────
@router.callback_query(F.data == "adm:scam:add")
async def cb_scam_add(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Flow.scam_target)
    await edit(
        cb,
        "🚫 <b>Занесение в скам-базу</b>\n\nШаг 1 из 3. Пришлите @username, ссылку t.me/…, "
        "числовой id или перешлите сообщение скамера.",
        kb_cancel(),
    )
    await cb.answer()


@router.message(StateFilter(Flow.scam_target))
async def st_scam_target(message: Message, state: FSMContext, ctx: AppContext) -> None:
    res = await read_target(message, ctx)
    if res is None:
        await message.answer(target_error(ctx), reply_markup=kb_cancel())
        return
    if await ctx.db.is_admin(res.user_id):
        await message.answer("Администратора или владельца нельзя занести в скам-базу.", reply_markup=kb_cancel())
        return
    await state.update_data(target=res.user_id)
    await state.set_state(Flow.scam_desc)
    label = await ctx.label(res.user_id)
    await message.answer(
        f"Цель: <b>{esc(label)}</b> [<code>{res.user_id}</code>]\n\n"
        f"Шаг 2 из 3. Напишите <b>описание</b>: за что человек вносится в базу.",
        reply_markup=kb_cancel(),
    )


@router.message(StateFilter(Flow.scam_desc), F.text)
async def st_scam_desc(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if not text or len(text) > MAX_DESC:
        await message.answer(f"Описание должно быть от 1 до {MAX_DESC} символов.", reply_markup=kb_cancel())
        return
    await state.update_data(desc=text)
    await state.set_state(Flow.scam_proofs)
    await message.answer(
        "Шаг 3 из 3. Пришлите <b>доказательства</b>: ссылки на пруфы (пост в канале, скриншоты на хостинге) "
        "или текст.\nОтправьте «-», чтобы пропустить.",
        reply_markup=kb_cancel(),
    )


@router.message(StateFilter(Flow.scam_proofs), F.text)
async def st_scam_proofs(message: Message, state: FSMContext, ctx: AppContext) -> None:
    text = message.text.strip()
    if len(text) > MAX_PROOFS:
        await message.answer(f"Слишком длинно: максимум {MAX_PROOFS} символов.", reply_markup=kb_cancel())
        return
    proofs = None if text in {"-", "—", ""} else text
    data = await state.get_data()
    target = int(data["target"])
    await state.update_data(proofs=proofs)
    await state.set_state(Flow.scam_confirm)

    p = await ctx.db.profile(target, bump=False)
    preview = dataclasses.replace(p, scam=ScamRow(data["desc"], proofs))
    b = InlineKeyboardBuilder()
    b.button(text="✅ Сохранить", callback_data="adm:scam:save")
    b.button(text="✖️ Отмена", callback_data="adm:home")
    await message.answer("👀 <b>Предпросмотр карточки</b> — так её увидят пользователи:", link_preview_options=NO_PREVIEW)
    await ctx.send_card(message.answer, preview, count=p.lookups, reply_markup=kb_from(b, 2))


@router.callback_query(F.data == "adm:scam:save", StateFilter(Flow.scam_confirm))
async def cb_scam_save(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    data = await state.get_data()
    target = int(data["target"])
    await ctx.db.add_scammer(target, data["desc"], data.get("proofs"), cb.from_user.id)
    await ctx.db.remove_guarantor(target)  # скамер не может быть гарантом
    await state.clear()
    if cb.message is not None:
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        label = await ctx.label(target)
        await cb.message.answer(
            f"✅ <b>{esc(label)}</b> [<code>{target}</code>] занесён в скам-базу.",
            reply_markup=home_kb(ctx, cb.from_user.id),
        )
    await cb.answer("Сохранено")


@router.callback_query(F.data == "adm:scam:save")
async def cb_scam_save_stale(cb: CallbackQuery, ctx: AppContext) -> None:
    await cb.answer("Сессия устарела — начните заново", show_alert=True)
    await show_home(cb, ctx)


# ───────────────────────── скам-база: удалить ─────────────────────────
@router.callback_query(F.data == "adm:scam:del")
async def cb_scam_del(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Flow.scam_del)
    await edit(
        cb,
        "🗑 <b>Удаление из скам-базы</b>\n\nПришлите @username, ссылку, числовой id или перешлите сообщение пользователя.",
        kb_cancel(),
    )
    await cb.answer()


@router.message(StateFilter(Flow.scam_del))
async def st_scam_del(message: Message, state: FSMContext, ctx: AppContext) -> None:
    res = await read_target(message, ctx)
    if res is None:
        await message.answer(target_error(ctx), reply_markup=kb_cancel())
        return
    removed = await ctx.db.remove_scammer(res.user_id)
    await state.clear()
    label = await ctx.label(res.user_id)
    text = (
        f"✅ <b>{esc(label)}</b> убран из скам-базы."
        if removed
        else f"<b>{esc(label)}</b> [<code>{res.user_id}</code>] не найден в скам-базе."
    )
    await message.answer(text, reply_markup=home_kb(ctx, message.from_user.id))


# ───────────────────────── гаранты ─────────────────────────
async def gar_screen(ctx: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    items = await ctx.db.list_guarantors()
    names = await ctx.db.usernames_map(uid for uid, _ in items)
    lines = ["✅ <b>Гаранты</b>", ""]
    b = InlineKeyboardBuilder()
    if not items:
        lines.append("Список пуст.")
    for i, (uid, desc) in enumerate(items, 1):
        who = f"@{esc(names[uid][0])}" if names[uid] else f'<a href="tg://user?id={uid}">ID {uid}</a>'
        short = desc if not desc or len(desc) <= 60 else desc[:60] + "…"
        if sum(map(len, lines)) < 3500:
            lines.append(f"{i}. {who}" + (f" — {esc(short)}" if short else ""))
        b.button(text=f"❌ {'@' + names[uid][0] if names[uid] else uid}", callback_data=f"adm:gar:rm:{uid}")
    b.button(text="➕ Добавить гаранта", callback_data="adm:gar:add")
    b.button(text="‹ Назад", callback_data="adm:home")
    rows = [1] * (len(items) + 2)
    return "\n".join(lines), kb_from(b, *rows)


@router.callback_query(F.data == "adm:gar")
async def cb_gar(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    text, kb = await gar_screen(ctx)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^adm:gar:rm:\d+$"))
async def cb_gar_rm(cb: CallbackQuery, ctx: AppContext) -> None:
    uid = int(cb.data.rsplit(":", 1)[1])
    await ctx.db.remove_guarantor(uid)
    text, kb = await gar_screen(ctx)
    await edit(cb, text, kb)
    await cb.answer("Гарант удалён")


@router.callback_query(F.data == "adm:gar:add")
async def cb_gar_add(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Flow.gar_target)
    await edit(
        cb,
        "✅ <b>Добавление гаранта</b>\n\nПришлите @username, ссылку, числовой id или перешлите сообщение гаранта.",
        kb_cancel(),
    )
    await cb.answer()


@router.message(StateFilter(Flow.gar_target))
async def st_gar_target(message: Message, state: FSMContext, ctx: AppContext) -> None:
    res = await read_target(message, ctx)
    if res is None:
        await message.answer(target_error(ctx), reply_markup=kb_cancel())
        return
    if await ctx.db.get_scammer(res.user_id):
        await message.answer("Этот пользователь в скам-базе. Сначала уберите его оттуда.", reply_markup=kb_cancel())
        return
    await state.update_data(target=res.user_id)
    await state.set_state(Flow.gar_desc)
    label = await ctx.label(res.user_id)
    await message.answer(
        f"Гарант: <b>{esc(label)}</b> [<code>{res.user_id}</code>]\n\n"
        "Напишите короткое описание (условия, комиссия, ссылка на отзывы) или «-», чтобы пропустить.",
        reply_markup=kb_cancel(),
    )


@router.message(StateFilter(Flow.gar_desc), F.text)
async def st_gar_desc(message: Message, state: FSMContext, ctx: AppContext) -> None:
    text = message.text.strip()
    if len(text) > MAX_DESC:
        await message.answer(f"Слишком длинно: максимум {MAX_DESC} символов.", reply_markup=kb_cancel())
        return
    desc = None if text in {"-", "—", ""} else text
    data = await state.get_data()
    target = int(data["target"])
    await ctx.db.add_guarantor(target, desc, message.from_user.id)
    await state.clear()
    text_out, kb = await gar_screen(ctx)
    label = await ctx.label(target)
    await message.answer(f"✅ <b>{esc(label)}</b> добавлен в гаранты.")
    await message.answer(text_out, reply_markup=kb)


# ───────────────────────── администраторы (только владелец) ─────────────────────────
async def require_owner(cb: CallbackQuery, ctx: AppContext) -> bool:
    if ctx.db.is_owner(cb.from_user.id):
        return True
    await cb.answer("Только для владельца", show_alert=True)
    return False


async def adm_screen(ctx: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    admin_ids = await ctx.db.list_admins()
    owners = sorted(ctx.db.owner_ids)
    names = await ctx.db.usernames_map(owners + admin_ids)

    def who(uid: int) -> str:
        return f"@{esc(names[uid][0])}" if names[uid] else f'<a href="tg://user?id={uid}">ID {uid}</a>'

    lines = ["👮 <b>Администраторы</b>", "", "<b>Владельцы</b> (из настроек сервера):"]
    lines += [f"• {who(u)}" for u in owners]
    lines += ["", "<b>Администраторы:</b>"]
    b = InlineKeyboardBuilder()
    if not admin_ids:
        lines.append("пока нет")
    for uid in admin_ids:
        lines.append(f"• {who(uid)}")
        b.button(text=f"❌ {'@' + names[uid][0] if names[uid] else uid}", callback_data=f"adm:adm:rm:{uid}")
    b.button(text="➕ Добавить администратора", callback_data="adm:adm:add")
    b.button(text="‹ Назад", callback_data="adm:home")
    return "\n".join(lines), kb_from(b, *([1] * (len(admin_ids) + 2)))


@router.callback_query(F.data == "adm:adm")
async def cb_adm(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await state.clear()
    text, kb = await adm_screen(ctx)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^adm:adm:rm:\d+$"))
async def cb_adm_rm(cb: CallbackQuery, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await ctx.db.remove_admin(int(cb.data.rsplit(":", 1)[1]))
    text, kb = await adm_screen(ctx)
    await edit(cb, text, kb)
    await cb.answer("Администратор удалён")


@router.callback_query(F.data == "adm:adm:add")
async def cb_adm_add(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await state.clear()
    await state.set_state(Flow.adm_target)
    await edit(
        cb,
        "👮 <b>Добавление администратора</b>\n\nПришлите @username, ссылку, числовой id или перешлите сообщение человека.\n"
        "Администратор сможет заносить в скам-базу и управлять гарантами.",
        kb_cancel(),
    )
    await cb.answer()


@router.message(StateFilter(Flow.adm_target))
async def st_adm_target(message: Message, state: FSMContext, ctx: AppContext) -> None:
    if not ctx.db.is_owner(message.from_user.id):
        await state.clear()
        return
    res = await read_target(message, ctx)
    if res is None:
        await message.answer(target_error(ctx), reply_markup=kb_cancel())
        return
    if await ctx.db.get_scammer(res.user_id):
        await message.answer("Этот пользователь в скам-базе. Сначала уберите его оттуда.", reply_markup=kb_cancel())
        return
    await ctx.db.add_admin(res.user_id, message.from_user.id)
    await state.clear()
    label = await ctx.label(res.user_id)
    text, kb = await adm_screen(ctx)
    await message.answer(f"✅ <b>{esc(label)}</b> [<code>{res.user_id}</code>] теперь администратор.")
    await message.answer(text, reply_markup=kb)



# ───────────────────────── API Telegram (только владелец) ─────────────────────────
def api_screen(has_id: bool, has_hash: bool) -> tuple[str, InlineKeyboardMarkup]:
    b = InlineKeyboardBuilder()
    b.button(text="✏️ Ввести / изменить API ID и Hash", callback_data="adm:api:set")
    if has_id or has_hash:
        b.button(text="🗑 Удалить API-настройки", callback_data="adm:api:clear")
    b.button(text="‹ Назад", callback_data="adm:home")
    status = "настроены" if has_id and has_hash else "не настроены"
    return (
        "🔑 <b>Настройки Telegram API</b>\n\n"
        f"API ID: {'✅ задан' if has_id else '❌ не задан'}\n"
        f"API Hash: {'✅ задан' if has_hash else '❌ не задан'}\n\n"
        f"Статус: {status}. Значения не показываются в панели.\n"
        "Пришлите API ID, затем API Hash. Сообщения с ключами бот постарается удалить.",
        kb_from(b, *([1] * (3 if has_id or has_hash else 2))),
    )


@router.callback_query(F.data == "adm:api")
async def cb_api(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await state.clear()
    api_id, api_hash = await ctx.db.get_api_credentials()
    text, kb = api_screen(api_id is not None, api_hash is not None)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data == "adm:api:set")
async def cb_api_set(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await state.clear()
    await state.set_state(Flow.api_id)
    await edit(cb, "Пришлите <b>API ID</b> (только цифры).", kb_cancel())
    await cb.answer()


@router.message(StateFilter(Flow.api_id), F.text)
async def st_api_id(message: Message, state: FSMContext, ctx: AppContext) -> None:
    if not ctx.db.is_owner(message.from_user.id):
        await state.clear()
        return
    raw = "".join(ch for ch in message.text.strip() if not unicodedata.category(ch).startswith("C"))
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    if not raw.isdigit() or len(raw) > 12:
        await message.answer("API ID должен содержать только цифры. Попробуйте ещё раз.", reply_markup=kb_cancel())
        return
    await state.update_data(api_id=int(raw))
    await state.set_state(Flow.api_hash)
    await message.answer("Теперь пришлите <b>API Hash</b> (32 символа). Сообщение будет удалено.")
    

@router.message(StateFilter(Flow.api_hash), F.text)
async def st_api_hash(message: Message, state: FSMContext, ctx: AppContext) -> None:
    if not ctx.db.is_owner(message.from_user.id):
        await state.clear()
        return
    raw = "".join(ch for ch in message.text.strip() if not unicodedata.category(ch).startswith("C"))
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    import re
    if not re.fullmatch(r"[0-9a-fA-F]{32}", raw):
        await message.answer("API Hash должен состоять из 32 шестнадцатеричных символов. Пришлите ещё раз.", reply_markup=kb_cancel())
        return
    data = await state.get_data()
    api_id = int(data["api_id"])
    await ctx.db.set_api_credentials(api_id, raw)
    await ctx.resolver.configure(api_id, raw)
    await state.clear()
    if ctx.resolver.has_mtproto:
        result = "✅ Telethon подключён. Поиск по @username любых аккаунтов включён."
    else:
        result = "⚠️ Данные сохранены, но Telethon не подключился. Проверьте API ID/Hash и подробности в Render Logs."
    api_id_saved, api_hash_saved = await ctx.db.get_api_credentials()
    text, kb = api_screen(api_id_saved is not None, api_hash_saved is not None)
    await message.answer(result)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "adm:api:clear")
async def cb_api_clear(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await state.clear()
    await ctx.db.clear_api_credentials()
    await ctx.resolver.configure(None, None)
    text, kb = api_screen(False, False)
    await edit(cb, text, kb)
    await cb.answer("API-настройки удалены")


# ───────────────────────── премиум-эмодзи (только владелец) ─────────────────────────
def emo_screen(ctx: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        "😀 <b>Премиум-эмодзи</b>\n\n"
        "Выберите слот и пришлите ID кастомного эмодзи (число) — или просто отправьте само премиум-эмодзи, "
        "ID я возьму сам.\n"
        "✅ — ID задан, ▫️ — пока обычный эмодзи.\n\n"
        "ℹ️ Премиум-эмодзи в сообщениях бота показываются, только если у владельца бота есть Telegram Premium. "
        "Без него вместо них видны обычные."
    )
    b = InlineKeyboardBuilder()
    for slot in SLOTS:
        mark = "✅" if slot.key in ctx.db.emoji else "▫️"
        b.button(text=f"{mark} {slot.fallback} {slot.title}", callback_data=f"adm:emo:s:{slot.key}")
    b.button(text="‹ Назад", callback_data="adm:home")
    return text, kb_from(b, *([1] * (len(SLOTS) + 1)))


@router.callback_query(F.data == "adm:emo")
async def cb_emo(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await state.clear()
    text, kb = emo_screen(ctx)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^adm:emo:s:[a-z]+$"))
async def cb_emo_slot(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    key = cb.data.rsplit(":", 1)[1]
    slot = SLOT_BY_KEY.get(key)
    if slot is None:
        await cb.answer()
        return
    await state.clear()
    await state.set_state(Flow.emo_value)
    await state.update_data(slot=key)
    current = ctx.db.emoji.get(key)
    b = InlineKeyboardBuilder()
    if current:
        b.button(text="🗑 Сбросить слот", callback_data=f"adm:emo:c:{key}")
    b.button(text="‹ Назад", callback_data="adm:emo")
    await edit(
        cb,
        f"Слот: {slot.fallback} <b>{esc(slot.title)}</b>\n"
        f"Сейчас: {('<code>' + current + '</code>') if current else 'обычный эмодзи'}\n\n"
        "Пришлите ID премиум-эмодзи (число) или само премиум-эмодзи.",
        kb_from(b, 1),
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^adm:emo:c:[a-z]+$"))
async def cb_emo_clear(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    if not await require_owner(cb, ctx):
        return
    await state.clear()
    await ctx.db.clear_emoji(cb.data.rsplit(":", 1)[1])
    text, kb = emo_screen(ctx)
    await edit(cb, text, kb)
    await cb.answer("Слот сброшен")


@router.message(StateFilter(Flow.emo_value))
async def st_emo_value(message: Message, state: FSMContext, ctx: AppContext, bot: Bot) -> None:
    if not ctx.db.is_owner(message.from_user.id):
        await state.clear()
        return
    key = (await state.get_data()).get("slot", "")
    slot = SLOT_BY_KEY.get(key)
    if slot is None:
        await state.clear()
        return

    emoji_id = custom_emoji_id_from_message(message)
    if emoji_id is None:
        raw = (message.text or "").strip()
        if raw.isdigit() and 5 <= len(raw) <= 30:
            emoji_id = raw
    if emoji_id is None:
        await message.answer(
            "Нужен числовой ID или сообщение с премиум-эмодзи. Попробуйте ещё раз.",
            reply_markup=kb_back("adm:emo"),
        )
        return

    try:
        stickers = await bot.get_custom_emoji_stickers([emoji_id])
    except TelegramAPIError:
        stickers = []
    if not stickers:
        await message.answer("Эмодзи с таким ID не найдено в Telegram. Проверьте ID.", reply_markup=kb_back("adm:emo"))
        return

    await ctx.db.set_emoji(key, emoji_id)
    await state.clear()
    sample = f'<tg-emoji emoji-id="{emoji_id}">{slot.fallback}</tg-emoji>'
    try:
        await message.answer(f"{sample} — слот «{esc(slot.title)}» сохранён.")
    except TelegramBadRequest:
        await message.answer(f"Слот «{esc(slot.title)}» сохранён (ID <code>{emoji_id}</code>).")
    text, kb = emo_screen(ctx)
    await message.answer(text, reply_markup=kb)


# ───────────────────────── запасной хендлер ─────────────────────────
@router.message(StateFilter(Flow))
async def st_unexpected(message: Message) -> None:
    await message.answer("Ожидается текстовое сообщение. Нажмите «Отмена» или отправьте /cancel.", reply_markup=kb_cancel())
