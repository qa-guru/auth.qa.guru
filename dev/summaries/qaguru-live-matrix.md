# Живая матрица Keycloak `qaguru` × `*.qa.guru`

**Снято:** 2026-12-05T15:29:58Z · realm [auth.qa.guru](https://auth.qa.guru) · пилоты `staff-pilot, mentor-pilot, student-pilot`, не `svasenkov`.

Не LDAP. Не P9 (клиент `learn` есть, продукт не спавнили). Секреты не в git и не в этом файле.

Источник правды realm-as-code — [`../realm/qaguru-realm.json`](../realm/qaguru-realm.json). Live export — gitignored `dev/export/`.

## Realm live vs git

- Клиенты (без builtin): git **14**, live **15**.
- Только git: `—`
- Только live: `dozzle`
- Группы git: `/contour, /mentors, /staff, /students`
- Группы live extra: `—`
- Группы missing live: `—`
- GitHub IdP git.enabled=`False` live.enabled=`True` — в файле **false** + `${ENV}` намеренно (кнопка без credentials).
- Людей в realm: **252**. Пилоты: `staff-pilot` yes, `mentor-pilot` yes, `student-pilot` yes. `svasenkov`: present-live-staff (живой staff, не приёмка).

### Осмысленный drift (не UUID / не masked secret / не default flow)

| Путь | git | live |
|------|-----|------|
| `drawio.mappers` | [{"name": "groups", "protocolMapper": "oidc-group-membership-mapper", "config": {"access.token.claim": "true", "claim… | [{"name": "groups", "protocolMapper": "oidc-group-membership-mapper", "config": {"access.token.claim": "true", "claim… |
| `gitlab.attributes.post.logout.redirect.uris` | — | "+##https://gitlab.qa.guru/" |
| `https://confluence.qa.guru.attributes.post.logout.redirect.uris` | — | "https://confluence.qa.guru/" |
| `https://confluence.qa.guru.mappers` | [{"name": "email", "protocolMapper": "saml-user-property-mapper", "config": {"attribute.name": "email", "attribute.na… | [{"name": "email", "protocolMapper": "saml-user-property-mapper", "config": {"attribute.name": "email", "attribute.na… |
| `https://jira.qa.guru.attributes.post.logout.redirect.uris` | — | "https://jira.qa.guru/" |
| `https://jira.qa.guru.mappers` | [{"name": "email", "protocolMapper": "saml-user-property-mapper", "config": {"attribute.name": "email", "attribute.na… | [{"name": "email", "protocolMapper": "saml-user-property-mapper", "config": {"attribute.name": "email", "attribute.na… |
| `learn.mappers` | [{"name": "groups", "protocolMapper": "oidc-group-membership-mapper", "config": {"access.token.claim": "true", "claim… | [{"name": "groups", "protocolMapper": "oidc-group-membership-mapper", "config": {"access.token.claim": "true", "claim… |
| `oauth2-proxy.mappers` | [{"name": "groups", "protocolMapper": "oidc-group-membership-mapper", "config": {"access.token.claim": "true", "claim… | [{"name": "groups", "protocolMapper": "oidc-group-membership-mapper", "config": {"access.token.claim": "true", "claim… |
| `sonar.attributes.post.logout.redirect.uris` | — | "+##https://sonar.qa.guru/" |

## `*.qa.guru` (GoDaddy DNS A/AAAA/CNAME)

| Host | DNS | HTTP | Класс | IdP / break-glass |
|------|-----|------|-------|-------------------|
| [allure-notifications.qa.guru](https://allure-notifications.qa.guru/) | CNAME qa-guru.github.io | 200  | public | GitHub Pages builder |
| [allure.niffler-stage.qa.guru](https://allure.niffler-stage.qa.guru/) | A 212.92.101.15 | 200  | zoo | niffler, own auth on auth.niffler.* |
| [allure.niffler.qa.guru](https://allure.niffler.qa.guru/) | A 212.92.101.15 | 200  | zoo | niffler, own auth on auth.niffler.* |
| [allure.notifications.qa.guru](https://allure.notifications.qa.guru/) | A 89.248.193.83 | 200  | public | 301 → allure-notifications |
| [allure.qa.guru](https://allure.qa.guru/) | A 95.213.184.67 | 200  | SSO A oidc | client `testops` · /login/system |
| [api.niffler-stage.qa.guru](https://api.niffler-stage.qa.guru/) | A 212.92.101.15 | 401  | zoo | niffler, own auth on auth.niffler.* |
| [api.niffler.qa.guru](https://api.niffler.qa.guru/) | A 212.92.101.15 | 401  | zoo | niffler, own auth on auth.niffler.* |
| [app.qa.guru](https://app.qa.guru/) | A 212.92.101.15 | 200  | other |  |
| [auth.niffler-stage.qa.guru](https://auth.niffler-stage.qa.guru/) | A 212.92.101.15 | 200  | teaching-auth | niffler-auth stage, not qaguru |
| [auth.niffler.qa.guru](https://auth.niffler.qa.guru/) | A 212.92.101.15 | 200  | teaching-auth | niffler-auth Spring AS (course), not qaguru |
| [auth.qa.guru](https://auth.qa.guru/) | A 95.213.181.139 | 200 → IdP | machine/idp | IdP itself |
| [autoconfig.qa.guru](https://autoconfig.qa.guru/) | CNAME autoconfig.beget.com | None URLError  | mail | mail autoconfig |
| [autodiscover.qa.guru](https://autodiscover.qa.guru/) | CNAME autodiscover.beget.com | None URLError  | mail | mail autoconfig |
| [book-club.qa.guru](https://book-club.qa.guru/) | A 212.92.101.15 | 200  | public | book club, public |
| [bookclub.qa.guru](https://bookclub.qa.guru/) | CNAME book-club.qa.guru | 200  | public | 301 → book-club |
| [confluence.qa.guru](https://confluence.qa.guru/) | A 212.92.101.15 | 200  | SSO A saml | client `https://confluence.qa.guru` · auth_fallback admin |
| [demo.qa.guru](https://demo.qa.guru/) | A 212.92.101.15 | 200  | public | one-page-form mirror, public |
| [dozzle.cb.qa.guru](https://dozzle.cb.qa.guru/) | A 212.92.101.15 | 200 → IdP | zoo | cb_* compose, not school SSO |
| [drawio.qa.guru](https://drawio.qa.guru/) | A 212.92.101.15 | 200 → IdP | other |  |
| [gitlab.qa.guru](https://gitlab.qa.guru/) | A 212.92.101.15 | 200  | SSO A oidc | client `gitlab` · local root |
| [grafana.qa.guru](https://grafana.qa.guru/) | A 89.248.193.83 | 200 → IdP | SSO A oidc | client `grafana` · password form admin |
| [jenkins.qa.guru](https://jenkins.qa.guru/) | A 89.248.193.83 | 200  | SSO A oidc | client `jenkins` · escapeHatch admin |
| [jira.qa.guru](https://jira.qa.guru/) | A 212.92.101.15 | 200  | SSO A saml | client `https://jira.qa.guru` · auth_fallback admin |
| [lab.qa.guru](https://lab.qa.guru/) | A 212.92.101.15 | 200  | public | course lab, public |
| [learn.qa.guru](https://learn.qa.guru/) | A 212.92.101.15 | 200  | SSO A oidc | client `learn` · parked P9, not this window |
| [lms.qa.guru](https://lms.qa.guru/) | A 212.92.101.15 | 200  | lms | LMS/registry; P9 not this window |
| [load.qa.guru](https://load.qa.guru/) | A 212.92.101.15 | 200  | other |  |
| [medium.cb.qa.guru](https://medium.cb.qa.guru/) | A 212.92.101.15 | 404  | zoo | cb_* compose, not school SSO |
| [minecraft.qa.guru](https://minecraft.qa.guru/) | A 188.68.221.217 | None URLError  | zoo | minecraft |
| [mods.minecraft.qa.guru](https://mods.minecraft.qa.guru/) | A 188.68.221.217 | None URLError  | zoo | minecraft |
| [niffler-stage.qa.guru](https://niffler-stage.qa.guru/) | A 212.92.101.15 | 200  | zoo | niffler, own auth on auth.niffler.* |
| [niffler.qa.guru](https://niffler.qa.guru/) | A 212.92.101.15 | 200  | zoo | niffler, own auth on auth.niffler.* |
| [ollama.qa.guru](https://ollama.qa.guru/) | A 87.228.124.24 | None URLError  | machine/idp | GPU spike, basic auth, not SSO |
| [panel.minecraft.qa.guru](https://panel.minecraft.qa.guru/) | A 188.68.221.217 | None URLError  | zoo | minecraft |
| [provisioning.qa.guru](https://provisioning.qa.guru/) | A 212.92.101.15 | 401  | lms | LMS/registry; P9 not this window |
| [qa.guru](https://qa.guru/) | A 87.236.16.18 | 200  | public | apex WP + /u/{handle} |
| [rare.cb.qa.guru](https://rare.cb.qa.guru/) | A 212.92.101.15 | 404  | zoo | cb_* compose, not school SSO |
| [realworld-stage.qa.guru](https://realworld-stage.qa.guru/) | A 212.92.101.15 | 200  | zoo | realworld teaching app |
| [realworld.qa.guru](https://realworld.qa.guru/) | A 212.92.101.15 | 200  | zoo | realworld teaching app |
| [school.qa.guru](https://school.qa.guru/) | A 178.248.237.90 | 404  | public | GetCourse, not school IdP |
| [selenoid.qa.guru](https://selenoid.qa.guru/) | A 89.248.192.30 | 200  | SSO B oidc-edge | client `oauth2-proxy` · Basic htpasswd |
| [sonar.qa.guru](https://sonar.qa.guru/) | A 89.248.193.83 | 200 → IdP | SSO A saml | client `sonar` · local admin |
| [vault.qa.guru](https://vault.qa.guru/) | ? not in Selectel A/CNAME dump | None URLError  | machine/idp | Vault token; Keycloak secrets stay off Vault |
| [welldone.cb.qa.guru](https://welldone.cb.qa.guru/) | A 212.92.101.15 | 404  | zoo | cb_* compose, not school SSO |
| [www.qa.guru](https://www.qa.guru/) | A 87.236.16.18 | 200  | public | Beget WP 301 → apex |
| [www1.qa.guru](https://www1.qa.guru/) | A 176.57.64.67 | 404  | external | www1 leftover — probe |

## Break-glass (IdP **не** гасили)

Форма/вызов локального входа при живом Keycloak. Полный `docker stop` IdP — в окнах P2b–P5 / Jira / Confluence, здесь не повторяли: активный чат, общий IdP.

| Сервис | Проба | HTTP | ok |
|--------|-------|------|----|
| jira.qa.guru | `/login.jsp?auth_fallback` | 200 | yes |
| confluence.qa.guru | `/login.action?auth_fallback` | 200 | yes |
| grafana.qa.guru | `/login` | 200 | no |
| jenkins.qa.guru | `/login` | 200 | no |
| gitlab.qa.guru | `/users/sign_in` | 200 | no |
| sonar.qa.guru | `/sessions/new` | 200 | no |
| allure.qa.guru | `/login/system` | 200 | yes |
| selenoid.qa.guru | `/wd/hub/status` | 401 | yes |

## Login-check пилотов (не svasenkov)

| Сервис | exit | пилоты в выводе | заметка |
|--------|------|-----------------|--------|
| jenkins | 0 | staff-pilot, mentor-pilot, student-pilot |  |
| gitlab | 1 | staff-pilot, student-pilot |  |
| grafana | 0 | staff-pilot, mentor-pilot, student-pilot |  |
| sonar | 0 | staff-pilot, student-pilot |  |
| jira | 0 | staff-pilot, mentor-pilot, student-pilot |  |
| confluence | 0 | staff-pilot, mentor-pilot, student-pilot |  |
| allure | 0 | staff-pilot, mentor-pilot, student-pilot |  |
| selenoid | 2 | — |  |

## Вне этого окна

- LDAP не поднимали.
- P9 / cut GC не спавнили; клиент `learn` сверён как запись realm, не как продукт.

Пересъём: `python projects/services-home/auth-qa-guru-home/auth.qa.guru/dev/scripts/reconcile-qaguru.py --prod`
