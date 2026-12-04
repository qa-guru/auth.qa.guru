#!/usr/bin/env node
// Device-flow acceptance for qa-automation-device on the local stand. Never prints secrets:
// no selenoidToken, access/refresh token, device code, user code, or complete verification URL.
// Admin API is used only to seed and restore throwaway values in demo users on the isolated stand.

import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const DEV_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const CLIENT_ID = "qa-automation-device";
const DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code";
const REALM = "qaguru";
const USER = process.env.STAND_USER || "student-demo";
const OTHER_USER = process.env.OTHER_STAND_USER || "mentor-demo";
const SKIP_EXPIRY = process.argv.includes("--skip-expiry");

function loadKv(path) {
  const env = {};
  try {
    for (const line of readFileSync(path, "utf8").split("\n")) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("#") || !trimmed.includes("=")) continue;
      const idx = trimmed.indexOf("=");
      env[trimmed.slice(0, idx).trim()] = trimmed.slice(idx + 1).trim().replace(/^["']|["']$/g, "");
    }
  } catch {
    /* missing file */
  }
  return env;
}

const stand = loadKv(resolve(DEV_DIR, ".env"));
const BASE = `http://localhost:${stand.KEYCLOAK_HTTP_PORT ?? "8543"}`;
const OIDC = `${BASE}/realms/${REALM}/protocol/openid-connect`;
const DEVICE_ENDPOINT = `${OIDC}/auth/device`;
const TOKEN_ENDPOINT = `${OIDC}/token`;
const REVOKE_ENDPOINT = `${OIDC}/revoke`;
const ACCOUNT_ENDPOINT = `${BASE}/realms/${REALM}/account/`;
const steps = [];

function record(name, ok, detail = "") {
  steps.push({ step: name, ok: Boolean(ok), detail });
  console.error(`${ok ? "ok   " : "FAIL "} ${name}${detail ? ` — ${detail}` : ""}`);
}

function formEncode(fields) {
  return new URLSearchParams(fields).toString();
}

async function requestForm(url, fields, token = null) {
  const headers = { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const resp = await fetch(url, { method: "POST", headers, body: formEncode(fields) });
  let body = null;
  try {
    body = await resp.json();
  } catch {
    body = null;
  }
  return { status: resp.status, body };
}

async function requestJson(url, { method = "GET", token = null, body = null, accept = "application/json" } = {}) {
  const headers = { Accept: accept };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== null) headers["Content-Type"] = "application/json";
  const resp = await fetch(url, { method, headers, body: body === null ? null : JSON.stringify(body) });
  let json = null;
  try {
    json = await resp.json();
  } catch {
    json = null;
  }
  return { status: resp.status, body: json };
}

async function adminToken() {
  const out = await requestForm(`${BASE}/realms/master/protocol/openid-connect/token`, {
    client_id: "admin-cli",
    grant_type: "password",
    username: stand.KC_BOOTSTRAP_ADMIN_USERNAME,
    password: stand.KC_BOOTSTRAP_ADMIN_PASSWORD,
  });
  if (out.status !== 200 || !out.body?.access_token) throw new Error("stand admin token unavailable");
  return out.body.access_token;
}

async function userByName(token, username) {
  const out = await requestJson(
    `${BASE}/admin/realms/${REALM}/users?username=${encodeURIComponent(username)}&exact=true`,
    { token },
  );
  if (out.status !== 200 || !Array.isArray(out.body) || !out.body[0]) throw new Error(`stand user missing: ${username}`);
  return out.body[0];
}

async function putSelenoidToken(token, username, value) {
  const user = await userByName(token, username);
  const full = await requestJson(`${BASE}/admin/realms/${REALM}/users/${user.id}`, { token });
  if (full.status !== 200) throw new Error("cannot read stand user");
  const before = structuredClone(full.body.attributes || {});
  const attrs = { ...(full.body.attributes || {}) };
  if (value === null) delete attrs.selenoidToken;
  else attrs.selenoidToken = [value];
  full.body.attributes = attrs;
  const put = await requestJson(`${BASE}/admin/realms/${REALM}/users/${user.id}`, {
    method: "PUT",
    token,
    body: full.body,
  });
  if (![204, 200].includes(put.status)) throw new Error("cannot seed stand user attribute");
  return before;
}

