#!/usr/bin/env python
"""Apply realm refresh-token rotation from qaguru-realm.json. qaguru only, never clients/users.

The enabled target is read from qaguru-realm.json so `refreshTokenMaxReuse` stays SSOT.
Keycloak has no per-client rotation switch: `revokeRefreshToken` is realm-wide. Strict zero
reuse breaks non-single-flight clients: concurrent browser requests replay the same refresh
token and Keycloak revokes the client session. A small bounded reuse keeps rotation enabled
while absorbing that race. `--disable` is the rollback switch and intentionally does not edit
the realm file.

    python scripts/apply-refresh-token-rotation.py
    python scripts/apply-refresh-token-rotation.py --verify-only
    python scripts/apply-refresh-token-rotation.py --prod
    python scripts/apply-refresh-token-rotation.py --prod --disable
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kc  # noqa: E402

REALM_FILE = kc.DEV_DIR / "realm" / "qaguru-realm.json"
KEYS = ("revokeRefreshToken", "refreshTokenMaxReuse")
WANT_DISABLED = {"revokeRefreshToken": False, "refreshTokenMaxReuse": 0}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prod", action="store_true", help=f"use {kc.PROD_ENV} (https://auth.qa.guru)")
    p.add_argument("--verify-only", action="store_true", help="GET only, do not PUT")
    p.add_argument("--disable", action="store_true", help="rollback: disable refresh-token rotation")
    return p.parse_args(argv)


def wanted_from_realm_file() -> dict[str, Any]:
    realm = json.loads(REALM_FILE.read_text(encoding="utf-8"))
    wanted = {key: realm.get(key) for key in KEYS}
    if wanted["revokeRefreshToken"] is not True:
        raise SystemExit(f"{REALM_FILE} does not declare rotation as enabled")
    max_reuse = wanted["refreshTokenMaxReuse"]
    if isinstance(max_reuse, bool) or not isinstance(max_reuse, int) or max_reuse < 0:
        raise SystemExit(f"refreshTokenMaxReuse must be a non-negative int in {REALM_FILE}, got {max_reuse!r}")
    return wanted


def view(realm: dict[str, Any]) -> dict[str, Any]:
    return {key: realm.get(key) for key in KEYS}


def matches(realm: dict[str, Any], wanted: dict[str, Any]) -> bool:
    return all(realm.get(key) == value for key, value in wanted.items())


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    wanted = WANT_DISABLED if ns.disable else wanted_from_realm_file()
    env = kc.load_env(kc.PROD_ENV if ns.prod else None)
    if ns.prod:
        env.setdefault("KC_HOSTNAME", "https://auth.qa.guru")
    token = kc.admin_token(env)
    realm_path = f"/admin/realms/{kc.REALM}"
    before = kc.get(env, token, realm_path)
    result: dict[str, Any] = {
        "ok": True,
        "base_url": kc.base_url(env),
        "realm": kc.REALM,
        "target": wanted,
        "before": view(before),
        "realm_wide": True,
        "per_client_available_in_keycloak": False,
    }
    if ns.verify_only:
        result["action"] = "verify"
        result["ok"] = matches(before, wanted)
    elif matches(before, wanted):
        result["action"] = "already"
    else:
        after = kc.put_realm_fields(env, token, kc.REALM, wanted, school_guards=True)
        result["action"] = "disabled" if ns.disable else "enabled"
        result["after"] = view(after)
        result["ok"] = matches(after, wanted)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
