# TODO: многопользовательский HTTP MCP с OAuth

Цель: переделать HTTP-сервер `garmin-mcp` в многопользовательский:

- у каждого пользователя свой Garmin-аккаунт и свой набор OAuth-токенов;
- доступ к MCP — по OAuth 2.1 (встроенный authorization server MCP SDK): клиент динамически регистрируется, пользователь входит на `/oauth/login` по имени и паролю, получает access/refresh-токены;
- логин Garmin выполняется через CLI на сервере: `garmin-mcp user add <name>` + `garmin-mcp auth <name>`;
- HTTP-авторизация — через встроенный механизм MCP SDK v2: `AuthSettings` + `OAuthAuthorizationServerProvider` (`auth_server_provider`);
- однопользовательский режим (`stdio`) сохраняется; HTTP всегда работает через OAuth.

`mcp` уже на последней версии `2.4.1` (`mcp>=2.4.1,<3`), обновление зависимостей и новые зависимости не требуются.

## OAuth-авторизация (ветка `feat/oauth`, выполнено)

- [x] Провайдер `GarminOAuthProvider` в `src/garmin_mcp/oauth.py` поверх `OAuthAuthorizationServerProvider`.
- [x] Хранение клиентов, кодов и хешей access/refresh-токенов в `<GARMIN_MCP_DATA_DIR>/oauth.json` (`0600`, атомарная запись).
- [x] Страница входа `/oauth/login` (GET/POST), проверка имени и пароля по `users.json`, PKCE и одноразовые коды.
- [x] Ротация refresh-токенов, отзыв по grant, инвалидация токенов при удалении пользователя.
- [x] `AuthSettings` с issuer/resource URL, DCR и revocation; `GARMIN_MCP_PUBLIC_URL` для внешнего HTTPS-адреса.
- [x] Формат `users.json` обновлён до версии 2 (`password_sha256`); совместимость со старыми API-ключами удалена.
- [x] Обновлены CLI (`rotate-password`), тесты, README и Docker Compose.

Старые этапы ниже описывают исходную реализацию с API-ключами (история); ключи стали паролями входа в OAuth.

---

## Этап 1. Хранилище пользователей и ключей

- [x] Создать модуль `src/garmin_mcp/users.py`.
- [x] Реализовать `get_data_dir()`: `GARMIN_MCP_DATA_DIR`, по умолчанию `~/.garmin-mcp`.
- [x] Реализовать `get_users_file()`: `<data-dir>/users.json`.
- [x] Определить структуру хранения:
  - [x] `<data-dir>/users.json` с правами `0600`;
  - [x] `<data-dir>/users/<name>/garmin_tokens.json` с правами `0600`, папка `0700`.
- [x] Реализовать формат `users.json`:
  ```json
  {
    "version": 2,
    "users": {
      "alice": {
        "password_sha256": "...",
        "is_cn": false,
        "created_at": "2026-..."
      }
    }
  }
  ```
- [x] В `users.json` хранить только SHA-256 ключа, сам ключ показывать один раз при создании.
- [x] Реализовать `load_users()` / `save_users()`:
  - [x] атомарная запись;
  - [x] права `0600`;
  - [x] валидация схемы.
- [x] Реализовать `validate_username(name)`:
  - [x] только `[a-z0-9][a-z0-9_-]{0,63}`;
  - [x] защита от выхода за пределы каталога.
- [x] Реализовать `hash_key(key)`.
- [x] Реализовать `add_user(name, is_cn=False) -> key`:
  - [x] генерация ключа через `secrets.token_urlsafe(32)`.
- [x] Реализовать `list_users()`.
- [x] Реализовать `rotate_key(name) -> new_key`.
- [x] Реализовать `remove_user(name)`:
  - [x] удаление записи;
  - [x] удаление папки токенов пользователя.
- [x] Реализовать `find_user_by_key(key) -> username | None`.
- [x] Реализовать `user_token_path(name)`.
- [x] Реализовать `user_is_cn(name)`.
- [x] Реализовать горячую перезагрузку `users.json` по изменению `mtime`:
  - [x] изменения через `docker exec` применяются без перезапуска сервера;
  - [x] при изменении файла сбрасывать кэш клиентов для удалённых/изменённых пользователей.

