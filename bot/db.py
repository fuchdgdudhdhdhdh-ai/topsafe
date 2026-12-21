"""Хранилище: SQLAlchemy (async). SQLite по умолчанию, PostgreSQL — через DATABASE_URL."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from sqlalchemy import (
    BigInteger,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    and_,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from .emoji import DEFAULT_EMOJI_IDS

metadata = MetaData()

seen_users = Table(
    "seen_users",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=False),
    Column("first_seen", BigInteger, nullable=False),
)
usernames = Table(
    "usernames",
    metadata,
    Column("username", String(64), primary_key=True),  # в нижнем регистре
    Column("display", String(64), nullable=False),
    Column("user_id", BigInteger, nullable=False, index=True),
    Column("seen_at", BigInteger, nullable=False),
)
scammers = Table(
    "scammers",
    metadata,
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("description", Text, nullable=False),
    Column("proofs", Text, nullable=True),
    Column("added_by", BigInteger, nullable=False),
    Column("added_at", BigInteger, nullable=False),
)
admins = Table(
    "admins",
    metadata,
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("added_by", BigInteger, nullable=False),
    Column("added_at", BigInteger, nullable=False),
)
guarantors = Table(
    "guarantors",
    metadata,
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("description", Text, nullable=True),
    Column("added_by", BigInteger, nullable=False),
    Column("added_at", BigInteger, nullable=False),
)
lookups = Table(
    "lookups",
    metadata,
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("cnt", BigInteger, nullable=False, default=0),
)
votes = Table(
    "votes",
    metadata,
    Column("target_id", BigInteger, primary_key=True, autoincrement=False),
    Column("voter_id", BigInteger, primary_key=True, autoincrement=False),
    Column("value", Integer, nullable=False),
)
vote_adjustments = Table(
    "vote_adjustments",
    metadata,
    Column("target_id", BigInteger, primary_key=True, autoincrement=False),
    Column("up", BigInteger, nullable=False, default=0),
    Column("down", BigInteger, nullable=False, default=0),
)
emoji_slots = Table(
    "emoji_slots",
    metadata,
    Column("slot", String(32), primary_key=True),
    Column("emoji_id", String(40), nullable=False),
)
app_settings = Table(
    "app_settings",
    metadata,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)


# ───────────────────────── модели ─────────────────────────
@dataclass(frozen=True)
class ScamRow:
    description: str
    proofs: str | None
    added_by: int = 0
    added_at: int = 0


@dataclass(frozen=True)
class GuarRow:
    description: str | None
    added_by: int = 0
    added_at: int = 0


@dataclass(frozen=True)
class Profile:
    user_id: int
    usernames: tuple[str, ...]
    scam: ScamRow | None
    is_admin: bool
    is_owner: bool
    guarantor: GuarRow | None
    lookups: int
    up: int
    down: int


# ───────────────────────── engine ─────────────────────────
def make_engine(url: str) -> AsyncEngine:
    u = make_url(url)
    connect_args: dict = {}
    kwargs: dict = {}
    name = u.drivername

    if name.startswith("sqlite"):
        u = u.set(drivername="sqlite+aiosqlite")
        if u.database and u.database != ":memory:":
            Path(u.database).parent.mkdir(parents=True, exist_ok=True)
    elif name.startswith("postgres"):
        u = u.set(drivername="postgresql+asyncpg")
        query = dict(u.query)
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)
        u = u.set(query=query)
        if sslmode and sslmode != "disable":
            connect_args["ssl"] = sslmode if sslmode in ("require", "verify-ca", "verify-full") else "require"
        kwargs.update(pool_pre_ping=True, pool_recycle=300, pool_size=5, max_overflow=5)

    return create_async_engine(u, connect_args=connect_args, **kwargs)


async def _put(conn: AsyncConnection, table: Table, pk: dict, values: dict) -> None:
    """upsert без диалектных расширений: update, а если строки нет — insert."""
    cond = and_(*[table.c[k] == v for k, v in pk.items()])
    res = await conn.execute(update(table).where(cond).values(**values))
    if res.rowcount == 0:
        try:
            async with conn.begin_nested():
                await conn.execute(insert(table).values(**pk, **values))
        except IntegrityError:
            await conn.execute(update(table).where(cond).values(**values))


class Database:
    def __init__(self, url: str, owner_ids: Iterable[int]) -> None:
        self.engine = make_engine(url)
        self.owner_ids = frozenset(owner_ids)
        self.emoji: dict[str, str] = dict(DEFAULT_EMOJI_IDS)
        self._touched: dict[int, str | None] = {}

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(metadata.create_all)
            rows = (await conn.execute(select(emoji_slots))).all()
        self.emoji = {**DEFAULT_EMOJI_IDS, **{r.slot: r.emoji_id for r in rows}}

    async def close(self) -> None:
        await self.engine.dispose()

    async def get_api_credentials(self) -> tuple[int | None, str | None]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(select(app_settings.c.key, app_settings.c.value).where(
                app_settings.c.key.in_(["api_id", "api_hash"])
            ))).all()
        values = {str(k): str(v) for k, v in rows}
        raw_id = values.get("api_id", "")
        return (int(raw_id) if raw_id.isdigit() else None, values.get("api_hash") or None)

    async def set_api_credentials(self, api_id: int, api_hash: str) -> None:
        async with self.engine.begin() as conn:
            await _put(conn, app_settings, {"key": "api_id"}, {"value": str(api_id)})
            await _put(conn, app_settings, {"key": "api_hash"}, {"value": api_hash})

    async def clear_api_credentials(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(delete(app_settings).where(app_settings.c.key.in_(["api_id", "api_hash"])))

    # ── пользователи и юзернеймы ──
    async def touch_user(self, user_id: int, username: str | None) -> None:
        if self._touched.get(user_id, "\0") == username:
            return
        now = int(time.time())
        async with self.engine.begin() as conn:
            exists = (await conn.execute(select(seen_users.c.id).where(seen_users.c.id == user_id))).first()
            if exists is None:
                try:
                    async with conn.begin_nested():
                        await conn.execute(insert(seen_users).values(id=user_id, first_seen=now))
                except IntegrityError:
                    pass
            if username:
                await _put(
                    conn,
                    usernames,
                    {"username": username.lower()},
                    {"display": username, "user_id": user_id, "seen_at": now},
                )
        if len(self._touched) > 50_000:
            self._touched.clear()
        self._touched[user_id] = username

    async def find_user_by_username(self, username: str) -> int | None:
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(select(usernames.c.user_id).where(usernames.c.username == username.lower()))
            ).first()
        return int(row[0]) if row else None

    async def usernames_of(self, user_id: int) -> list[str]:
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(usernames.c.display)
                    .where(usernames.c.user_id == user_id)
                    .order_by(usernames.c.seen_at.desc())
                )
            ).all()
        return [r[0] for r in rows]

    async def usernames_map(self, ids: Iterable[int]) -> dict[int, list[str]]:
        ids = list(set(ids))
        out: dict[int, list[str]] = {i: [] for i in ids}
        if not ids:
            return out
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(usernames.c.user_id, usernames.c.display)
                    .where(usernames.c.user_id.in_(ids))
                    .order_by(usernames.c.seen_at.desc())
                )
            ).all()
        for uid, display in rows:
            out[int(uid)].append(display)
        return out

    # ── роли ──
    def is_owner(self, user_id: int) -> bool:
        return user_id in self.owner_ids

    async def is_admin(self, user_id: int) -> bool:
        if user_id in self.owner_ids:
            return True
        async with self.engine.connect() as conn:
            row = (await conn.execute(select(admins.c.user_id).where(admins.c.user_id == user_id))).first()
        return row is not None

    async def list_admins(self) -> list[int]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(select(admins.c.user_id).order_by(admins.c.added_at))).all()
        return [int(r[0]) for r in rows]

    async def add_admin(self, user_id: int, added_by: int) -> None:
        async with self.engine.begin() as conn:
            await _put(conn, admins, {"user_id": user_id}, {"added_by": added_by, "added_at": int(time.time())})

    async def remove_admin(self, user_id: int) -> bool:
        async with self.engine.begin() as conn:
            res = await conn.execute(delete(admins).where(admins.c.user_id == user_id))
        return res.rowcount > 0

    # ── скам-база ──
    async def get_scammer(self, user_id: int) -> ScamRow | None:
        async with self.engine.connect() as conn:
            row = (await conn.execute(select(scammers).where(scammers.c.user_id == user_id))).first()
        if row is None:
            return None
        return ScamRow(row.description, row.proofs, int(row.added_by), int(row.added_at))

    async def add_scammer(self, user_id: int, description: str, proofs: str | None, added_by: int) -> None:
        async with self.engine.begin() as conn:
            await _put(
                conn,
                scammers,
                {"user_id": user_id},
                {"description": description, "proofs": proofs, "added_by": added_by, "added_at": int(time.time())},
            )

    async def remove_scammer(self, user_id: int) -> bool:
        async with self.engine.begin() as conn:
            res = await conn.execute(delete(scammers).where(scammers.c.user_id == user_id))
        return res.rowcount > 0

    # ── гаранты ──
    async def get_guarantor(self, user_id: int) -> GuarRow | None:
        async with self.engine.connect() as conn:
            row = (await conn.execute(select(guarantors).where(guarantors.c.user_id == user_id))).first()
        if row is None:
            return None
        return GuarRow(row.description, int(row.added_by), int(row.added_at))

    async def add_guarantor(self, user_id: int, description: str | None, added_by: int) -> None:
        async with self.engine.begin() as conn:
            await _put(
                conn,
                guarantors,
                {"user_id": user_id},
                {"description": description, "added_by": added_by, "added_at": int(time.time())},
            )

    async def remove_guarantor(self, user_id: int) -> bool:
        async with self.engine.begin() as conn:
            res = await conn.execute(delete(guarantors).where(guarantors.c.user_id == user_id))
        return res.rowcount > 0

    async def list_guarantors(self) -> list[tuple[int, str | None]]:
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(select(guarantors.c.user_id, guarantors.c.description).order_by(guarantors.c.added_at))
            ).all()
        return [(int(r[0]), r[1]) for r in rows]

    # ── счётчики и оценки ──
    async def get_lookups(self, user_id: int) -> int:
        async with self.engine.connect() as conn:
            row = (await conn.execute(select(lookups.c.cnt).where(lookups.c.user_id == user_id))).first()
        return int(row[0]) if row else 0

    async def bump_lookup(self, user_id: int) -> int:
        async with self.engine.begin() as conn:
            row = (await conn.execute(select(lookups.c.cnt).where(lookups.c.user_id == user_id))).first()
            new = (int(row[0]) if row else 0) + 1
            await _put(conn, lookups, {"user_id": user_id}, {"cnt": new})
        return new

    async def votes_of(self, target_id: int) -> tuple[int, int]:
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(votes.c.value, func.count()).where(votes.c.target_id == target_id).group_by(votes.c.value)
                )
            ).all()
        d = {int(v): int(c) for v, c in rows}
        async with self.engine.connect() as conn:
            adjustment = (await conn.execute(
                select(vote_adjustments.c.up, vote_adjustments.c.down)
                .where(vote_adjustments.c.target_id == target_id)
            )).first()
        up_extra, down_extra = (int(adjustment[0]), int(adjustment[1])) if adjustment else (0, 0)
        return max(0, d.get(1, 0) + up_extra), max(0, d.get(-1, 0) + down_extra)

    async def set_user_stats(self, user_id: int, lookups_count: int, likes: int, dislikes: int) -> None:
        if min(lookups_count, likes, dislikes) < 0:
            raise ValueError("Счётчики не могут быть отрицательными")
        async with self.engine.begin() as conn:
            await _put(conn, lookups, {"user_id": user_id}, {"cnt": lookups_count})
            rows = (await conn.execute(
                select(votes.c.value, func.count()).where(votes.c.target_id == user_id).group_by(votes.c.value)
            )).all()
            actual = {int(value): int(count) for value, count in rows}
            await _put(
                conn,
                vote_adjustments,
                {"target_id": user_id},
                {"up": likes - actual.get(1, 0), "down": dislikes - actual.get(-1, 0)},
            )

    async def toggle_vote(self, target_id: int, voter_id: int, value: int) -> bool:
        """True — голос поставлен/изменён, False — снят (повторное нажатие)."""
        async with self.engine.begin() as conn:
            row = (
                await conn.execute(
                    select(votes.c.value).where(and_(votes.c.target_id == target_id, votes.c.voter_id == voter_id))
                )
            ).first()
            if row is not None and int(row[0]) == value:
                await conn.execute(
                    delete(votes).where(and_(votes.c.target_id == target_id, votes.c.voter_id == voter_id))
                )
                return False
            await _put(conn, votes, {"target_id": target_id, "voter_id": voter_id}, {"value": value})
            return True

    # ── премиум-эмодзи ──
    async def set_emoji(self, slot: str, emoji_id: str) -> None:
        async with self.engine.begin() as conn:
            await _put(conn, emoji_slots, {"slot": slot}, {"emoji_id": emoji_id})
        self.emoji[slot] = emoji_id

    async def clear_emoji(self, slot: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(delete(emoji_slots).where(emoji_slots.c.slot == slot))
        if slot in DEFAULT_EMOJI_IDS:
            self.emoji[slot] = DEFAULT_EMOJI_IDS[slot]
        else:
            self.emoji.pop(slot, None)

    # ── сводки ──
    async def profile(self, user_id: int, *, bump: bool) -> Profile:
        cnt = await self.bump_lookup(user_id) if bump else await self.get_lookups(user_id)
        up, down = await self.votes_of(user_id)
        return Profile(
            user_id=user_id,
            usernames=tuple(await self.usernames_of(user_id)),
            scam=await self.get_scammer(user_id),
            is_admin=await self.is_admin(user_id),
            is_owner=self.is_owner(user_id),
            guarantor=await self.get_guarantor(user_id),
            lookups=cnt,
            up=up,
            down=down,
        )

    async def stats(self) -> dict[str, int]:
        async def count(table: Table) -> int:
            async with self.engine.connect() as conn:
                return int((await conn.execute(select(func.count()).select_from(table))).scalar_one())

        async with self.engine.connect() as conn:
            total_checks = (await conn.execute(select(func.coalesce(func.sum(lookups.c.cnt), 0)))).scalar_one()
        return {
            "users": await count(seen_users),
            "scammers": await count(scammers),
            "guarantors": await count(guarantors),
            "admins": len(self.owner_ids | set(await self.list_admins())),
            "checks": int(total_checks),
        }
