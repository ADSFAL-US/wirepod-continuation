# vectorpod-core

Ядро системы. Отвечает за обнаружение плагинов, их сборку и запуск в Docker, хранение настроек и проксирование REST-методов. Написано на Python + FastAPI.

## Компоненты

| Модуль | Назначение |
|--------|------------|
| `core/app/main.py` | FastAPI-приложение и REST API |
| `core/app/plugins.py` | `PluginManager`: обнаружение, зависимости, жизненный цикл |
| `core/app/manifests.py` | Pydantic-модели и загрузка манифестов плагина |
| `core/app/docker_engine.py` | `DockerEngine` — работа с Docker SDK (сеть, сборка, контейнеры) |
| `core/app/options.py` | `OptionsStore` — чтение/валидация/сохранение `options.json` |
| `core/app/proxy.py` | Вызов REST-методов плагина по внутренней docker-сети |
| `core/app/installer.py` | Установка плагина через `git clone` |

## Контракт плагина

Плагин — директория в `plugins/` с именем, совпадающим с именем docker-контейнера (regex `^[a-z0-9][a-z0-9_-]*$`).

| Файл | Обязателен | Формат |
|------|------------|--------|
| `Dockerfile` | да | Внутренний REST-порт контейнера `8000` (стандарт для всех плагинов, задаётся `WIREPOD_PLUGIN_PORT`) |
| `methods.json` | да | `{"methods": [{"id": "...", "http_method": "GET", "path": "/...", "description": "..."}], "ports": [{"container": 443, "host": 443}], "pinned": false}` |
| `options.json` | нет | `{"options": [{"key": "...", "label": "...", "type": "string\|number\|boolean\|select", "default": ..., "choices": [...], "secret": false, "description": "..."}]}`; для `select` доступны динамические источники и условия видимости (см. ниже) |
| `dependencies.json` | нет | JSON-массив имён обязательных плагинов |
| `recommends.json` | нет | JSON-массив имён рекомендованных плагинов |

`methods.json.ports` — проброс портов на хост (выполняет ядро при запуске контейнера). `methods.json.pinned: true` запрещает остановку плагина (пересборка/перезапуск разрешены) — используется для `wirepod-wui`, чтобы не потерять доступ к UI.

Плагины общаются с ядром и друг с другом по docker-сети `wirepod` по имени контейнера. В контейнер передаются переменные окружения:

- `WIREPOD_CORE_URL` — адрес ядра (по умолчанию `http://core:8000`);
- `WIREPOD_PLUGIN_NAME` — имя плагина;
- `WIREPOD_NETWORK` — имя docker-сети.

## Жизненный цикл

1. При старте ядро создаёт docker-сеть `wirepod` (если её нет) и сканирует `plugins/`.
2. Некорректный манифест не роняет ядро: плагин попадает в список со статусом `error` и текстом ошибки.
3. Плагины запускаются в топологическом порядке зависимостей. При отсутствии обязательного плагина или цикле зависимостей запуск блокируется.
4. Если контейнер плагина уже запущен, он не пересоздаётся; полная пересборка — через `restart`.
5. Ядро не останавливает плагины при своём завершении (у них `restart: unless-stopped`).

## Статусы плагина

`discovered` → `building` → `starting` → `running`; также `stopped` и `error`.

## REST API ядра

