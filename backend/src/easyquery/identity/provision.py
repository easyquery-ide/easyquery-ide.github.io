"""Operator-controlled organization membership provisioning."""

import argparse
import os
from uuid import UUID, uuid4

import psycopg

from easyquery.identity.auth import internal_user_id
from easyquery.identity.oidc import VerifiedToken


def provision_member(
    conn: psycopg.Connection[tuple[object, ...]],
    tenant_id: UUID,
    organization: str,
    issuer: str,
    subject: str,
    role: str,
) -> UUID:
    if not organization.strip() or not issuer.strip() or not subject.strip():
        raise ValueError("organization, issuer and subject are required")
    if role not in {"admin", "member"}:
        raise ValueError("role must be admin or member")
    user_id = internal_user_id(
        VerifiedToken(
            issuer=issuer,
            subject=subject,
            external_id="",
            email=None,
            email_verified=False,
            name=None,
        )
    )
    with conn.transaction():
        conn.execute(
            "SELECT easyquery.provision_member(%s, %s, %s, %s)",
            (tenant_id, organization.strip(), user_id, role),
        )
    return user_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision an EasyQuery organization member")
    parser.add_argument("--tenant-id", type=UUID, default=uuid4())
    parser.add_argument("--organization", required=True)
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--role", choices=("admin", "member"), default="admin")
    args = parser.parse_args()
    url = os.environ.get("EASYQUERY_PROVISIONING_DATABASE_URL")
    if not url:
        raise SystemExit("EASYQUERY_PROVISIONING_DATABASE_URL is required")
    with psycopg.connect(url, autocommit=True) as conn:
        user_id = provision_member(
            conn,
            args.tenant_id,
            args.organization,
            args.issuer,
            args.subject,
            args.role,
        )
    print(f"Provisioned user {user_id} in organization {args.tenant_id}")


if __name__ == "__main__":
    main()
