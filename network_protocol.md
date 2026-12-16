# Контракт сетевого взаимодействия

Базовый префикс: `/api/v1/network`. Все ответы успешных API обёрнуты в
`{"success": true, "data": ...}`. Peer-запросы отправляют `X-API-Key`.

Консенсус (фиксированный лидер, proposal/vote/commit, кворум) описан
отдельно: [consensus_protocol.md](consensus_protocol.md), API —
под префиксом `/api/v1/network/consensus`.

## Состояние и диапазоны блоков

### Сведения об узле

`GET /info` (алиас `GET /chain/info`)

Ответ содержит `node_id`, `network_id`, `genesis_hash`, `block_count`, `height`,
`head_hash` и `valid`. Доступ требует API-ключ.

### Вершина цепочки

`GET /chain/head`

Возвращает последний блок цепочки в сериализованном виде (`404`, если цепочка
пустая).

### Блоки по индексам или хэшу

`GET /blocks?from_index=I&to_index=J`

Возвращает `{"blocks": [...]}` — срез цепочки по индексам включительно.
Дополнительные параметры: `from_hash=<hash>` (начать с блока по хэшу) и
`count=N` (ограничить длину, максимум 500).

`GET /blocks/{hash}`

Возвращает один сериализованный блок. Неизвестный хэш — `404 block_not_found`.

### Передать блок

`POST /blocks`

Тело:

```json
{
  "block": {
    "index": 1,
    "timestamp": 1727184600.0,
    "previous_hash": "<64 lowercase hex characters>",
    "hash": "<64 lowercase hex characters>",
    "transactions": [
      {
        "deal_id": "network-demo-123",
        "status": 4,
        "timestamp": 1727184600.0,
        "file_path": null,
        "file_hash": null,
        "content_hash": "<64 lowercase hex characters>"
      }
    ]
  }
}
```

Успешный ответ (`200`) содержит `accepted`, `node_id`, `index`, `hash`,
`block_count`, `head_hash` и `validation`. Блок появляется в локальной цепочке
получателя только после успешной проверки и сохранения.

## Автоматическая синхронизация

### Уведомление о новом блоке (push)

`POST /notify`

Тело:

```json
{
  "node_id": "node-a",
  "network_id": "carleon-demo-v1",
  "genesis_hash": "<64 hex>",
  "height": 5,
  "block_count": 6,
  "head_hash": "<64 hex>"
}
```

Отправляется всеми известными узлами после добавления нового блока.
Ответ `200`: `{"accepted": true, "sync_scheduled": bool}` — при расхождении
вершин приёмник запускает `sync_peer()` в фоне. Отправители с чужим
`network_id`/`genesis_hash` помечаются `incompatible`.

### Операции с peers и синхронизация

- `GET /peers` — опрашивает каждого известного пира и возвращает состояние:
  `reachable`, `compatible`, `node` (info), `sync_state`
  (`in_sync`/`behind`/`ahead`/`diverged`/`unreachable`/`incompatible`),
  `first_missing_index`, `last_sync_at`, `last_error`.
- `POST /peers` — добавить пира в persistent-хранилище (`{"peer_id", "url"}`),
  без правки `PEERS_JSON`.
- `POST /peers/{peer_id}/sync` — принудительная синхронизация с одним пиром.
  Ответ — отчёт `SyncReport`: `state`, `local_height`, `remote_height`,
  `common_ancestor_index`, `first_missing_index`, `blocks_received`,
  `blocks_sent`, `duplicates_skipped`, `errors`.
- `POST /sync` — синхронизация со всеми известными пирами (список отчётов).
- `GET /peers/{peer_id}/info` — запрашивает информацию заданного известного узла.
- `GET /peers/{peer_id}/blocks?from_index=I&to_index=J` — запрашивает у пира
  диапазон блоков (максимум 500 за запрос).
- `GET /peers/{peer_id}/blocks/{hash}` — запрашивает и возвращает блок с другого узла.
- `POST /peers/{peer_id}/blocks/{hash}/send` — берёт блок из локальной цепочки,
  проверяет сеть/genesis получателя и отправляет его.
- `POST /peers/{peer_id}/invalid-block-demo` — только в `APP_ENV=dev` или `demo`;
  отправляет заведомо некорректный блок и возвращает фактическое доказательство отказа.
- `POST /peers/{peer_id}/blocks/raw` — только в `APP_ENV=dev` или `demo`;
  пробрасывает произвольный JSON-блок на приём peer-узлу (тело как у `POST /blocks`).
  Нужен учебной лаборатории `/network` для ручных негативных сценариев.

### Модель догоняющей синхронизации

При `sync_peer()` нода находит общий предок бинарным поиском по индексам
(проверяя `hash` блока на середине диапазона), затем:

- peer впереди и общий предок — локальная вершина → pull диапазона
  `from_index=local_height+1..remote_height`, блоки применяются по порядку;
- локальная цепочка длиннее и её вершина совпадает с блоком peer на
  `remote_height` → push недостающих блоков;
- общий предок раньше обеих вершин → `diverged`, слияния нет.

Дубликаты (`block_already_present`) пропускаются; невалидный блок останавливает
приём с ошибкой, уже принятый префикс остаётся валидным.

## Ошибки

Ошибки FastAPI используют стандартный `detail`; для сетевых ошибок он содержит
`code`, `message` и, при необходимости, `details` или `errors`.

- `401` — отсутствующий или неверный `X-API-Key`.
- `404 unknown_peer` — peer не настроен и не известен ноде.
- `404 block_not_found` — хэш не найден на запрошенном узле.
- `409 incompatible_peer` — удалённый `node_id`, `network_id` или genesis-хэш
  не совпадает с ожидаемым.
- `409 empty_chain` — у отправителя нет блоков для подготовки демо-пробы.
- `422 invalid_block` — некорректная структура, индекс, ссылка на предыдущий блок,
  хэш блока или хэш записи. Массив `errors` содержит тип, сообщение, индекс и
  ожидаемое/фактическое значение.
- `422 invalid_block_format` — блок не удалось десериализовать во внутреннюю
  модель (защита на уровне сервиса; через API отсекается схемой раньше).
- `422 block_already_present` — повторная передача уже сохранённого блока.
- `422` валидации запроса — некорректная структура JSON-блока или поля вне ограничений схемы.
- `502 invalid_peer_response` — peer вернул ответ вне контракта.
- `502 peer_rejected_request` — peer отклонил запрос кодом, который не распознан
  как сетевой (пробрасывается с его HTTP-статусом).
- `502 invalid_block_was_accepted` — демо-проба: peer принял заведомо
  некорректный блок (это сбой принимающей стороны).
- `422 range_too_large` — запрошенный диапазон блоков больше 500.
- `503 peer_unreachable` / `504 peer_timeout` — удалённый узел недоступен или не ответил.

Автоматическая синхронизация (push `POST /notify` + pull-опрос `GET /info`)
работает поверх этого контракта. Получатель не принимает блок, если он не
является следующим блоком его локальной истории; при догоне блоки применяются
строго по порядку, каждый проверяется отдельно.
