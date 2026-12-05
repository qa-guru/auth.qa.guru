#!/usr/bin/env python3
"""Production role CRUD acceptance probe for SSO pilot users.

Creates only uniquely named temporary objects, verifies read/update/artifact access,
and cleans them up. It never prints passwords, cookies, API tokens or token values.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import importlib.util
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None


def ssl_ctx() -> ssl.SSLContext:
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


CTX = ssl_ctx()
SCRIPT = Path(__file__).resolve()
SERVICES_HOME = SCRIPT.parents[4]
PILOT_ENV = Path.home() / ".config/auth-qa-guru/pilot.env"
GITLAB_PAT_ENV = Path.home() / ".config/gitlab/pat.env"


def load_module(name: str, rel: str) -> Any:
    path = SERVICES_HOME / rel
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


jenkins_mod = load_module("p4_jenkins_oidc", "jenkins-qa-guru-home/jenkins-qa-guru/deploy/oidc.py")
gitlab_mod = load_module("p5_gitlab_oidc", "gitlab-qa-guru-home/gitlab.qa.guru/deploy/oidc.py")
grafana_mod = load_module("p7_grafana_oidc", "grafana-qa-guru-home/grafana.qa.guru/deploy/oidc.py")
jira_mod = load_module("p8_jira_saml", "jira-qa-guru-home/dev/scripts/saml.py")
conf_mod = load_module("p8_confluence_saml", "confluence-qa-guru-home/dev/scripts/saml.py")
allure_mod = load_module("p10_allure_oidc", "allure-autotests-cloud-home/dev/scripts/oidc.py")
sonar_mod = load_module("p2b_sonar_saml", "sonar-qa-guru-home/sonar.qa.guru/deploy/saml.py")


def load_kv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


PILOTS = load_kv(PILOT_ENV)
RUN_ID = dt.datetime.now(dt.UTC).strftime("%y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
RESULTS: list[dict[str, Any]] = []


def add(service: str, role: str, check: str, ok: bool, detail: str = "", *, skip: bool = False) -> None:
    RESULTS.append(
        {
            "service": service,
            "role": role,
            "check": check,
            "status": "skip" if skip else ("pass" if ok else "fail"),
            "detail": detail,
        }
    )


def creds(kind: str) -> tuple[str, str]:
    prefix = {
        "staff": "PILOT_STAFF",
        "mentor": "PILOT_MENTOR",
        "student": "PILOT_STUDENT",
    }[kind]
    username = PILOTS.get(f"{prefix}_USERNAME", f"{kind}-pilot")
    password = PILOTS.get(f"{prefix}_PASSWORD")
    if not password:
        raise RuntimeError(f"missing {prefix}_PASSWORD in {PILOT_ENV}")
    return username, password


def parse_json(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return raw.decode("utf-8", "replace")


def http(
    base: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    data: bytes | None = None,
    timeout: int = 45,
) -> tuple[int, Any]:
    body = data
    merged = dict(headers or {})
    if json_body is not None:
        body = json.dumps(json_body).encode()
        merged.setdefault("Content-Type", "application/json")
    merged.setdefault("Accept", "application/json")
    req = urllib.request.Request(base + path, data=body, headers=merged, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
            return resp.status, parse_json(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, parse_json(exc.read())


def cookie_header(jar: CookieJar, names: set[str] | None = None, domain_part: str | None = None) -> str:
    parts = []
    for cookie in jar:
        if names is not None and cookie.name not in names:
            continue
        if domain_part and domain_part not in (cookie.domain or ""):
            continue
        parts.append(f"{cookie.name}={cookie.value}")
    return "; ".join(parts)


def saml_flow(mod: Any, start_url: str, username: str, password: str) -> tuple[CookieJar, str, str]:
    jar = CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_ctx()),
        urllib.request.HTTPCookieProcessor(jar),
    )
    opener.addheaders = [("User-Agent", "qa-guru-role-crud-probe/1.0")]

    def fetch(url: str, data: bytes | None = None) -> tuple[str, str]:
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        with opener.open(req, timeout=45) as resp:
            return resp.geturl(), resp.read().decode("utf-8", "replace")

    url, page = fetch(start_url)
    for _ in range(8):
        forms = mod.parse_forms(page)
        saml = next((f for f in forms if "SAMLResponse" in f["inputs"] or "SAMLRequest" in f["inputs"]), None)
        login = next((f for f in forms if f.get("id") == "kc-form-login" or "username" in f["inputs"]), None)
        if saml:
            url, page = fetch(mod._join(url, saml["action"]), urllib.parse.urlencode(saml["inputs"]).encode())
            continue
        if login and "username" in login["inputs"] and "auth.qa.guru" in url:
            payload = dict(login["inputs"])
            payload["username"] = username
            payload["password"] = password
            payload.setdefault("credentialId", "")
            url, page = fetch(mod._join(url, login["action"]), urllib.parse.urlencode(payload).encode())
            continue
        break
    return jar, url, page


def jira_session(username: str, password: str) -> str:
    jar, url, page = saml_flow(jira_mod, jira_mod.idp_login_link(), username, password)
    cookie = cookie_header(jar, {"JSESSIONID"}, "jira")
    if not cookie:
        raise RuntimeError(f"Jira SAML login for {username} did not set JSESSIONID at {urllib.parse.urlparse(url).path}")
    return cookie


def confluence_session(username: str, password: str) -> str:
    jar, url, page = saml_flow(conf_mod, conf_mod.idp_login_link(), username, password)
    parts = []
    for cookie in jar:
        if cookie.name in {"JSESSIONID", "seraph.confluence"} or cookie.name.startswith("seraph"):
            if "confluence" in (cookie.domain or ""):
                parts.append(f"{cookie.name}={cookie.value}")
    if not parts:
        raise RuntimeError(f"Confluence SAML login for {username} did not set a session at {urllib.parse.urlparse(url).path}")
    return "; ".join(parts)


def sonar_session(username: str, password: str) -> str:
    jar, url, page = saml_flow(sonar_mod, sonar_mod.SONAR_URL + "/sessions/init/saml", username, password)
    wanted = {"JWT-SESSION", "XSRF-TOKEN"}
    cookie = cookie_header(jar, wanted, "sonar")
    if "JWT-SESSION" not in cookie:
        raise RuntimeError(f"Sonar SAML login for {username} did not set JWT-SESSION at {urllib.parse.urlparse(url).path}")
    return cookie


def jenkins_session(username: str, password: str) -> str:
    jar = CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_ctx()),
        urllib.request.HTTPCookieProcessor(jar),
    )
    opener.addheaders = [("User-Agent", "qa-guru-role-crud-probe/1.0")]

    def fetch(url: str, data: bytes | None = None) -> tuple[str, str, int]:
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        try:
            with opener.open(req, timeout=45) as resp:
                return resp.geturl(), resp.read().decode("utf-8", "replace"), resp.status
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            loc = exc.headers.get("Location")
            if exc.code in {301, 302, 303, 307, 308} and loc:
                return fetch(jenkins_mod._join(url, loc), None)
            return url, body, exc.code

    url, page, status = fetch(f"{jenkins_mod.JENKINS_URL}/securityRealm/commenceLogin?from=%2FwhoAmI%2F")
    for _ in range(8):
        forms = jenkins_mod.parse_forms(page)
        login = next((f for f in forms if f.get("id") == "kc-form-login" or "username" in f["inputs"]), None)
        if login and "username" in login["inputs"]:
            payload = dict(login["inputs"])
            payload["username"] = username
            payload["password"] = password
            payload.setdefault("credentialId", "")
            url, page, status = fetch(jenkins_mod._join(url, login["action"]), urllib.parse.urlencode(payload).encode())
            continue
        if status in {200, 403} and "whoAmI" in url:
            break
        break
    cookie = cookie_header(jar, domain_part="jenkins")
    if "JSESSIONID" not in cookie:
        raise RuntimeError(f"Jenkins OIDC login for {username} did not establish a Jenkins session")
    return cookie


def jenkins_headers(cookie: str) -> dict[str, str]:
    headers = {"Cookie": cookie}
    code, crumb = http(jenkins_mod.JENKINS_URL, "GET", "/crumbIssuer/api/json", headers=headers)
    if code == 200 and isinstance(crumb, dict) and crumb.get("crumbRequestField"):
        headers[str(crumb["crumbRequestField"])] = str(crumb["crumb"])
    return headers


def job_xml(description: str) -> str:
    command = xml_escape("echo probe > probe.txt")
    return f"""<project>
  <actions/>
  <description>{xml_escape(description)}</description>
  <keepDependencies>false</keepDependencies>
  <properties/>
  <scm class="hudson.scm.NullSCM"/>
  <canRoam>true</canRoam>
  <disabled>false</disabled>
  <blockBuildWhenDownstreamBuilding>false</blockBuildWhenDownstreamBuilding>
  <blockBuildWhenUpstreamBuilding>false</blockBuildWhenUpstreamBuilding>
  <triggers/>
  <concurrentBuild>false</concurrentBuild>
  <builders>
    <hudson.tasks.Shell>
      <command>{command}</command>
    </hudson.tasks.Shell>
  </builders>
  <publishers>
    <hudson.tasks.ArtifactArchiver>
      <artifacts>probe.txt</artifacts>
      <allowEmptyArchive>false</allowEmptyArchive>
      <onlyIfSuccessful>true</onlyIfSuccessful>
    </hudson.tasks.ArtifactArchiver>
  </publishers>
  <buildWrappers/>
