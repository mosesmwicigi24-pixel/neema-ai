import asyncio
import os
import secrets
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from app.models.agent import Agent
from app.database import AsyncSessionLocal
from app.core.security import hash_password


# ── Agent seeds ───────────────────────────────────────────────────────────────
# The super-admin password is NOT hardcoded: SEED_ADMIN_PASSWORD env wins; on a
# fresh install without it, a random one is generated and printed ONCE by the
# seed log — change it after first login.

_ADMIN_SEED_PASSWORD = os.environ.get("SEED_ADMIN_PASSWORD") or secrets.token_urlsafe(12)

SEEDS = [
    {
        "email": "mwicigi@icloud.com",
        "password": _ADMIN_SEED_PASSWORD,
        "name": "Moses Mwicigi",
        "role": "admin",
        "is_available": True,
        "is_superuser": True,
    },
    {
        "email": "agent@bethanyhouse.com",
        "password": "agent123",
        "name": "Agent One",
        "role": "agent",
        "is_available": True,
        "is_superuser": False,
    },
]


# ── Seed functions ────────────────────────────────────────────────────────────

async def seed_agents(db: AsyncSession) -> None:
    try:
        await db.execute(text("SELECT 1 FROM agents LIMIT 1"))
    except ProgrammingError:
        print("[seed] agents table not ready yet — skipping agent seeds")
        return

    for data in SEEDS:
        result = await db.execute(
            select(Agent).where(Agent.email == data["email"])
        )
        exists = result.scalar_one_or_none()
        if exists:
            print(f"[seed] Already exists: {data['email']}")
            continue
        agent = Agent(
            email=data["email"],
            password_hash=hash_password(data["password"]),
            name=data["name"],
            role=data["role"],
            is_available=data["is_available"],
            is_superuser=data["is_superuser"],
        )
        db.add(agent)
        note = ""
        if data.get("is_superuser") and not os.environ.get("SEED_ADMIN_PASSWORD"):
            note = f" (generated password: {data['password']} — change it after first login)"
        print(f"[seed] Created agent: {data['email']}{note}")

    await db.commit()


async def seed_catalog(db: AsyncSession) -> None:
    """Retained for bootstrap callers; product records are maintained in Hub."""
    print("[seed] Hub owns catalogue facts; no local product rows seeded.")


async def run_seeds(agents: bool = True, catalog: bool = True) -> None:
    async with AsyncSessionLocal() as db:
        if agents:
            await seed_agents(db)
        if catalog:
            await seed_catalog(db)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run database seeds")
    parser.add_argument(
        "--agents",
        action="store_true",
        help="Seed agents only",
    )
    parser.add_argument(
        "--catalog",
        action="store_true",
        help="Seed catalog only",
    )
    args = parser.parse_args()

    # If neither flag is passed, seed everything
    seed_agents_flag  = args.agents or (not args.agents and not args.catalog)
    seed_catalog_flag = args.catalog or (not args.agents and not args.catalog)

    asyncio.run(run_seeds(agents=seed_agents_flag, catalog=seed_catalog_flag))