---

## Этап 2. CLI

### `garmin-mcp user ...`

- [x] Добавить подкоманды `user` в `src/garmin_mcp/cli.py`.
- [x] Создать модуль `src/garmin_mcp/user_cli.py` (или аналогичный).
- [x] Реализовать `garmin-mcp user add <name> [--is-cn]`:
  - [x] создаёт пользователя;
  - [x] генерирует ключ;
  - [x] печатает ключ один раз с предупреждением сохранить его.
- [x] Реализовать `garmin-mcp user list`:
  - [x] имя;
  - [x] регион;
  - [x] наличие токенов;
  - [x] префикс хеша ключа (не сам ключ).
- [x] Реализовать `garmin-mcp user rotate-key <name>`:
  - [x] заменяет ключ;
  - [x] старый ключ сразу перестаёт работать.
- [x] Реализовать `garmin-mcp user remove <name>`:
  - [x] удаляет пользователя и токены.

### `garmin-mcp auth <name>`

- [x] Расширить `src/garmin_mcp/auth_cli.py`.
- [x] `garmin-mcp auth alice`:
  - [x] находит пользователя в `users.json`;
  - [x] берёт его `is_cn`;
  - [x] берёт его каталог токенов `<data>/users/alice`;
  - [x] запускает существующий интерактивный логин (email, пароль, MFA);
  - [x] сохраняет токены в `<data>/users/alice/garmin_tokens.json`.
- [x] Поддержать для пользователя:
  - [x] `--force-reauth`;
  - [x] `--verify`;
  - [x] `--diagnose`.
- [x] При неизвестном пользователе выводить понятную ошибку и подсказку `garmin-mcp user add alice`.
- [x] `garmin-mcp auth` без имени сохраняет текущее поведение для однопользовательского режима.
- [x] `garmin-mcp-auth` остаётся legacy-точкой входа.

---

## Этап 3. HTTP-авторизация через MCP SDK

- [x] Переделать `src/garmin_mcp/http_auth.py`.
- [x] Убрать кастомный `BearerTokenGate` и `install_http_bearer_auth`.
- [x] Реализовать `GarminTokenVerifier` по протоколу `mcp.server.auth.provider.TokenVerifier`:
  ```python
  class GarminTokenVerifier:
      async def verify_token(self, token: str) -> AccessToken | None:
          # 1. hash_key(token) -> пользователь в users.json
          # 2. AccessToken(
          #        token=token,
          #        client_id=username,
          #        subject=username,
          #        scopes=[],
          #    )
          # 3. None, если ключ неизвестен
  ```
- [x] Поддержать legacy-режим:
  - [x] если пользователей нет, но задан `GARMIN_MCP_HTTP_TOKEN`, verifier принимает этот токен;
  - [x] возвращает `subject="default"` (аккаунт из env);
  - [x] если `users.json` содержит пользователей, используются только пользовательские ключи.
- [x] Подключить SDK-авторизацию в `src/garmin_mcp/__init__.py`:
  ```python
  MCPServer(
      "Garmin Connect v1.0",
      auth=AuthSettings(
          issuer_url=f"http://{http_host}:{http_port}",
          resource_server_url=None,
      ),
      token_verifier=verifier,
  )
  ```
- [x] `resource_server_url=None`, чтобы SDK не публиковал OAuth protected-resource metadata и клиенты не уходили в OAuth-дискавери.
- [x] `issuer_url` обязателен для модели, при `resource_server_url=None` фактически не используется.
- [x] `auth`/`token_verifier` передавать только для HTTP-транспортов.
- [x] Оставить `/healthz` и `/readyz` открытыми кастомными маршрутами.
- [x] Сохранить предупреждение при `GARMIN_MCP_HOST=0.0.0.0` без пользователей и без legacy-токена.
- [x] Использовать бонусы SDK:
  - [x] разбор `Authorization: Bearer`;
  - [x] `401` и `WWW-Authenticate`;
  - [x] contextvar с проверенным токеном;
  - [x] привязка stateful MCP-сессии к владельцу ключа.