async function restoreAttributes(token, username, attrs) {
  const user = await userByName(token, username);
  const full = await requestJson(`${BASE}/admin/realms/${REALM}/users/${user.id}`, { token });
  full.body.attributes = attrs;
  await requestJson(`${BASE}/admin/realms/${REALM}/users/${user.id}`, { method: "PUT", token, body: full.body });
}

function decodeJwtPayload(jwt) {
  const part = jwt.split(".")[1];
  return JSON.parse(Buffer.from(part, "base64url").toString("utf8"));
}

async function approveInBrowser(device) {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage();
    await page.goto(device.verification_uri_complete, { waitUntil: "domcontentloaded" });
    for (let i = 0; i < 6; i += 1) {
      await page.waitForTimeout(700);
      if (await page.locator("#username").isVisible().catch(() => false)) {
        await page.fill("#username", USER);
        await page.fill("#password", stand.STAND_USER_PASSWORD);
        await page.click("#kc-login");
        continue;
      }
      const codeInput = page.locator('input[name="device_user_code"]');
      if (await codeInput.isVisible().catch(() => false)) {
        await codeInput.fill(device.user_code);
        await page.click("#kc-login");
        continue;
      }
      const accept = page.locator('button#kc-login[name="accept"], button#kc-login, input#kc-login[type="submit"]');
      if (await accept.first().isVisible().catch(() => false)) {
        await accept.first().click();
        continue;
      }
    }
  } finally {
    await browser.close();
  }
}

async function pollDeviceToken(deviceCode, intervalSeconds, expectPendingFirst = false) {
  let sawPending = false;
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const out = await requestForm(TOKEN_ENDPOINT, {
      client_id: CLIENT_ID,
      grant_type: DEVICE_GRANT,
      device_code: deviceCode,
    });
    if (out.status === 200 && out.body?.access_token) return { token: out.body, sawPending };
    if (out.body?.error === "authorization_pending") {
      sawPending = true;
      if (expectPendingFirst && attempt === 0) record("authorization_pending before approval", true, `HTTP ${out.status}`);
    } else if (attempt === 0) {
      return { error: out.body?.error || `HTTP ${out.status}`, sawPending };
    }
    await new Promise((resolvePromise) => setTimeout(resolvePromise, Math.max(1, intervalSeconds) * 1000));
  }
  return { error: "approval timeout", sawPending };
}

