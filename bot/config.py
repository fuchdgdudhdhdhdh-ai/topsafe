from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
BANNERS = ASSETS / "banners"


def _parse_ids(raw: str) -> frozenset[int]:
    out: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.isdigit():
            out.add(int(part))
    return frozenset(out)


@dataclass(frozen=True)
class Config:
    bot_token: str
    owner_ids: frozenset[int]
    base_url: str  # публичный https-адрес сервиса; пусто -> режим polling
    webhook_secret: str
    database_url: str
    brand: str
    banner_version: str
    api_id: int | None
    api_hash: str | None
    port: int
    fragment_custom_emoji: bool = False


def load_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Не задана переменная окружения BOT_TOKEN")

    owners = _parse_ids(os.getenv("OWNER_IDS") or os.getenv("OWNER_ID") or "")
    if not owners:
        raise SystemExit("Не задана переменная окружения OWNER_IDS (ваш числовой Telegram id)")

    base_url = (os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")

    secret = os.getenv("WEBHOOK_SECRET", "").strip()
    if not secret:
        secret = hashlib.sha256(("topsafe-webhook:" + token).encode()).hexdigest()[:48]

    database_url = os.getenv("DATABASE_URL", "").strip() or f"sqlite+aiosqlite:///{ROOT / 'data' / 'topsafe.db'}"

    api_id_raw = os.getenv("API_ID", "").strip()
    api_hash_raw = os.getenv("API_HASH", "").strip()

    # Безопасная диагностика: секретные значения не попадают в логи.
    print("========== API DEBUG ==========")
    print("API_ID exists:", bool(api_id_raw))
    print("API_ID numeric:", api_id_raw.isdigit())
    print("API_ID length:", len(api_id_raw))
    print("API_HASH exists:", bool(api_hash_raw))
    print("API_HASH length:", len(api_hash_raw))
    print("===============================")

    api_hash = api_hash_raw or None

    return Config(
        bot_token=token,
        owner_ids=owners,
        base_url=base_url,
        webhook_secret=secret,
        database_url=database_url,
        brand=os.getenv("BRAND_NAME", "SafeBase").strip() or "SafeBase",
        banner_version=os.getenv("BANNER_VERSION", "1").strip() or "1",
        api_id=int(api_id_raw) if api_id_raw.isdigit() else None,
        api_hash=api_hash,
        port=int(os.getenv("PORT", "10000")),
        fragment_custom_emoji=os.getenv("FRAGMENT_CUSTOM_EMOJI", "").strip().lower() in {"1", "true", "yes", "on"},
    )
