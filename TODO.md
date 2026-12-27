# TODO: многопользовательский HTTP MCP с API-ключами

Цель: переделать HTTP-сервер `garmin-mcp` в многопользовательский:

- у каждого пользователя свой Garmin-аккаунт и свой набор OAuth-токенов;
- доступ к MCP — по персональному API-ключу в `Authorization: Bearer <key>`;
- логин Garmin выполняется через CLI на сервере: `garmin-mcp user add <name>` + `garmin-mcp auth <name>`;
- HTTP-авторизация — через встроенный механизм MCP SDK v2: `TokenVerifier` + `AuthSettings`;
- старый однопользовательский режим (`stdio`, `GARMIN_MCP_HTTP_TOKEN`) сохраняется.

`mcp` уже на последней версии `2.4.1` (`mcp>=2.4.1,<3`), обновление зависимостей и новые зависимости не требуются.

---

## Этап 1. Хранилище пользователей и ключей

- [ ] Создать модуль `src/garmin_mcp/users.py`.
- [ ] Реализовать `get_data_dir()`: `GARMIN_MCP_DATA_DIR`, по умолчанию `~/.garmin-mcp`.
- [ ] Реализовать `get_users_file()`: `<data-dir>/users.json`.
- [ ] Определить структуру хранения:
  - [ ] `<data-dir>/users.json` с правами `0600`;
  - [ ] `<data-dir>/users/<name>/garmin_tokens.json` с правами `0600`, папка `0700`.
- [ ] Реализовать формат `users.json`:
  ```json
  {
    "version": 1,
    "users": {
      "alice": {
        "key_sha256": "...",
        "is_cn": false,
        "created_at": "2026-..."
      }
    }
  }
  ```
- [ ] В `users.json` хранить только SHA-256 ключа, сам ключ показывать один раз при создании.
- [ ] Реализовать `load_users()` / `save_users()`:
  - [ ] атомарная запись;
  - [ ] права `0600`;
  - [ ] валидация схемы.
- [ ] Реализовать `validate_username(name)`:
  - [ ] только `[a-z0-9][a-z0-9_-]{0,63}`;
  - [ ] защита от выхода за пределы каталога.
- [ ] Реализовать `hash_key(key)`.
- [ ] Реализовать `add_user(name, is_cn=False) -> key`:
  - [ ] генерация ключа через `secrets.token_urlsafe(32)`.
- [ ] Реализовать `list_users()`.
- [ ] Реализовать `rotate_key(name) -> new_key`.
- [ ] Реализовать `remove_user(name)`:
  - [ ] удаление записи;
  - [ ] удаление папки токенов пользователя.
- [ ] Реализовать `find_user_by_key(key) -> username | None`.
- [ ] Реализовать `user_token_path(name)`.
- [ ] Реализовать `user_is_cn(name)`.
- [ ] Реализовать горячую перезагрузку `users.json` по изменению `mtime`:
  - [ ] изменения через `docker exec` применяются без перезапуска сервера;
  - [ ] при изменении файла сбрасывать кэш клиентов для удалённых/изменённых пользователей.

---

## Этап 2. CLI

### `garmin-mcp user ...`

- [ ] Добавить подкоманды `user` в `src/garmin_mcp/cli.py`.
- [ ] Создать модуль `src/garmin_mcp/user_cli.py` (или аналогичный).
- [ ] Реализовать `garmin-mcp user add <name> [--is-cn]`:
  - [ ] создаёт пользователя;
  - [ ] генерирует ключ;
  - [ ] печатает ключ один раз с предупреждением сохранить его.
- [ ] Реализовать `garmin-mcp user list`:
  - [ ] имя;
  - [ ] регион;
  - [ ] наличие токенов;
  - [ ] префикс хеша ключа (не сам ключ).
- [ ] Реализовать `garmin-mcp user rotate-key <name>`:
  - [ ] заменяет ключ;
  - [ ] старый ключ сразу перестаёт работать.
- [ ] Реализовать `garmin-mcp user remove <name>`:
  - [ ] удаляет пользователя и токены.

### `garmin-mcp auth <name>`

- [ ] Расширить `src/garmin_mcp/auth_cli.py`.
- [ ] `garmin-mcp auth alice`:
  - [ ] находит пользователя в `users.json`;
  - [ ] берёт его `is_cn`;
  - [ ] берёт его каталог токенов `<data>/users/alice`;
  - [ ] запускает существующий интерактивный логин (email, пароль, MFA);
  - [ ] сохраняет токены в `<data>/users/alice/garmin_tokens.json`.
- [ ] Поддержать для пользователя:
  - [ ] `--force-reauth`;
  - [ ] `--verify`;
  - [ ] `--diagnose`.
- [ ] При неизвестном пользователе выводить понятную ошибку и подсказку `garmin-mcp user add alice`.
- [ ] `garmin-mcp auth` без имени сохраняет текущее поведение для однопользовательского режима.
- [ ] `garmin-mcp-auth` остаётся legacy-точкой входа.

---