---

## Этап 4. Per-user Garmin-клиенты

- [x] Создать модуль `src/garmin_mcp/user_clients.py` (или аналогичный).
- [x] Реализовать `RoutingGarminProxy`:
  - [x] при обращении к методу смотрит `mcp.server.auth.middleware.auth_context.get_access_token()`;
  - [x] если `AccessToken` есть — берёт `access_token.subject` (имя пользователя);
  - [x] если `None` — использует legacy/default клиент (stdio и однопользовательский режим);
  - [x] возвращает метод `_GarminProxy` для нужного пользователя.
- [x] Реализовать `UserClientManager`:
  - [x] `get_client(username)`;
  - [x] находит пользователя в store с учётом hot-reload;
  - [x] проверяет кэш;
  - [x] при отсутствии клиента создаёт `Garmin(is_cn=...)`;
  - [x] вызывает `login(tokenstore=<user_token_path>)` без пароля;
  - [x] оборачивает в `_GarminProxy` с таймаутом и трансляцией ошибок;
  - [x] кэширует успешный клиент;
  - [x] ошибку логина не кэширует, чтобы следующий запрос мог повторить попытку.
- [x] Добавить per-user `threading.Lock`:
  - [x] синхронный Garmin-клиент не гарантирует потокобезопасность;
  - [x] вызовы уже выполняются в worker-потоках через `_off_event_loop`.
- [x] Обеспечить сохранение обновлённых токенов в папку конкретного пользователя.
- [x] Сделать ошибки токенов user-aware:
  - [x] подсказка `Run 'garmin-mcp auth alice' to refresh tokens...`;
  - [x] вместо общего `garmin-mcp-auth`.
- [x] Реализовать режимы работы сервера:
  - [x] **Multi-user HTTP** — `users.json` содержит пользователей:
    - [x] на старте не логинимся под env-аккаунтом;
    - [x] каждый MCP-запрос получает пользователя из Bearer-ключа;
    - [x] клиент создаётся лениво при первом обращении.
  - [x] **Legacy single-user HTTP / stdio** — как сейчас:
    - [x] env `GARMIN_EMAIL` / `GARMIN_PASSWORD` / `GARMINTOKENS`;
    - [x] фоновый `_PendingGarminClient` и текущий `/readyz`.
- [x] Обновить `/readyz` в multi-user режиме:
  ```json
  {"status": "ready", "mode": "multi-user", "users": 2}
  ```
  - [x] ready, если конфиг пользователей успешно прочитан;
  - [x] ошибки авторизации конкретного пользователя показываются при его tool-вызове, а не ломают readiness всего сервера.

---

## Этап 5. Изоляция локальных настроек

- [x] Сделать конфиг `set_fit_download_dir` per-user:
  - [x] для пользователя `alice` — `<data>/users/alice/fit_config.json`;
  - [x] для legacy-режима — прежний путь / `GARMIN_FIT_CONFIG`.
- [x] Изменения в `src/garmin_mcp/activity_analysis.py`.

---

## Этап 6. Тесты

### Unit

- [x] `tests/unit/test_users.py`:
  - [x] add/list/rotate/remove;
  - [x] ключ не хранится в открытом виде;
  - [x] права файлов;
  - [x] валидация имён;
  - [x] битый/отсутствующий `users.json`;
  - [x] hot-reload по `mtime`.
- [x] `tests/unit/test_user_cli.py` / расширение `test_cli.py`:
  - [x] диспетчеризация `garmin-mcp user add/list/rotate-key/remove`;
  - [x] `garmin-mcp auth alice` выбирает правильный token path и `is_cn`;
  - [x] неизвестный пользователь;
  - [x] legacy `garmin-mcp auth` без имени.
- [x] Обновить `tests/unit/test_http_bearer_token.py`:
  - [x] SDK-шный `401`, `WWW-Authenticate`;
  - [x] валидный ключ пользователя;
  - [x] неизвестный ключ;
  - [x] legacy `GARMIN_MCP_HTTP_TOKEN`;
  - [x] `/healthz` и `/readyz` без авторизации;
  - [x] отсутствие warning при наличии пользователей.