| Метод | Путь | Описание |
|-------|------|----------|
| `GET` | `/health` | Проверка живости ядра |
| `GET` | `/api/plugins` | Список плагинов: статус, методы, порты, зависимости, схема настроек |
| `GET` | `/api/plugins/{name}` | Информация о плагине |
| `POST` | `/api/plugins` | Установка плагина: `{"url": "https://.../plugin.git"}` |
| `POST` | `/api/plugins/{name}/start` | Запуск; тело опционально: `{"rebuild": true}` |
| `POST` | `/api/plugins/{name}/stop` | Остановка (для `pinned`-плагинов — `409`) |
| `POST` | `/api/plugins/{name}/restart` | Пересборка и перезапуск |
| `GET` | `/api/plugins/{name}/options` | `{"schema": [...], "values": {...}}` |
| `PUT` | `/api/plugins/{name}/options` | `{"values": {...}}` — валидация по схеме |
| `POST` | `/api/plugins/{name}/options/resolve` | `{"values": {...}}` — движок сам вызывает `choices_source`-методы плагина и возвращает `fields`: динамические `choices` (с `meta`), `visible`, `error` |
| `POST` | `/api/plugins/{name}/methods/{method_id}` | Вызов объявленного в `methods.json` метода плагина |

### Динамические опции

Опция `type: "select"` может не иметь статического `choices`, а брать их через объявленный в `methods.json` метод плагина:

```json
{
  "key": "model",
  "label": "Модель",
  "type": "select",
  "searchable": true,
  "choices_source": {"method": "option_models"},
  "visible_if": {"option": "provider", "meta": "requires_api_key", "equals": true}
}
```

- `choices_source.method` — id метода из `methods.json` этого же плагина. Ядро вызывает его через proxy, передавая текущие значения формы как payload. Ответ: `{"options": [{"value": "...", "label": "...", "meta": {...}}]}`.
- `searchable: true` — WUI рисует dropdown с поиском.
- `visible_if` — показывать опцию, только если у выбранного значения опции `option` в `meta` поле `meta` равно `equals` (без `meta` сравнивается само значение).
- `choices` и `choices_source` взаимоисключающие; у `select` должно быть одно из них.

Ядро само наружу порты не публикует: API доступно через nginx плагина `wirepod-wui` (проксирует `/api/` по внутренней сети).

## Развёртывание

`docker-compose.yml` поднимает два сервиса:

- `vectorpod-core` — ядро; монтирует `docker.sock`, `./plugins` и `./data`, публикует API на `127.0.0.1:8000`, подключён к сети `wirepod` с алиасом `core`;
- `chipper` — built-in транспортный компонент протокола робота (TLS + cmux на `:8084`, control/BLE API на `127.0.0.1:8080`, plain check на `127.0.0.1:8085`); работает в `network_mode: host`, с доступом к `/run/dbus` (BlueZ) и состоянием в `./data/chipper`.

Первый запуск:

```bash
./deploy.sh
```

или стандартный one-liner:

```bash
curl -fsSL https://raw.githubusercontent.com/ADSFAL-US/wirepod-continuation/main/deploy.sh | bash
```

Скрипт проверяет зависимости, клонирует репозиторий (либо использует локальную копию), предлагает выбрать встроенные плагины и запускает `docker compose up -d --build` (собираются и ядро, и chipper).

## Плагин wirepod-wui

- Фронтенд: Svelte 5 + Vite + TypeScript (лёгкая сборка, без тяжёлых UI-фреймворков).
- Сервер: `nginx:1.27-alpine`, статика + reverse proxy `/api/` → `core:8000`; слушает внутренний `8000` (HTTP).
- Публикация на хост: `18080` (объявлен в `methods.json.ports`). Внешний HTTPS-доступ — через плагин `wirepod-mdns` (nginx stream по SNI на `443` + самоподписанный сертификат на домен панели).
- Настройки (`options.json`): тема интерфейса и интервал обновления статусов.
- Разделы WUI (левая навигация): «Обзор» — сводка статусов; «Плагины» — весь блок управления плагинами (список, статусы, запуск/остановка/пересборка, установка по URL, автогенерация формы настроек из `options.json`, вызов REST-методов); «Роботы» — активные роботы и мастер подключения нового.

## Локальная разработка

```bash
# тесты ядра
cd core
pip install -r requirements-dev.txt
pytest
ruff check .

# фронтенд WUI
cd plugins/wirepod-wui
npm install
npm run dev   # проксирует /api на localhost:8000
```
