# QA automation: device flow для `selenoidToken`

Цель: пользователь получает **только свой** `selenoidToken` через Keycloak Account REST API, без SSO password в automation, без cookies и без scraping Account Console.

Клиент: **`qa-automation-device`**. Это public OIDC client: secret отсутствует, Standard/Direct/Implicit flow выключены, service account выключен, разрешён только OAuth 2.0 Device Authorization Grant. Access token живёт 60 секунд и не содержит `selenoidToken` в JWT. Через scope mapping клиент получает только `account:view-profile`; `manage-account`, admin roles и Admin API ему не нужны. Для self-service token broker клиент также публикует в OIDC `profile` и собственные group memberships пользователя (`groups`) — не чужие данные и не `selenoidToken`.

## Bootstrap: одно интерактивное подтверждение

1. Automation вызывает:

   ```http
   POST /realms/qaguru/protocol/openid-connect/auth/device
   Content-Type: application/x-www-form-urlencoded

   client_id=qa-automation-device&scope=openid
   ```

2. Keycloak возвращает `device_code`, `user_code`, `verification_uri`, `verification_uri_complete`, `expires_in`, `interval`. Это временные credential material: не писать в журнал, файл теста, report, fixture или git. CLI может показать пользователю `verification_uri` и `user_code` интерактивно, но не должен сохранять их.
3. Пользователь один раз открывает verification URL в браузере, входит в Keycloak и подтверждает доступ. Automation не принимает и не хранит SSO password.
4. Automation polling'ом вызывает не чаще `interval`:

   ```http
   POST /realms/qaguru/protocol/openid-connect/token
   Content-Type: application/x-www-form-urlencoded

   client_id=qa-automation-device&grant_type=urn:ietf:params:oauth:grant-type:device_code&device_code=<redacted>
   ```

   Grant type именно `urn:ietf:params:oauth:grant-type:device_code` (RFC 8628 / Keycloak discovery), без `oauth2` в URN.

   До подтверждения ожидаем `authorization_pending`. После подтверждения ответ содержит access token и refresh token.

## Чтение только своего токена

```http
GET /realms/qaguru/account/
Accept: application/json
Authorization: Bearer <redacted-access-token>
```

Нужно прочитать только `attributes.selenoidToken[0]` и сразу записать значение во внешний credentials file локальной машины. Не передавать response в логи, Allure, JUnit XML, fixtures, git или plaintext diagnostics. Account API не принимает service account tokens и не имеет параметра «чужой username»: токен всегда привязан к пользователю, прошедшему device approval.

## Хранение refresh token

- Рекомендуемое место: OS keychain. Допустимый минимум: файл вне репозитория, например `~/.config/qa-guru/qa-automation-device.json`, владелец-only `0600`.
- Access token не хранить: он нужен только для немедленного вызова Account API.
- Refresh token хранится вне git и никогда не печатается. После каждого refresh automation обязана **атомарно перезаписать** credential file новым refresh token, потому что rotation включена realm-wide (`revokeRefreshToken=true`, `refreshTokenMaxReuse=10`; bounded reuse нужен только как защита от concurrent refresh в non-single-flight клиентах вроде Jenkins oic-auth). Automation всё равно считает старый refresh token невалидным после успешного refresh.
- Полностью non-interactive bootstrap без первого device approval не существует безопасно. Не заменять его общим service account: такой service account, читающий чужие user attributes, является credential-harvesting риском. Обновление по уже выданному refresh token non-interactive, пока жива пользовательская client session.

Refresh call:

```http
POST /realms/qaguru/protocol/openid-connect/token
Content-Type: application/x-www-form-urlencoded

client_id=qa-automation-device&grant_type=refresh_token&refresh_token=<redacted>
```

## Отзыв пользователем и rollback

Пользователь может завершить сессию `qa-automation-device` в Account Console → Sessions или попросить администратора удалить client session. Для локального credential file достаточно удалить файл; серверный refresh token при этом остаётся до конца session, поэтому при подозрении на утечку нужен именно отзыв session.

Rollback на стороне IdP:

```bash
python scripts/ensure-qa-automation-device-client.py --prod --disable --revoke-sessions
python scripts/apply-refresh-token-rotation.py --prod --disable   # только если rotation включали ради этого rollout
```

`--disable --revoke-sessions` выключает client и удаляет только его user sessions; после этого refresh tokens клиента не работают. Уже выданные access tokens короткоживущие (60 секунд) и не отзываются точечно — это осознанный компромисс stateless OIDC access tokens.

## Rollout production

Прод руками в Admin Console не меняем. Источник истины — `dev/realm/qaguru-realm.json`; на уже живом realm применяем скрипты с `--prod` только в отдельно подтверждённом окне:

```bash
python scripts/ensure-qa-automation-device-client.py --prod
python scripts/apply-refresh-token-rotation.py --prod
python scripts/ensure-qa-automation-device-client.py --prod --verify-only
```

Важно: у Keycloak нет per-client refresh-token rotation, настройка realm-wide. Поэтому production enable — отдельный approval даже при наличии скрипта. Приёмка на изолированном стенде:

```bash
python scripts/ensure-qa-automation-device-client.py
python scripts/apply-refresh-token-rotation.py
node scripts/device-selenoid-token-check.mjs
python scripts/verify-realm.py
```

`device-selenoid-token-check.mjs` использует admin API только для seed/restore временных значений у demo-пользователей изолированного стенда. Это не production automation path и не образец для CI.