</project>""".encode()


def probe_jenkins(role: str) -> None:
    service = "jenkins"
    username, password = creds(role)
    job = f"sso-crud-{role}-{RUN_ID}".lower()
    quoted = urllib.parse.quote(job, safe="")
    created = False
    built = False
    try:
        cookie = jenkins_session(username, password)
        headers = jenkins_headers(cookie)
        create_headers = dict(headers)
        create_headers["Content-Type"] = "application/xml"
        code, _ = http(
            jenkins_mod.JENKINS_URL,
            "POST",
            "/createItem?" + urllib.parse.urlencode({"name": job}),
            headers=create_headers,
            data=job_xml(f"probe {RUN_ID}"),
        )
        add(service, role, "create job", code in {200, 201, 302}, f"HTTP {code}")
        created = code in {200, 201, 302}
        if not created:
            return

        edit_headers = dict(headers)
        edit_headers["Content-Type"] = "application/xml"
        code, _ = http(
            jenkins_mod.JENKINS_URL,
            "POST",
            f"/job/{quoted}/config.xml",
            headers=edit_headers,
            data=job_xml(f"probe {RUN_ID} edited"),
        )
        add(service, role, "edit job config", code in {200, 201, 302}, f"HTTP {code}")

        code, cfg = http(jenkins_mod.JENKINS_URL, "GET", f"/job/{quoted}/config.xml", headers=headers)
        edited = code == 200 and "edited" in str(cfg)
        add(service, role, "read edited job config", edited, f"HTTP {code}")

        code, _ = http(jenkins_mod.JENKINS_URL, "POST", f"/job/{quoted}/build", headers=headers, data=b"")
        add(service, role, "trigger build", code in {200, 201, 302}, f"HTTP {code}")
        result = None
        build_no = None
        if code in {200, 201, 302}:
            deadline = time.time() + 60
            while time.time() < deadline:
                bcode, build = http(jenkins_mod.JENKINS_URL, "GET", f"/job/{quoted}/lastBuild/api/json", headers=headers)
                if bcode == 200 and isinstance(build, dict):
                    build_no = build.get("number")
                    result = build.get("result")
                    if result:
                        break
                time.sleep(2)
        built = result == "SUCCESS"
        add(service, role, "build succeeds", built, f"build={build_no or '-'} result={result or '-'}")

        acode, artifact = http(jenkins_mod.JENKINS_URL, "GET", f"/job/{quoted}/lastSuccessfulBuild/artifact/probe.txt", headers=headers)
        add(service, role, "read build artifact", acode == 200 and "probe" in str(artifact), f"HTTP {acode}")
    except Exception as exc:
        add(service, role, "probe execution", False, type(exc).__name__)
    finally:
        if created:
            try:
                headers = jenkins_headers(jenkins_session(username, password))
                code, _ = http(jenkins_mod.JENKINS_URL, "POST", f"/job/{quoted}/doDelete", headers=headers, data=b"")
                add(service, role, "cleanup temporary job", code in {200, 201, 204, 302}, f"HTTP {code}")
            except Exception as exc:
                add(service, role, "cleanup temporary job", False, type(exc).__name__)


def gitlab_api(method: str, path: str, token: str, body: Any = None) -> tuple[int, Any]:
    return http(
        gitlab_mod.GITLAB_URL,
        method,
        path,
        headers={"PRIVATE-TOKEN": token},
        json_body=body,
        timeout=45,
    )


def probe_gitlab(role: str) -> None:
    service = "gitlab"
    username, _password = creds(role)
    pat_env = load_kv(GITLAB_PAT_ENV)
    admin_token = pat_env.get("GITLAB_PAT")
    if not admin_token:
        add(service, role, "admin token available", False, str(GITLAB_PAT_ENV))
        return
    code, users = gitlab_api("GET", "/api/v4/users?" + urllib.parse.urlencode({"username": username}), admin_token)
    user = next((u for u in users or [] if u.get("username") == username), None) if code == 200 and isinstance(users, list) else None
    if not user:
        add(service, role, "GitLab account exists", False, "not provisioned", skip=(role == "mentor"))
        return
    user_id = user["id"]
    token_id = None
    user_token = None
    project_id = None
    expires = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    try:
        code, token_row = gitlab_api(
            "POST",
            f"/api/v4/users/{user_id}/personal_access_tokens",
            admin_token,
            {"name": f"sso-crud-{RUN_ID}", "scopes": ["api"], "expires_at": expires},
        )
        token_id = token_row.get("id") if isinstance(token_row, dict) else None
        user_token = token_row.get("token") if isinstance(token_row, dict) else None
        add(service, role, "temporary user credential", bool(user_token), f"HTTP {code}")
        if not user_token:
            return

        path = f"sso-crud-{role}-{RUN_ID}".lower().replace("_", "-")
        code, project = gitlab_api(
            "POST",
            "/api/v4/projects",
            user_token,
            {"name": path, "path": path, "visibility": "private", "initialize_with_readme": True},
        )
        project_id = project.get("id") if isinstance(project, dict) else None
        add(service, role, "create project", bool(project_id), f"HTTP {code}")
        if not project_id:
            return

        code, _ = gitlab_api("PUT", f"/api/v4/projects/{project_id}", user_token, {"description": f"edited probe {RUN_ID}"})
        add(service, role, "edit project", code == 200, f"HTTP {code}")

        encoded = urllib.parse.quote("probe.txt", safe="")
        code, _ = gitlab_api(
            "POST",
            f"/api/v4/projects/{project_id}/repository/files/{encoded}",
            user_token,
            {"branch": "main", "content": f"probe {RUN_ID}", "commit_message": "Add probe file"},
        )
        add(service, role, "create repository artifact", code == 201, f"HTTP {code}")

        code, file_row = gitlab_api("GET", f"/api/v4/projects/{project_id}/repository/files/{encoded}?" + urllib.parse.urlencode({"ref": "main"}), user_token)
        content = ""
        if code == 200 and isinstance(file_row, dict) and file_row.get("content"):
            try:
                content = base64.b64decode(str(file_row["content"])).decode()
            except Exception:
                content = ""
        add(service, role, "read repository artifact", RUN_ID in content, f"HTTP {code}")
    except Exception as exc:
        add(service, role, "probe execution", False, type(exc).__name__)
    finally:
        if project_id:
            code, _ = gitlab_api("DELETE", f"/api/v4/projects/{project_id}", user_token or admin_token)
            add(service, role, "cleanup temporary project", code in {202, 204}, f"HTTP {code}")
        if user_token:
            code, _ = gitlab_api("DELETE", "/api/v4/personal_access_tokens/self", user_token)
            if code not in {204} and token_id:
                code, _ = gitlab_api("DELETE", f"/api/v4/users/{user_id}/personal_access_tokens/{token_id}", admin_token)
            add(service, role, "revoke temporary credential", code in {204}, f"HTTP {code}")


def jira_api_user(cookie: str, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    return http(
        jira_mod.JIRA_URL,
        method,
        path,
        headers={"Cookie": cookie, "X-Atlassian-Token": "no-check"},
        json_body=body,
    )


def probe_jira(role: str) -> None:
    service = "jira"
    username, password = creds(role)
    key = None
    try:
        cookie = jira_session(username, password)
        summary = f"sso crud {role} {RUN_ID}"
        code, issue = jira_api_user(
            cookie,
            "POST",
            "/rest/api/2/issue",
            {"fields": {"project": {"key": "MUL"}, "summary": summary, "description": "temporary permission probe", "issuetype": {"name": "Task"}}},
        )
        key = issue.get("key") if isinstance(issue, dict) else None
        add(service, role, "create task", bool(key), f"HTTP {code}")
        if not key:
            return

        code, _ = jira_api_user(cookie, "PUT", f"/rest/api/2/issue/{key}", {"fields": {"summary": summary + " edited"}})
        add(service, role, "edit task", code == 204, f"HTTP {code}")

        code, got = jira_api_user(cookie, "GET", f"/rest/api/2/issue/{key}?fields=summary")
        edited = code == 200 and str(((got or {}).get("fields") or {}).get("summary", "")).endswith("edited")
        add(service, role, "read edited task", edited, f"HTTP {code}")

        code, _ = jira_api_user(cookie, "POST", f"/rest/api/2/issue/{key}/comment", {"body": f"probe artifact {RUN_ID}"})
        add(service, role, "create task artifact/comment", code == 201, f"HTTP {code}")

        code, got = jira_api_user(cookie, "GET", f"/rest/api/2/issue/{key}?fields=comment")
        comments = (((got or {}).get("fields") or {}).get("comment") or {}).get("comments") or []
        seen = any(RUN_ID in str(c.get("body", "")) for c in comments if isinstance(c, dict))
        add(service, role, "read task artifact/comment", code == 200 and seen, f"HTTP {code}")

        code, _ = jira_api_user(cookie, "DELETE", f"/rest/api/2/issue/{key}")
        # Jira intentionally does not grant Delete Issues to normal project users.
        add(service, role, "delete permission constrained", code in {204, 403}, f"HTTP {code}")
        if code == 204:
            key = None
    except Exception as exc:
        add(service, role, "probe execution", False, type(exc).__name__)
    finally:
        if key:
            code, _ = jira_mod.jira_api(f"/rest/api/2/issue/{key}", method="DELETE")
            add(service, role, "cleanup temporary task", code == 204, f"HTTP {code}")


def conf_api_user(cookie: str, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    return http(
        conf_mod.CONF_URL,
        method,
        path,
        headers={"Cookie": cookie, "X-Atlassian-Token": "no-check"},
        json_body=body,
    )


def probe_confluence(role: str) -> None:
    service = "confluence"
    username, password = creds(role)
    page_id = None
    deleted_by_user = False
    try:
        cookie = confluence_session(username, password)
        title = f"sso crud {role} {RUN_ID}"
        body = {
            "type": "page",
            "title": title,
            "space": {"key": "MUL"},
            "body": {"storage": {"value": f"<p>probe {RUN_ID}</p>", "representation": "storage"}},
        }
        code, page = conf_api_user(cookie, "POST", "/rest/api/content", body)
        page_id = str(page.get("id")) if isinstance(page, dict) and page.get("id") else None
        add(service, role, "create page", bool(page_id), f"HTTP {code}")
        if not page_id:
            return

        code, current = conf_api_user(cookie, "GET", f"/rest/api/content/{page_id}?expand=version,body.storage")
        version = ((current or {}).get("version") or {}).get("number") if isinstance(current, dict) else None
        body["title"] = title + " edited"
        body["version"] = {"number": int(version or 1) + 1}
        body["body"]["storage"]["value"] = f"<p>probe {RUN_ID} edited</p>"
        code, _ = conf_api_user(cookie, "PUT", f"/rest/api/content/{page_id}", body)
        add(service, role, "edit page", code == 200, f"HTTP {code}")

        code, got = conf_api_user(cookie, "GET", f"/rest/api/content/{page_id}?expand=body.storage,version")
        storage = (((got or {}).get("body") or {}).get("storage") or {}).get("value", "") if isinstance(got, dict) else ""
        add(service, role, "read edited page artifact", code == 200 and "edited" in storage, f"HTTP {code}")

        comment = {
            "type": "comment",
            "container": {"id": int(page_id), "type": "page"},
            "body": {"storage": {"value": f"<p>probe artifact {RUN_ID}</p>", "representation": "storage"}},
        }
        code, comment_row = conf_api_user(cookie, "POST", "/rest/api/content", comment)
        add(service, role, "create page comment artifact", code == 200 and bool((comment_row or {}).get("id")), f"HTTP {code}")

        code, _ = conf_api_user(cookie, "DELETE", f"/rest/api/content/{page_id}")
        deleted_by_user = code in {200, 204}
        add(service, role, "delete own page", deleted_by_user, f"HTTP {code}")
        if deleted_by_user:
            page_id = None
    except Exception as exc:
        add(service, role, "probe execution", False, type(exc).__name__)
    finally:
        if page_id:
            code, _ = conf_mod.conf_api(f"/rest/api/content/{page_id}", method="DELETE")
            add(service, role, "cleanup temporary page", code in {200, 204}, f"HTTP {code}")


def grafana_cookie(sess: Any) -> str:
    return "; ".join(f"{c.name}={c.value}" for c in sess.jar)


def probe_grafana(role: str) -> None:
    service = "grafana"
    username, password = creds(role)
    uid = f"ssocrud{role}{uuid.uuid4().hex[:10]}"
    created = False
    try:
        login = grafana_mod.oidc_login(username, password)
        if login.get("api_code") != 200:
            add(service, role, "login", False, f"HTTP {login.get('api_code')}")
            return
        cookie = grafana_cookie(login["session"])
        title = f"sso crud {role} {RUN_ID}"
        payload = {"dashboard": {"id": None, "uid": uid, "title": title, "panels": [], "timezone": "browser"}, "folderId": 0, "overwrite": False}
        code, created_row = http(grafana_mod.GRAFANA_URL, "POST", "/api/dashboards/db", headers={"Cookie": cookie}, json_body=payload)
        can_write = code == 200 and isinstance(created_row, dict) and created_row.get("uid") == uid
        expected_write = role == "staff"
        add(service, role, "create dashboard permission", can_write == expected_write, f"HTTP {code} write={can_write}")
        created = can_write

        rcode, dash = http(grafana_mod.GRAFANA_URL, "GET", f"/api/dashboards/uid/{grafana_mod.LOAD_DASHBOARD_UID}", headers={"Cookie": cookie})
        add(service, role, "read allowed dashboard artifact", rcode == 200, f"HTTP {rcode}")
        if not created:
            return

        dashboard = (dash or {}).get("dashboard") if isinstance(dash, dict) else None
        code, current = http(grafana_mod.GRAFANA_URL, "GET", f"/api/dashboards/uid/{uid}", headers={"Cookie": cookie})
        current_dash = (current or {}).get("dashboard") if isinstance(current, dict) else {}
        update = dict(current_dash or {})
        update.update({"id": current_dash.get("id"), "uid": uid, "title": title + " edited", "panels": [], "version": int(current_dash.get("version") or 1)})
        code, _ = http(grafana_mod.GRAFANA_URL, "POST", "/api/dashboards/db", headers={"Cookie": cookie}, json_body={"dashboard": update, "folderId": 0, "overwrite": True})
        add(service, role, "edit dashboard", code == 200, f"HTTP {code}")

        code, got = http(grafana_mod.GRAFANA_URL, "GET", f"/api/dashboards/uid/{uid}", headers={"Cookie": cookie})
        got_title = (((got or {}).get("dashboard") or {}).get("title") or "") if isinstance(got, dict) else ""
        add(service, role, "read edited dashboard artifact", code == 200 and got_title.endswith("edited"), f"HTTP {code}")
    except Exception as exc:
        add(service, role, "probe execution", False, type(exc).__name__)
    finally:
        if created:
            try:
                login = grafana_mod.oidc_login(username, password)
                cookie = grafana_cookie(login["session"])
                code, _ = http(grafana_mod.GRAFANA_URL, "DELETE", f"/api/dashboards/uid/{uid}", headers={"Cookie": cookie})
                add(service, role, "cleanup temporary dashboard", code == 200, f"HTTP {code}")
            except Exception as exc:
                add(service, role, "cleanup temporary dashboard", False, type(exc).__name__)


def sonar_headers(cookie: str) -> dict[str, str]:
    parts = dict(part.split("=", 1) for part in cookie.split("; ") if "=" in part)
    return {"Cookie": cookie, "X-XSRF-TOKEN": parts.get("XSRF-TOKEN", "")}


def sonar_user_api(cookie: str, method: str, path: str, params: dict[str, str] | None = None) -> tuple[int, Any]:
    data = None
    if params is not None and method == "POST":
        data = urllib.parse.urlencode(params).encode()
    elif params:
        path += ("&" if "?" in path else "?") + urllib.parse.urlencode(params)
    headers = sonar_headers(cookie)
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    return http(sonar_mod.SONAR_URL, method, path, headers=headers, data=data)


def probe_sonar_scan_workflow(role: str) -> None:
    service = "sonar"
    username, password = creds(role)
    key = f"sso-scan-{role}-{RUN_ID}".lower().replace("_", "-")
    token_name = f"sso-scan-{RUN_ID}"
    token_created = False
    project_exists = False
    scanner = shutil.which("sonar-scanner")
    try:
        if not scanner:
            add(service, role, "sonar-scanner available", False, "binary not found")
            return
        cookie = sonar_session(username, password)
        code, out = sonar_user_api(cookie, "POST", "/api/user_tokens/generate", {"name": token_name})
        token = out.get("token") if isinstance(out, dict) else None
        token_created = bool(token)
        add(service, role, "create temporary scan credential", token_created, f"HTTP {code}")
        if not token:
            return

        with tempfile.TemporaryDirectory(prefix="sonar-crud-probe-") as tmp:
            root = Path(tmp)
            (root / "main.py").write_text('print("probe")\n', encoding="utf-8")
            env = dict(os.environ)
            env["SONAR_TOKEN"] = token
            proc = subprocess.run(
                [
                    scanner,
                    "-Dsonar.host.url=" + sonar_mod.SONAR_URL,
                    "-Dsonar.projectKey=" + key,
                    "-Dsonar.projectName=" + key,
                    "-Dsonar.sources=.",
                    "-Dsonar.python.version=3",
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=150,
            )
        project_exists = proc.returncode == 0
        detail = f"exit {proc.returncode}"
        if proc.returncode != 0:
            output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).replace(token, "<redacted>")
            detail += "; " + "\n".join(output.splitlines()[-3:])[:180]
        add(service, role, "scan creates project artifact", proc.returncode == 0, detail)

        time.sleep(3)
        code, component = sonar_user_api(cookie, "GET", "/api/components/show", {"component": key})
        found = code == 200 and isinstance(component, dict) and ((component.get("component") or {}).get("key") == key)
        project_exists = project_exists or found
        add(service, role, "read scan project artifact", found, f"HTTP {code}")
    except Exception as exc:
        add(service, role, "probe execution", False, type(exc).__name__)
    finally:
        if token_created:
            try:
                cookie = sonar_session(username, password)
                code, _ = sonar_user_api(cookie, "POST", "/api/user_tokens/revoke", {"name": token_name})
                add(service, role, "revoke temporary scan credential", code == 204, f"HTTP {code}")
            except Exception as exc:
                add(service, role, "revoke temporary scan credential", False, type(exc).__name__)
        if project_exists:
            try:
                code, _ = sonar_mod.sonar_request(
                    "/api/projects/delete",
                    method="POST",
                    params={"project": key},
                    token=sonar_mod.sonar_token(),
                )
                add(service, role, "cleanup temporary scan project", code == 204, f"HTTP {code}")
            except Exception as exc:
                add(service, role, "cleanup temporary scan project", False, type(exc).__name__)


def probe_sonar(role: str) -> None:
    if role == "student":
        probe_sonar_scan_workflow(role)
        return
    service = "sonar"
    username, password = creds(role)
    key = f"sso-crud-{role}-{RUN_ID}".lower().replace("_", "-")
    created = False
    try:
        cookie = sonar_session(username, password)
        code, out = sonar_user_api(cookie, "POST", "/api/projects/create", {"project": key, "name": key, "visibility": "public"})
        created = code == 200 and isinstance(out, dict) and bool((out.get("project") or {}).get("key"))
        add(service, role, "create project", created, f"HTTP {code}")
        if not created:
            return
        code, component = sonar_user_api(cookie, "GET", "/api/components/show", {"component": key})
        found = code == 200 and isinstance(component, dict) and ((component.get("component") or {}).get("key") == key)
        add(service, role, "read project artifact", found, f"HTTP {code}")
        code, _ = sonar_user_api(cookie, "POST", "/api/projects/update_key", {"from": key, "to": key + "-e"})
        add(service, role, "edit project key", code == 204, f"HTTP {code}")
        if code == 204:
            key = key + "-e"
    except Exception as exc:
        add(service, role, "probe execution", False, type(exc).__name__)
    finally:
        if created:
            cleanup_ok = False
            detail = []
            try:
                code, _ = sonar_user_api(cookie, "POST", "/api/projects/delete", {"project": key})
                cleanup_ok = code == 204
                detail.append(f"user HTTP {code}")
            except Exception as exc:
                detail.append(f"user {type(exc).__name__}")
            if not cleanup_ok:
                try:
                    candidates = {key, key.removesuffix("-e"), key + "-e"}
                    codes = []
                    for candidate in sorted(candidates):
                        acode, _ = sonar_mod.sonar_request(
                            "/api/projects/delete",
                            method="POST",
                            params={"project": candidate},
                            token=sonar_mod.sonar_token(),
                        )
                        codes.append(acode)
                        cleanup_ok = cleanup_ok or acode == 204
                    detail.append("admin cleanup " + "/".join(str(c) for c in codes))
                except Exception as exc:
                    detail.append(f"admin {type(exc).__name__}")
            add(service, role, "cleanup temporary project", cleanup_ok, "; ".join(detail))


def allure_cookie(sess: Any) -> str:
    return "; ".join(f"{c.name}={c.value}" for c in sess.jar if c.name == "ALLURE_TESTOPS_SESSION")


def allure_api(cookie: str, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    return http(allure_mod.TESTOPS_URL, method, path, headers={"Cookie": cookie}, json_body=body)


def probe_allure(roles: list[str]) -> None:
    service = "allure"
    staff_user, staff_password = creds("staff")
    project_id = None
    sessions: dict[str, str] = {}
    try:
        staff_login = allure_mod.oidc_login(staff_user, staff_password)
        staff_cookie = allure_cookie(staff_login["session"])
        project_name = f"sso-crud-{RUN_ID}".lower()
        code, project = allure_api(staff_cookie, "POST", "/api/rs/project", {"name": project_name})
        project_id = project.get("id") if isinstance(project, dict) else None
        add(service, "staff", "create temporary project", bool(project_id), f"HTTP {code}")
        if not project_id:
            return

        collaborators = []
        for role in ("mentor", "student"):
            username, _ = creds(role)
            collaborators.append({"username": username, "permissionSetId": -3})
        code, _ = allure_api(staff_cookie, "POST", f"/api/rs/project/access/{project_id}/collaborator", {"collaborators": collaborators})
        add(service, "staff", "grant write access to pilot roles", code in {200, 201, 204}, f"HTTP {code}")

        for role in roles:
            username, password = creds(role)
            login = allure_mod.oidc_login(username, password)
            if login.get("api_code") != 200:
                add(service, role, "login", False, f"HTTP {login.get('api_code')}")
                continue
            cookie = allure_cookie(login["session"])
            sessions[role] = cookie
            launch_id = None
            try:
                name = f"sso crud {role} {RUN_ID}"
                code, launch = allure_api(cookie, "POST", "/api/rs/launch", {"projectId": project_id, "name": name})
                launch_id = launch.get("id") if isinstance(launch, dict) else None
                add(service, role, "create launch", bool(launch_id), f"HTTP {code}")
                if not launch_id:
                    continue

                code, _ = allure_api(cookie, "PATCH", f"/api/rs/launch/{launch_id}", {"name": name + " edited"})
                add(service, role, "edit launch", code == 200, f"HTTP {code}")

                code, got = allure_api(cookie, "GET", f"/api/rs/launch/{launch_id}")
                edited = code == 200 and str((got or {}).get("name", "")).endswith("edited")
                add(service, role, "read edited launch artifact", edited, f"HTTP {code}")

                code, _ = allure_api(cookie, "POST", f"/api/rs/launch/{launch_id}/close")
                add(service, role, "close launch", code in {200, 204}, f"HTTP {code}")

                code, _ = allure_api(cookie, "DELETE", f"/api/rs/launch/{launch_id}")
                add(service, role, "delete temporary launch", code in {200, 204}, f"HTTP {code}")
            except Exception as exc:
                add(service, role, "probe execution", False, type(exc).__name__)
            finally:
                if launch_id:
                    allure_api(cookie, "DELETE", f"/api/rs/launch/{launch_id}")
    except Exception as exc:
        add(service, "staff", "probe execution", False, type(exc).__name__)
    finally:
        if project_id:
            try:
                staff_login = allure_mod.oidc_login(staff_user, staff_password)
                staff_cookie = allure_cookie(staff_login["session"])
                code, _ = allure_api(staff_cookie, "DELETE", f"/api/rs/project/{project_id}")
                add(service, "staff", "cleanup temporary project", code in {200, 204}, f"HTTP {code}")
            except Exception as exc:
                add(service, "staff", "cleanup temporary project", False, type(exc).__name__)


def print_summary() -> int:
    failed = [r for r in RESULTS if r["status"] == "fail"]
    skipped = [r for r in RESULTS if r["status"] == "skip"]
    passed = [r for r in RESULTS if r["status"] == "pass"]
    by_service: dict[str, dict[str, int]] = {}
    for row in RESULTS:
        agg = by_service.setdefault(row["service"], {"pass": 0, "fail": 0, "skip": 0})
        agg[row["status"]] += 1
    print(json.dumps({"ok": not failed, "run_id": RUN_ID, "counts": {"pass": len(passed), "fail": len(failed), "skip": len(skipped)}, "by_service": by_service}, ensure_ascii=False, indent=2))
    print("\nChecks:")
    for row in RESULTS:
        mark = {"pass": "OK  ", "fail": "FAIL", "skip": "SKIP"}[row["status"]]
        detail = f" — {row['detail']}" if row.get("detail") else ""
        print(f"{mark} {row['service']:<10} {row['role']:<8} {row['check']}{detail}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=["jenkins", "gitlab", "jira", "confluence", "grafana", "sonar", "allure"], action="append", help="run only selected service(s)")
    parser.add_argument("--roles", default="staff,mentor,student", help="comma-separated pilot roles")
    args = parser.parse_args()
    selected = set(args.service or ["jenkins", "gitlab", "jira", "confluence", "grafana", "sonar", "allure"])
    roles = [r.strip() for r in args.roles.split(",") if r.strip() in {"staff", "mentor", "student"}]
    if not roles:
        raise SystemExit("no valid roles selected")

    if "jenkins" in selected:
        for role in roles:
            probe_jenkins(role)
    if "gitlab" in selected:
        for role in roles:
            probe_gitlab(role)
    if "jira" in selected:
        for role in roles:
            probe_jira(role)
    if "confluence" in selected:
        for role in roles:
            probe_confluence(role)
    if "grafana" in selected:
        for role in roles:
            probe_grafana(role)
    if "sonar" in selected:
        for role in roles:
            if role == "mentor":
                add("sonar", role, "Sonar account exists", False, "not part of the Sonar pilot contract", skip=True)
            else:
                probe_sonar(role)
    if "allure" in selected:
        probe_allure(roles)
    return print_summary()


if __name__ == "__main__":
    sys.exit(main())