- [x] `tests/unit/test_user_clients.py`:
  - [x] разные `AccessToken.subject` возвращают разных Garmin-клиентов;
  - [x] отсутствие токена → default-клиент;
  - [x] кэширование клиента;
  - [x] ошибка логина не кэшируется;
  - [x] обращение к `.client`;
  - [x] per-user lock.
- [x] Обновить `tests/unit/test_server_startup.py` и `test_config_loading.py`:
  - [x] наличие/отсутствие `users.json` корректно выбирает режим;
  - [x] изолировать `GARMIN_MCP_DATA_DIR` в тестах через фикстуру/`tmp_path`.

### Integration

- [x] Поднять HTTP app с двумя пользователями и подменёнными Garmin-клиентами:
  - [x] ключ `alice` → данные аккаунта Alice;
  - [x] ключ `bob` → данные аккаунта Bob;
  - [x] неверный ключ → `401`;
  - [x] разные ключи не смешивают клиентов.

### Проверка

- [x] Запустить `task test`.
- [x] Запустить `task typecheck`.

---

## Этап 7. Документация и деплой

- [x] Обновить `README.md`:
  - [x] раздел «Multi-user HTTP server» с командами:
    ```bash
    export GARMIN_MCP_DATA_DIR=~/.garmin-mcp
    garmin-mcp user add alice
    garmin-mcp auth alice
    GARMIN_MCP_TRANSPORT=streamable-http \
    GARMIN_MCP_HOST=0.0.0.0 \
    garmin-mcp
    ```
  - [x] настройка клиента: URL `https://host/mcp`, header `Authorization: Bearer <key>`;
  - [x] описать `GARMIN_MCP_DATA_DIR`;
  - [x] описать `user list/rotate-key/remove`;
  - [x] описать ротацию ключей;
  - [x] упомянуть срок жизни токенов ~6 месяцев;
  - [x] старый single-user режим оставить как legacy.
- [x] Обновить `AGENTS.md`:
  - [x] новые модули;
  - [x] команды;
  - [x] структура тестов.
- [x] Обновить `docker-compose.yml`:
  - [x] volume для `GARMIN_MCP_DATA_DIR` (например, `/root/.garmin-mcp`);
  - [x] пример multi-user запуска;
  - [x] старый volume токенов оставить для legacy.
- [x] Обновить `Dockerfile` при необходимости:
  - [x] комментарий о volume и порте;
  - [x] функциональных изменений сборки быть не должно.

---

## Этап 8. Безопасность и крайние случаи

- [x] Ключ передаётся только по HTTPS (TLS обеспечивает reverse proxy); в логах ключ не печатать.
- [x] В `users.json` только SHA-256 ключа; файл `0600`, каталог данных `0700`.
- [x] Ротация ключа сразу инвалидирует старый ключ; новые запросы с новым ключом продолжают работать (тот же `subject`, сессия не ломается).
- [x] Удаление пользователя инвалидирует ключ и убирает его токены.
- [x] `GARMIN_MCP_HOST=0.0.0.0` без пользователей/legacy-токена всё ещё даёт предупреждение.
- [x] Рекомендуемый режим для долгоживущего удалённого сервера — `GARMIN_MCP_STATELESS_HTTP=true`; stateful тоже работает, SDK привязывает сессию к владельцу ключа.
- [x] Garmin MFA остаётся интерактивным только на этапе `garmin-mcp auth <name>`; сервер пароль не хранит и не запрашивает.

---

## Порядок реализации

1. [ ] `users.py` + unit-тесты хранилища.
2. [ ] CLI `user ...` и `auth <name>` + тесты.
3. [ ] `GarminTokenVerifier`, `AuthSettings`, подключение SDK-авторизации, удаление кастомного gate + тесты.
4. [ ] `UserClientManager` и routing proxy, user-aware ошибки токенов + тесты.
5. [ ] Режимы старта/readyz, hot-reload, per-user FIT-конфиг + интеграционные тесты.
6. [ ] README, AGENTS.md, Docker, полный прогон `task test` и `task typecheck`.