## Этап 3. HTTP-авторизация через MCP SDK

- [ ] Переделать `src/garmin_mcp/http_auth.py`.
- [ ] Убрать кастомный `BearerTokenGate` и `install_http_bearer_auth`.
- [ ] Реализовать `GarminTokenVerifier` по протоколу `mcp.server.auth.provider.TokenVerifier`:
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
- [ ] Поддержать legacy-режим:
  - [ ] если пользователей нет, но задан `GARMIN_MCP_HTTP_TOKEN`, verifier принимает этот токен;
  - [ ] возвращает `subject="default"` (аккаунт из env);
  - [ ] если `users.json` содержит пользователей, используются только пользовательские ключи.
- [ ] Подключить SDK-авторизацию в `src/garmin_mcp/__init__.py`:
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
- [ ] `resource_server_url=None`, чтобы SDK не публиковал OAuth protected-resource metadata и клиенты не уходили в OAuth-дискавери.
- [ ] `issuer_url` обязателен для модели, при `resource_server_url=None` фактически не используется.
- [ ] `auth`/`token_verifier` передавать только для HTTP-транспортов.
- [ ] Оставить `/healthz` и `/readyz` открытыми кастомными маршрутами.
- [ ] Сохранить предупреждение при `GARMIN_MCP_HOST=0.0.0.0` без пользователей и без legacy-токена.
- [ ] Использовать бонусы SDK:
  - [ ] разбор `Authorization: Bearer`;
  - [ ] `401` и `WWW-Authenticate`;
  - [ ] contextvar с проверенным токеном;
  - [ ] привязка stateful MCP-сессии к владельцу ключа.

---

## Этап 4. Per-user Garmin-клиенты

- [ ] Создать модуль `src/garmin_mcp/user_clients.py` (или аналогичный).
- [ ] Реализовать `RoutingGarminProxy`:
  - [ ] при обращении к методу смотрит `mcp.server.auth.middleware.auth_context.get_access_token()`;
  - [ ] если `AccessToken` есть — берёт `access_token.subject` (имя пользователя);
  - [ ] если `None` — использует legacy/default клиент (stdio и однопользовательский режим);
  - [ ] возвращает метод `_GarminProxy` для нужного пользователя.
- [ ] Реализовать `UserClientManager`:
  - [ ] `get_client(username)`;
  - [ ] находит пользователя в store с учётом hot-reload;
  - [ ] проверяет кэш;
  - [ ] при отсутствии клиента создаёт `Garmin(is_cn=...)`;
  - [ ] вызывает `login(tokenstore=<user_token_path>)` без пароля;
  - [ ] оборачивает в `_GarminProxy` с таймаутом и трансляцией ошибок;
  - [ ] кэширует успешный клиент;
  - [ ] ошибку логина не кэширует, чтобы следующий запрос мог повторить попытку.
- [ ] Добавить per-user `threading.Lock`:
  - [ ] синхронный Garmin-клиент не гарантирует потокобезопасность;
  - [ ] вызовы уже выполняются в worker-потоках через `_off_event_loop`.
- [ ] Обеспечить сохранение обновлённых токенов в папку конкретного пользователя.
- [ ] Сделать ошибки токенов user-aware:
  - [ ] подсказка `Run 'garmin-mcp auth alice' to refresh tokens...`;
  - [ ] вместо общего `garmin-mcp-auth`.
- [ ] Реализовать режимы работы сервера:
  - [ ] **Multi-user HTTP** — `users.json` содержит пользователей:
    - [ ] на старте не логинимся под env-аккаунтом;
    - [ ] каждый MCP-запрос получает пользователя из Bearer-ключа;
    - [ ] клиент создаётся лениво при первом обращении.
  - [ ] **Legacy single-user HTTP / stdio** — как сейчас:
    - [ ] env `GARMIN_EMAIL` / `GARMIN_PASSWORD` / `GARMINTOKENS`;
    - [ ] фоновый `_PendingGarminClient` и текущий `/readyz`.
- [ ] Обновить `/readyz` в multi-user режиме:
  ```json
  {"status": "ready", "mode": "multi-user", "users": 2}
  ```
  - [ ] ready, если конфиг пользователей успешно прочитан;
  - [ ] ошибки авторизации конкретного пользователя показываются при его tool-вызове, а не ломают readiness всего сервера.

---

## Этап 5. Изоляция локальных настроек

- [ ] Сделать конфиг `set_fit_download_dir` per-user:
  - [ ] для пользователя `alice` — `<data>/users/alice/fit_config.json`;
  - [ ] для legacy-режима — прежний путь / `GARMIN_FIT_CONFIG`.
- [ ] Изменения в `src/garmin_mcp/activity_analysis.py`.

---

## Этап 6. Тесты

### Unit

- [ ] `tests/unit/test_users.py`:
  - [ ] add/list/rotate/remove;
  - [ ] ключ не хранится в открытом виде;
  - [ ] права файлов;
  - [ ] валидация имён;
  - [ ] битый/отсутствующий `users.json`;
  - [ ] hot-reload по `mtime`.