async function main() {
  if (!stand.KC_BOOTSTRAP_ADMIN_PASSWORD || !stand.STAND_USER_PASSWORD) {
    throw new Error("stand secrets missing in dev/.env");
  }
  const probeOwn = `probe-${randomUUID()}`;
  const probeOther = `probe-${randomUUID()}`;
  let admin = null;
  let beforeOwn = null;
  let beforeOther = null;
  try {
    admin = await adminToken();
    beforeOwn = await putSelenoidToken(admin, USER, probeOwn);
    beforeOther = await putSelenoidToken(admin, OTHER_USER, probeOther);
    record("stand attributes seeded", true);

    const device = await requestForm(DEVICE_ENDPOINT, { client_id: CLIENT_ID });
    record(
      "device authorization endpoint",
      device.status === 200 && Boolean(device.body?.device_code) && Boolean(device.body?.user_code),
      `HTTP ${device.status}`,
    );
    if (device.status !== 200) throw new Error("device authorization failed");
    const d = device.body;
    record("device response shape", Boolean(d.verification_uri && d.verification_uri_complete && d.expires_in && d.interval));

    const pendingOnce = await requestForm(TOKEN_ENDPOINT, {
      client_id: CLIENT_ID,
      grant_type: DEVICE_GRANT,
      device_code: d.device_code,
    });
    record(
      "authorization_pending before approval",
      pendingOnce.status === 400 && pendingOnce.body?.error === "authorization_pending",
      `HTTP ${pendingOnce.status}`,
    );
    await approveInBrowser(d);
    const approved = await pollDeviceToken(d.device_code, d.interval || 5);
    record("token endpoint after approval", Boolean(approved.token?.access_token && approved.token?.refresh_token));
    if (!approved.token) throw new Error("device approval did not produce tokens");

    const first = approved.token;
    record("short access token", Number(first.expires_in) > 0 && Number(first.expires_in) <= 60, `expires_in<=${first.expires_in}`);
    const payload = decodeJwtPayload(first.access_token);
    const audiences = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
    record("account audience", audiences.includes("account"));
    const accountRoles = payload.resource_access?.account?.roles || [];
    record("least account role", accountRoles.includes("view-profile") && !accountRoles.includes("manage-account"));
    record("selenoidToken absent from JWT", !first.access_token.includes("selenoidToken") && !JSON.stringify(payload).includes("selenoidToken"));

    const noToken = await requestJson(ACCOUNT_ENDPOINT);
    record("account API without token is 401", noToken.status === 401, `HTTP ${noToken.status}`);
    const badToken = await requestJson(ACCOUNT_ENDPOINT, { token: "invalid" });
    record("account API invalid token is 401", badToken.status === 401, `HTTP ${badToken.status}`);
    const account = await requestJson(ACCOUNT_ENDPOINT, { token: first.access_token });
    record("account API accepts user token", account.status === 200, `HTTP ${account.status}`);
    if (account.status !== 200) throw new Error("account API rejected device token");
    const attrs = account.body?.attributes || {};
    const own = Array.isArray(attrs.selenoidToken) ? attrs.selenoidToken[0] : attrs.selenoidToken;
    record("own selenoidToken in Account API", own === probeOwn);
    record("other user token not exposed", !JSON.stringify(account.body).includes(probeOther));
    record("only expected custom attribute", Object.keys(attrs).every((name) => name === "selenoidToken"), Object.keys(attrs).sort().join(","));
    record("account is the authenticated user", account.body?.username === USER);

    const saSecret = stand.KC_CLIENT_SECRET_PROVISIONING;
    const sa = await requestForm(TOKEN_ENDPOINT, {
      client_id: "svc-provisioning",
      client_secret: saSecret,
      grant_type: "client_credentials",
    });
    if (sa.status !== 200 || !sa.body?.access_token) {
      record("service account token rejected by Account API", false, "SA token unavailable");
    } else {
      const saAccount = await requestJson(ACCOUNT_ENDPOINT, { token: sa.body.access_token });
      record("service account token rejected by Account API", saAccount.status === 401, `HTTP ${saAccount.status}`);
    }

    const refreshed = await requestForm(TOKEN_ENDPOINT, {
      client_id: CLIENT_ID,
      grant_type: "refresh_token",
      refresh_token: first.refresh_token,
    });
    record("refresh token works", refreshed.status === 200 && Boolean(refreshed.body?.access_token), `HTTP ${refreshed.status}`);
    const rotated = refreshed.body?.refresh_token && refreshed.body.refresh_token !== first.refresh_token;
    record("refresh token rotation", Boolean(rotated));
    const reuseOld = await requestForm(TOKEN_ENDPOINT, {
      client_id: CLIENT_ID,
      grant_type: "refresh_token",
      refresh_token: first.refresh_token,
    });
    record("rotated-out refresh token rejected", [400, 401].includes(reuseOld.status), `HTTP ${reuseOld.status}`);

    if (rotated) {
      const revoke = await requestForm(REVOKE_ENDPOINT, {
        client_id: CLIENT_ID,
        token: refreshed.body.refresh_token,
        token_type_hint: "refresh_token",
      });
      record("refresh token revocation endpoint", revoke.status === 200, `HTTP ${revoke.status}`);
      const useRevoked = await requestForm(TOKEN_ENDPOINT, {
        client_id: CLIENT_ID,
        grant_type: "refresh_token",
        refresh_token: refreshed.body.refresh_token,
      });
      record("revoked refresh token rejected", [400, 401].includes(useRevoked.status), `HTTP ${useRevoked.status}`);
    }

    if (!SKIP_EXPIRY) {
      const waitMs = Math.max(1, Number(first.expires_in) + 2) * 1000;
      await new Promise((resolvePromise) => setTimeout(resolvePromise, waitMs));
      const expired = await requestJson(ACCOUNT_ENDPOINT, { token: first.access_token });
      record("expired access token rejected", expired.status === 401, `HTTP ${expired.status}`);
    } else {
      record("expired access token rejected", true, "skipped by flag");
    }
  } finally {
    if (admin && beforeOwn !== null) await restoreAttributes(admin, USER, beforeOwn).catch(() => {});
    if (admin && beforeOther !== null) await restoreAttributes(admin, OTHER_USER, beforeOther).catch(() => {});
  }
  const failed = steps.filter((s) => !s.ok);
  console.log(JSON.stringify({ ok: failed.length === 0, base: BASE, client: CLIENT_ID, user: USER, steps }, null, 2));
  if (failed.length) process.exit(1);
}

main().catch((err) => {
  console.error(`FAIL unexpected ${err.name || "error"}`);
  process.exit(1);
});
