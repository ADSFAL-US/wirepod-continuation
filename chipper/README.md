# chipper (transport-only fork)

Минимальный built-in компонент wirepod continuation, отвечающий только за транспорт/протокол связи с роботом Vector: TLS + cmux (HTTP/2 gRPC + HTTP/1), gRPC-сервисы `ChipperGrpc`, `Jdocs`, `Token`, и BLE API.

Основано на [kercre123/wire-pod](https://github.com/kercre123/wire-pod) (`chipper`, MIT, © Digital Dream Labs) — см. [LICENSE](LICENSE) и [LICENSE-CHIPPER](LICENSE-CHIPPER). Вся бизнес-логика (STT/TTS, интенты, погода, knowledge graph, Lua/OpenAI, встроенный WUI, mDNS) удалена; она реализуется в Python-ядре и плагинах.

## Переменные окружения

| Переменная | По умолчанию | Назначение |
|------------|--------------|------------|
| `CHIPPER_PORT` | `8084` | Внутренний TLS-порт (gRPC + HTTP/1) для raw passthrough от `wirepod-mdns` |
| `CHIPPER_CONTROL_ADDR` | `127.0.0.1:8080` | HTTP control API (BLE `/api-ble/...`, `/health`) |
| `CHIPPER_EPOD_DIR` | `./epod` | Директория с `ep.crt`/`ep.key` для TLS-соединения с роботом |

## Сборка

```bash
docker build -t wirepod/chipper:local .
```