- [ ] `tests/unit/test_user_cli.py` / расширение `test_cli.py`:
  - [ ] диспетчеризация `garmin-mcp user add/list/rotate-key/remove`;
  - [ ] `garmin-mcp auth alice` выбирает правильный token path и `is_cn`;
  - [ ] неизвестный пользователь;
  - [ ] legacy `garmin-mcp auth` без имени.
- [ ] Обновить `tests/unit/test_http_bearer_token.py`:
  - [ ] SDK-шный `401`, `WWW-Authenticate`;
  - [ ] валидный ключ пользователя;
  - [ ] неизвестный ключ;
  - [ ] legacy `GARMIN_MCP_HTTP_TOKEN`;
  - [ ] `/healthz` и `/readyz` без авторизации;
  - [ ] отсутствие warning при наличии пользователей.
- [ ] `tests/unit/test_user_clients.py`:
  - [ ] разные `AccessToken.subject` возвращают разных Garmin-клиентов;
  - [ ] отсутствие токена → default-клиент;
  - [ ] кэширование клиента;
  - [ ] ошибка логина не кэшируется;
  - [ ] обращение к `.client`;
  - [ ] per-user lock.
- [ ] Обновить `tests/unit/test_server_startup.py` и `test_config_loading.py`:
  - [ ] наличие/отсутствие `users.json` корректно выбирает режим;
  - [ ] изолировать `GARMIN_MCP_DATA_DIR` в тестах через фикстуру/`tmp_path`.

### Integration

- [ ] Поднять HTTP app с двумя пользователями и подменёнными Garmin-клиентами:
  - [ ] ключ `alice` → данные аккаунта Alice;
  - [ ] ключ `bob` → данные аккаунта Bob;
  - [ ] неверный ключ → `401`;
  - [ ] разные ключи не смешивают клиентов.

### Проверка

- [ ] Запустить `task test`.
- [ ] Запустить `task typecheck`.

---

## Этап 7. Документация и деплой

- [ ] Обновить `README.md`:
  - [ ] раздел «Multi-user HTTP server» с командами:
    ```bash
    export GARMIN_MCP_DATA_DIR=~/.garmin-mcp
    garmin-mcp user add alice
    garmin-mcp auth alice
    GARMIN_MCP_TRANSPORT=streamable-http \
    GARMIN_MCP_HOST=0.0.0.0 \
    garmin-mcp
    ```
  - [ ] настройка клиента: URL `https://host/mcp`, header `Authorization: Bearer <key>`;
  - [ ] описать `GARMIN_MCP_DATA_DIR`;
  - [ ] описать `user list/rotate-key/remove`;
  - [ ] описать ротацию ключей;
  - [ ] упомянуть срок жизни токенов ~6 месяцев;
  - [ ] старый single-user режим оставить как legacy.
- [ ] Обновить `AGENTS.md`:
  - [ ] новые модули;
  - [ ] команды;
  - [ ] структура тестов.
- [ ] Обновить `docker-compose.yml`:
  - [ ] volume для `GARMIN_MCP_DATA_DIR` (например, `/root/.garmin-mcp`);
  - [ ] пример multi-user запуска;
  - [ ] старый volume токенов оставить для legacy.
- [ ] Обновить `Dockerfile` при необходимости:
  - [ ] комментарий о volume и порте;
  - [ ] функциональных изменений сборки быть не должно.

---

## Этап 8. Безопасность и крайние случаи

- [ ] Ключ передаётся только по HTTPS (TLS обеспечивает reverse proxy); в логах ключ не печатать.
- [ ] В `users.json` только SHA-256 ключа; файл `0600`, каталог данных `0700`.
- [ ] Ротация ключа сразу инвалидирует старый ключ; новые запросы с новым ключом продолжают работать (тот же `subject`, сессия не ломается).
- [ ] Удаление пользователя инвалидирует ключ и убирает его токены.
- [ ] `GARMIN_MCP_HOST=0.0.0.0` без пользователей/legacy-токена всё ещё даёт предупреждение.
- [ ] Рекомендуемый режим для долгоживущего удалённого сервера — `GARMIN_MCP_STATELESS_HTTP=true`; stateful тоже работает, SDK привязывает сессию к владельцу ключа.
- [ ] Garmin MFA остаётся интерактивным только на этапе `garmin-mcp auth <name>`; сервер пароль не хранит и не запрашивает.

---

## Порядок реализации

1. [ ] `users.py` + unit-тесты хранилища.
2. [ ] CLI `user ...` и `auth <name>` + тесты.
3. [ ] `GarminTokenVerifier`, `AuthSettings`, подключение SDK-авторизации, удаление кастомного gate + тесты.
4. [ ] `UserClientManager` и routing proxy, user-aware ошибки токенов + тесты.
5. [ ] Режимы старта/readyz, hot-reload, per-user FIT-конфиг + интеграционные тесты.
6. [ ] README, AGENTS.md, Docker, полный прогон `task test` и `task typecheck`.
