#!/usr/bin/env python
"""Ensure the least-privilege public device-flow client qa-automation-device.

The client is realm-as-code. This script converges an already imported live realm without
reimporting it, grants only account:view-profile as a client scope mapping, and never prints
tokens or secrets. `--disable --revoke-sessions` is the documented rollback path; revoking
sessions is destructive and therefore requires both explicit flags.

    python scripts/ensure-qa-automation-device-client.py
    python scripts/ensure-qa-automation-device-client.py --verify-only
    python scripts/ensure-qa-automation-device-client.py --prod
    python scripts/ensure-qa-automation-device-client.py --prod --disable --revoke-sessions
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kc  # noqa: E402

CLIENT_ID = "qa-automation-device"
ACCOUNT_CLIENT_ID = "account"
ACCOUNT_ROLE = "view-profile"
DEVICE_ATTRIBUTES = {
    "oauth2.device.authorization.grant.enabled": "true",
    "oauth2.device.code.lifespan": "600",
    "oauth2.device.polling.interval": "5",
    "access.token.lifespan": "60",
    "use.refresh.tokens": "true",
}
REQUIRED_FALSE = (
    "standardFlowEnabled",
    "implicitFlowEnabled",
    "directAccessGrantsEnabled",
    "serviceAccountsEnabled",
    "fullScopeAllowed",
)
FORBIDDEN_MAPPER_PARTS = ("selenoidtoken", "selenoid_token", "selenoid-token")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Ensure qa-automation-device OIDC device-flow client")
    p.add_argument("--prod", action="store_true", help=f"use {kc.PROD_ENV} (https://auth.qa.guru)")
    p.add_argument("--dry-run", action="store_true", help="print the planned public client shape only")
    p.add_argument("--verify-only", action="store_true", help="do not write; fail when live state drifts")
    p.add_argument("--disable", action="store_true", help="disable the client instead of enabling it")
    p.add_argument(
        "--revoke-sessions",
        action="store_true",
        help="with --disable, delete this client's user sessions (refresh tokens stop working)",
    )
    ns = p.parse_args(argv)
    if ns.revoke_sessions and not ns.disable:
        p.error("--revoke-sessions requires --disable")
    if ns.verify_only and (ns.disable or ns.revoke_sessions):
        p.error("--verify-only cannot be combined with --disable/--revoke-sessions")
    return ns


def realm_client() -> dict[str, Any]:
    realm = json.loads((kc.DEV_DIR / "realm" / "qaguru-realm.json").read_text(encoding="utf-8"))
    for client in realm.get("clients") or []:
        if client.get("clientId") == CLIENT_ID:
            return client
    raise SystemExit(f"{CLIENT_ID} missing from realm/qaguru-realm.json")


def validate_wanted(client: dict[str, Any]) -> None:
    problems: list[str] = []
    if client.get("publicClient") is not True:
        problems.append("publicClient must be true")
    if client.get("consentRequired") is not True:
        problems.append("consentRequired must be true")
    for key in REQUIRED_FALSE:
        if client.get(key) is not False:
            problems.append(f"{key} must be false")
    if client.get("secret"):
        problems.append("secret must be absent for a public client")
    if client.get("redirectUris") not in ([], None):
        problems.append("redirectUris must be empty")
    if client.get("webOrigins") not in ([], None):
        problems.append("webOrigins must be empty")
    attrs = client.get("attributes") or {}
    for key, value in DEVICE_ATTRIBUTES.items():
        if attrs.get(key) != value:
            problems.append(f"attributes.{key} must be {value!r}")
    if sorted(client.get("defaultClientScopes") or []) != ["profile", "roles"]:
        problems.append("defaultClientScopes must be exactly ['profile', 'roles']")
    if client.get("optionalClientScopes") not in ([], None):
        problems.append("optionalClientScopes must be empty")
    mapper_text = json.dumps(client.get("protocolMappers") or [], ensure_ascii=False).lower()
    if any(part in mapper_text for part in FORBIDDEN_MAPPER_PARTS):
        problems.append("selenoidToken must not be mapped into JWTs")
    if problems:
        raise SystemExit("invalid realm representation: " + "; ".join(problems))


def client_by_client_id(env: dict[str, str], token: str, client_id: str) -> dict[str, Any] | None:
    found = kc.get(env, token, f"/admin/realms/{kc.REALM}/clients?clientId={client_id}") or []
    return found[0] if found else None


def account_role(env: dict[str, str], token: str, account_uuid: str) -> dict[str, Any]:
    return kc.get(env, token, f"/admin/realms/{kc.REALM}/clients/{account_uuid}/roles/{ACCOUNT_ROLE}")


def scoped_account_roles(env: dict[str, str], token: str, device_uuid: str, account_uuid: str) -> list[dict[str, Any]]:
    return (
        kc.get(
            env,
            token,
            f"/admin/realms/{kc.REALM}/clients/{device_uuid}/scope-mappings/clients/{account_uuid}",
        )
        or []
    )


def wanted_groups_mapper(wanted: dict[str, Any]) -> dict[str, Any]:
    for mapper in wanted.get("protocolMappers") or []:
        if mapper.get("name") == "groups" and mapper.get("protocolMapper") == "oidc-group-membership-mapper":
            return copy.deepcopy(mapper)
    raise SystemExit("groups protocol mapper missing from realm representation")


def mapper_models(env: dict[str, str], token: str, client_uuid: str) -> list[dict[str, Any]]:
    return kc.get(env, token, f"/admin/realms/{kc.REALM}/clients/{client_uuid}/protocol-mappers/models") or []


def ensure_default_scopes(env: dict[str, str], token: str, client_uuid: str, wanted: dict[str, Any], *, write: bool) -> dict[str, Any]:
    desired_names = sorted(wanted.get("defaultClientScopes") or [])
    all_scopes = kc.get(env, token, f"/admin/realms/{kc.REALM}/client-scopes") or []
    by_name = {scope.get("name"): scope.get("id") for scope in all_scopes}
    missing = [name for name in desired_names if name not in by_name]
    if missing:
        raise SystemExit(f"client scopes missing from realm: {', '.join(missing)}")
    current_rows = kc.get(env, token, f"/admin/realms/{kc.REALM}/clients/{client_uuid}/default-client-scopes") or []
    current_names = sorted(scope.get("name") for scope in current_rows if scope.get("name"))
    added: list[str] = []
    removed: list[str] = []
    if write:
        for name in desired_names:
            if name not in current_names:
                kc.put(env, token, f"/admin/realms/{kc.REALM}/clients/{client_uuid}/default-client-scopes/{by_name[name]}", {})
                added.append(name)
        for row in current_rows:
            name = row.get("name")
            if name and name not in desired_names and row.get("id"):
                kc.delete(env, token, f"/admin/realms/{kc.REALM}/clients/{client_uuid}/default-client-scopes/{row['id']}")
                removed.append(name)
    after_rows = kc.get(env, token, f"/admin/realms/{kc.REALM}/clients/{client_uuid}/default-client-scopes") or []
    after_names = sorted(scope.get("name") for scope in after_rows if scope.get("name"))
    return {"before": current_names, "after": after_names, "added": added, "removed": removed, "ok": after_names == desired_names}


def ensure_groups_mapper(env: dict[str, str], token: str, client_uuid: str, wanted: dict[str, Any], *, write: bool) -> dict[str, Any]:
    desired = wanted_groups_mapper(wanted)
    desired.pop("id", None)
    rows = mapper_models(env, token, client_uuid)
    existing = next((m for m in rows if m.get("name") == "groups"), None)
    action = "absent"
    if existing:
        comparable_existing = copy.deepcopy(existing)
        comparable_existing.pop("id", None)
        drift = any(comparable_existing.get(key) != value for key, value in desired.items())
        action = "ok" if not drift else "drifted"
        if write and drift:
            payload = copy.deepcopy(desired)
            payload["id"] = existing["id"]
            kc.put(env, token, f"/admin/realms/{kc.REALM}/clients/{client_uuid}/protocol-mappers/models/{existing['id']}", payload)
            action = "updated"
    elif write:
        kc.post(env, token, f"/admin/realms/{kc.REALM}/clients/{client_uuid}/protocol-mappers/models", desired)
        action = "created"
    after = mapper_models(env, token, client_uuid) if write else rows
    current = next((m for m in after if m.get("name") == "groups"), None)
    comparable_current = copy.deepcopy(current or {})
    comparable_current.pop("id", None)
    ok = bool(current) and all(comparable_current.get(key) == value for key, value in desired.items())
    return {"action": action, "ok": ok}


def ensure_account_scope(env: dict[str, str], token: str, device_uuid: str, account_uuid: str, *, write: bool) -> dict[str, Any]:
    wanted_role = account_role(env, token, account_uuid)
    current = scoped_account_roles(env, token, device_uuid, account_uuid)
    names = {r.get("name") for r in current}
    added: list[str] = []
    removed: list[str] = []
    if write and ACCOUNT_ROLE not in names:
        kc.post(
            env,
            token,
            f"/admin/realms/{kc.REALM}/clients/{device_uuid}/scope-mappings/clients/{account_uuid}",
            [wanted_role],
        )
        added.append(ACCOUNT_ROLE)
    extras = [r for r in current if r.get("name") != ACCOUNT_ROLE]
    if write and extras:
        kc.delete(
            env,
            token,
            f"/admin/realms/{kc.REALM}/clients/{device_uuid}/scope-mappings/clients/{account_uuid}",
            [{"id": r["id"], "name": r["name"]} for r in extras],
        )
        removed.extend(r.get("name") or "" for r in extras)
    after = scoped_account_roles(env, token, device_uuid, account_uuid) if write else current
    return {
        "roles": sorted(r.get("name") or "" for r in after),
        "added": added,
        "removed": removed,
        "ok": sorted(r.get("name") or "" for r in after) == [ACCOUNT_ROLE],
    }


def client_problems(live: dict[str, Any], *, enabled: bool) -> list[str]:
    problems: list[str] = []
    if live.get("enabled") is not enabled:
        problems.append(f"enabled is {live.get('enabled')}, want {enabled}")
    if live.get("publicClient") is not True:
        problems.append("not a public client")
    if live.get("consentRequired") is not True:
        problems.append("consentRequired is not true")
    for key in REQUIRED_FALSE:
        if live.get(key) is not False:
            problems.append(f"{key} is not false")
    if live.get("secret"):
        problems.append("secret is set")
    attrs = live.get("attributes") or {}
    for key, value in DEVICE_ATTRIBUTES.items():
        if attrs.get(key) != value:
            problems.append(f"attributes.{key} drifted")
    if sorted(live.get("defaultClientScopes") or []) != ["profile", "roles"]:
        problems.append("defaultClientScopes drifted")
    if live.get("optionalClientScopes") not in ([], None):
        problems.append("optionalClientScopes is not empty")
    mapper_text = json.dumps(live.get("protocolMappers") or [], ensure_ascii=False).lower()
    if any(part in mapper_text for part in FORBIDDEN_MAPPER_PARTS):
        problems.append("selenoidToken appears in a protocol mapper")
    return problems


def revoke_client_sessions(env: dict[str, str], token: str, device_uuid: str) -> int:
    revoked = 0
    first = 0
    while True:
        batch = (
            kc.get(
                env,
                token,
                f"/admin/realms/{kc.REALM}/clients/{device_uuid}/user-sessions?first={first}&max=100",
            )
            or []
        )
        if not batch:
            break
        for session in batch:
            session_id = session.get("id")
            if session_id:
                kc.delete(env, token, f"/admin/realms/{kc.REALM}/sessions/{session_id}")
                revoked += 1
        if len(batch) < 100:
            break
        first += len(batch)
    return revoked


def converge(*, prod: bool, write: bool, enabled: bool, revoke_sessions: bool = False) -> dict[str, Any]:
    wanted = copy.deepcopy(realm_client())
    validate_wanted(wanted)
    env = kc.load_env(kc.PROD_ENV if prod else None)
    if prod:
        env.setdefault("KC_HOSTNAME", "https://auth.qa.guru")
    token = kc.admin_token(env)
    account = client_by_client_id(env, token, ACCOUNT_CLIENT_ID)
    if account is None:
        raise SystemExit("built-in account client missing — refusing")
    live = client_by_client_id(env, token, CLIENT_ID)
    action = "absent"
    if live is None:
        if not write or not enabled:
            scope = {"roles": [], "added": [], "removed": [], "ok": False}
            return {"action": action, "client_missing": True, "scope": scope, "problems": ["client missing"]}
        payload = copy.deepcopy(wanted)
        payload.pop("id", None)
        kc.post(env, token, f"/admin/realms/{kc.REALM}/clients", payload)
        live = client_by_client_id(env, token, CLIENT_ID)
        if live is None:
            raise SystemExit(f"{CLIENT_ID} missing after create")
        action = "created"
    elif write:
        uuid = live["id"]
        current = kc.get(env, token, f"/admin/realms/{kc.REALM}/clients/{uuid}")
        for key in (
            "name",
            "description",
            "protocol",
            "publicClient",
            "consentRequired",
            "standardFlowEnabled",
            "implicitFlowEnabled",
            "directAccessGrantsEnabled",
            "serviceAccountsEnabled",
            "fullScopeAllowed",
            "frontchannelLogout",
            "redirectUris",
            "webOrigins",
            "defaultClientScopes",
            "optionalClientScopes",
        ):
            current[key] = copy.deepcopy(wanted.get(key))
        current["enabled"] = enabled
        current["attributes"] = copy.deepcopy(wanted["attributes"])
        current.pop("secret", None)
        kc.put(env, token, f"/admin/realms/{kc.REALM}/clients/{uuid}", current)
        live = kc.get(env, token, f"/admin/realms/{kc.REALM}/clients/{uuid}")
        action = "updated"
    else:
        action = "verified"

    uuid = live["id"]
    default_scopes = ensure_default_scopes(env, token, uuid, wanted, write=write)
    scope = ensure_account_scope(env, token, uuid, account["id"], write=write)
    groups_mapper = ensure_groups_mapper(env, token, uuid, wanted, write=write)
    live = kc.get(env, token, f"/admin/realms/{kc.REALM}/clients/{uuid}")
    problems = client_problems(live, enabled=enabled)
    if not scope["ok"]:
        problems.append("account scope mapping is not exactly [view-profile]")
    if not default_scopes["ok"]:
        problems.append("default client scopes missing or drifted")
    if not groups_mapper["ok"]:
        problems.append("groups protocol mapper missing or drifted")
    revoked = revoke_client_sessions(env, token, uuid) if revoke_sessions else 0
    return {
        "action": action,
        "client_missing": False,
        "enabled": live.get("enabled"),
        "scope": scope,
        "problems": problems,
        "sessions_revoked": revoked,
        "groups_mapper": groups_mapper,
        "default_scopes": default_scopes,
        "uuid": uuid,
    }


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    wanted = realm_client()
    validate_wanted(wanted)
    plan = {
        "ok": True,
        "dry_run": ns.dry_run,
        "prod": ns.prod,
        "client": CLIENT_ID,
        "publicClient": True,
        "deviceGrant": True,
        "accountRoles": [ACCOUNT_ROLE],
        "tokenInJwt": False,
        "secret": "not-used",
    }
    if ns.dry_run:
        print(json.dumps({**plan, "attributes": wanted.get("attributes")}, ensure_ascii=False, indent=2))
        return 0

    result = converge(
        prod=ns.prod,
        write=not ns.verify_only,
        enabled=not ns.disable,
        revoke_sessions=ns.revoke_sessions,
    )
    problems = result.get("problems") or []
    out = {
        **plan,
        "base_url": kc.base_url(kc.load_env(kc.PROD_ENV if ns.prod else None)),
        "action": result.get("action"),
        "enabled": result.get("enabled"),
        "accountScopeRoles": (result.get("scope") or {}).get("roles"),
        "scopeRolesAdded": (result.get("scope") or {}).get("added"),
        "scopeRolesRemoved": (result.get("scope") or {}).get("removed"),
        "groupsMapper": (result.get("groups_mapper") or {}).get("action"),
        "defaultClientScopes": (result.get("default_scopes") or {}).get("after"),
        "sessionsRevoked": result.get("sessions_revoked") or 0,
        "problems": problems,
    }
    out["ok"] = not problems and not result.get("client_missing")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
