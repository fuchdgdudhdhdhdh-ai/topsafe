from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from aiogram.webhook.aiohttp_server import SimpleRequestHandler
from aiohttp import web

from .config import BANNERS, Config, load_config
from .context import AppContext
from .db import Database
from .handlers import admin, inline, user
from .middlewares import TouchUserMiddleware
from .resolver import Resolver

log = logging.getLogger("topsafe")

WEBHOOK_PATH = "/webhook"

COMMANDS = [
    BotCommand(command="check", description="Проверить @username или id"),
    BotCommand(command="me", description="Проверить себя"),
    BotCommand(command="appeals", description="Принимающие апелляции"),
    BotCommand(command="green", description="Список гарантов"),
    BotCommand(command="stats", description="Статистика бота"),
    BotCommand(command="help", description="Список команд"),
]


def build_dispatcher(ctx: AppContext) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage(), ctx=ctx)
    touch = TouchUserMiddleware()
    dp.message.outer_middleware(touch)
    dp.callback_query.outer_middleware(touch)
    dp.inline_query.outer_middleware(touch)
    # Порядок важен: админка перехватывает свои состояния раньше пользовательских хендлеров.
    dp.include_router(admin.router)
    dp.include_router(inline.router)
    dp.include_router(user.router)
    return dp


def build_core(cfg: Config) -> tuple[Bot, Dispatcher, AppContext]:
    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    db = Database(cfg.database_url, cfg.owner_ids)
    resolver = Resolver(bot, db, cfg)
    ctx = AppContext(cfg, db, resolver)
    dp = build_dispatcher(ctx)
    return bot, dp, ctx


async def startup_core(bot: Bot, ctx: AppContext) -> None:
    await ctx.db.init()
    me = await bot.get_me()
    ctx.bot_username = me.username or ""
    api_id, api_hash = await ctx.db.get_api_credentials()
    if api_id is None or api_hash is None:
        api_id, api_hash = ctx.cfg.api_id, ctx.cfg.api_hash
    await ctx.resolver.configure(api_id, api_hash)
    await bot.set_my_commands(COMMANDS)
    log.info("Бот @%s запущен, владельцы: %s", ctx.bot_username, sorted(ctx.cfg.owner_ids))


async def shutdown_core(bot: Bot, ctx: AppContext) -> None:
    await ctx.resolver.stop()
    await ctx.db.close()
    await bot.session.close()


def create_web_app(cfg: Config) -> web.Application:
    bot, dp, ctx = build_core(cfg)

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "topsafe"})

    async def on_startup(_: web.Application) -> None:
        await startup_core(bot, ctx)
        await bot.set_webhook(
            f"{cfg.base_url}{WEBHOOK_PATH}",
            secret_token=cfg.webhook_secret,
            allowed_updates=dp.resolve_used_update_types(),
        )
        log.info("Webhook: %s%s", cfg.base_url, WEBHOOK_PATH)

    async def on_cleanup(_: web.Application) -> None:
        # Вебхук не снимаем: Render «будит» спящий сервис входящим запросом от Telegram.
        await shutdown_core(bot, ctx)

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_static("/banners/", path=BANNERS, show_index=False)
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=cfg.webhook_secret).register(app, path=WEBHOOK_PATH)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


async def run_polling(cfg: Config) -> None:
    bot, dp, ctx = build_core(cfg)
    await startup_core(bot, ctx)
    await bot.delete_webhook(drop_pending_updates=False)
    log.warning("BASE_URL не задан — режим polling (баннеры-превью работать не будут: нужен публичный адрес)")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await shutdown_core(bot, ctx)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    if cfg.base_url:
        web.run_app(create_web_app(cfg), host="0.0.0.0", port=cfg.port, print=None)
    else:
        asyncio.run(run_polling(cfg))


if __name__ == "__main__":
    main()
