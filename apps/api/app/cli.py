"""Bootstrap and admin commands that run outside HTTP.

Usage (inside the api container):
    python -m app.cli create-tenant --name acme
    python -m app.cli create-key --tenant acme --name demo-agent --role agent
    python -m app.cli set-policy --tenant acme --tool email.send --mode auto_approve
"""

import argparse
import asyncio
import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.db import SessionLocal, engine
from app.core.policy import PolicyMode
from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.models.api_key import ApiKey
from app.models.policy import Policy
from app.models.tenant import Tenant


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    create_tenant = commands.add_parser("create-tenant", help="create a tenant")
    create_tenant.add_argument("--name", required=True)

    create_key = commands.add_parser("create-key", help="create an API key")
    create_key.add_argument("--tenant", required=True, help="tenant name or UUID")
    create_key.add_argument("--name", required=True, help="label for this key")
    create_key.add_argument(
        "--role",
        choices=[role.value for role in Role],
        default=Role.AGENT.value,
    )

    set_policy = commands.add_parser("set-policy", help="create or update a policy")
    set_policy.add_argument("--tenant", required=True, help="tenant name or UUID")
    set_policy.add_argument("--tool", required=True, help="tool name, or * for the default")
    set_policy.add_argument("--mode", required=True, choices=[m.value for m in PolicyMode])
    set_policy.add_argument("--max-amount", type=Decimal, default=None)

    return parser


async def _resolve_tenant(ref: str) -> Tenant:
    async with SessionLocal() as session:
        try:
            tenant_id = uuid.UUID(ref)
        except ValueError:
            tenant_id = None
        statement = (
            select(Tenant).where(Tenant.id == tenant_id)
            if tenant_id is not None
            else select(Tenant).where(Tenant.name == ref)
        )
        tenant = (await session.execute(statement)).scalar_one_or_none()
    if tenant is None:
        raise SystemExit(f"tenant not found: {ref}")
    return tenant


async def _create_tenant(name: str) -> None:
    async with SessionLocal() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.commit()
        print(f"created tenant {tenant.name} ({tenant.id})")


async def _create_key(tenant_ref: str, name: str, role: str) -> None:
    tenant = await _resolve_tenant(tenant_ref)
    raw_key = generate_api_key()
    async with SessionLocal() as session:
        session.add(
            ApiKey(
                tenant_id=tenant.id,
                name=name,
                key_hash=hash_api_key(raw_key),
                role=role,
            )
        )
        await session.commit()
    print(f"created {role} key {name!r} for tenant {tenant.name} ({tenant.id})")
    print(raw_key)
    print("Store this key now: only its hash is saved.")


async def _set_policy(
    tenant_ref: str, tool: str, mode: str, max_amount: Decimal | None
) -> None:
    tenant = await _resolve_tenant(tenant_ref)
    async with SessionLocal() as session:
        statement = (
            pg_insert(Policy)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                tool=tool,
                mode=mode,
                max_amount=max_amount,
                rules_json={},
            )
            .on_conflict_do_update(
                index_elements=["tenant_id", "tool"],
                set_={
                    "mode": mode,
                    "max_amount": max_amount,
                    "updated_at": func.now(),
                },
            )
        )
        await session.execute(statement)
        await session.commit()
    cap = f", cap {max_amount}" if max_amount is not None else ""
    print(f"policy for tenant {tenant.name}: tool={tool} mode={mode}{cap}")


async def _dispatch(args: argparse.Namespace) -> None:
    if args.command == "create-tenant":
        await _create_tenant(args.name)
    elif args.command == "create-key":
        await _create_key(args.tenant, args.name, args.role)
    elif args.command == "set-policy":
        await _set_policy(args.tenant, args.tool, args.mode, args.max_amount)


async def _run(args: argparse.Namespace) -> None:
    try:
        await _dispatch(args)
    finally:
        # Dispose inside the same loop that created the connections.
        await engine.dispose()


def main() -> None:
    args = build_parser().parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
