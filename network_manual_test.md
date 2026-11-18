# Ручное тестирование сети нод

Этот документ описывает, как вручную проверить сетевое взаимодействие двух
нод CarLeon и что показывать на демо. Автоматический прогон тех же сценариев:
`scripts/network_manual_test.py`.

## Подготовка

```bash
docker compose up -d --build
docker compose ps        # node-a, node-b, frontend, postgres — healthy/running
```

- Node A (отправитель): `http://localhost:8000`
- Node B (получатель): `http://localhost:8001`
- UI: `http://localhost:3001/network` (API-ключ: `change-me`)

Все запросы к `/api/v1/network/*` и на запись требуют заголовок `X-API-Key: change-me`.

## Автоматический прогон

```bash
python scripts/network_manual_test.py
```

Скрипт последовательно выполняет:

0. Проверка доступности нод, совместимости `network_id`/`genesis_hash`, валидности цепей.
1. Создание записи статуса на Node A → новый блок → передача на Node B →
   обратный запрос блока → сверка хэшей и вершины Node B.
2. Негативные сценарии (см. таблицу ниже).
3. Остановка `carleon-node-b` через `docker stop` → проверка `peer_unreachable`
   → автоматический запуск обратно. Отключается флагом `--skip-docker`.

В конце печатается сводка `PASS`/`FAIL` по каждому сценарию.

## Ручные сценарии (curl)

### Позитивный: обмен блоком

```bash
# 1. Создать запись статуса на Node A (появится новый блок)
curl -X POST http://localhost:8000/api/v1/blockchain/status \
  -H "X-API-Key: change-me" -H "Content-Type: application/json" \
  -d '{"deal_id": "demo-1", "status": 4}'
# -> {"success": true, "data": {"tx_hash": "<hash блока>", "block_index": N}}

# 2. Состояние нод до обмена
curl -H "X-API-Key: change-me" http://localhost:8000/api/v1/network/info
curl -H "X-API-Key: change-me" http://localhost:8001/api/v1/network/info

# 3. Node A отправляет блок Node B
curl -X POST "http://localhost:8000/api/v1/network/peers/node-b/blocks/<hash>/send" \
  -H "X-API-Key: change-me"
# -> accepted: true, index, hash, validation.valid: true

# 4. Node A запрашивает блок обратно у Node B
curl -H "X-API-Key: change-me" \
  "http://localhost:8000/api/v1/network/peers/node-b/blocks/<hash>"
# -> data.hash совпадает с отправленным

# 5. Вершина Node B
curl -H "X-API-Key: change-me" http://localhost:8001/api/v1/network/info
```

### Негативные: подделка блока

Скопируйте JSON блока из `GET http://localhost:8000/api/v1/blockchain`
(`data.chain[i]`), измените и отправьте напрямую на Node B:

```bash
curl -X POST http://localhost:8001/api/v1/network/blocks \
  -H "X-API-Key: change-me" -H "Content-Type: application/json" \
  -d '{"block": { ...изменённый блок... }}'
```

| Подделка | Ожидаемый ответ |
|---|---|
| `status` записи изменён, хэши старые | `422 invalid_block`, в `errors` — `record_hash_mismatch` (+ `block_hash_mismatch`) |
| `previous_hash` заменён | `422 invalid_block`, `previous_hash_mismatch` |
| `index` изменён | `422 invalid_block`, `index_mismatch` |
| `hash` блока изменён | `422 invalid_block`, `block_hash_mismatch` |
| Тот же блок повторно | `422 block_already_present` |
| Без заголовка `X-API-Key` | `401` |
| `peer_id` не из `PEERS_JSON` | `404 unknown_peer` |

После каждого отказа проверьте `GET /api/v1/network/info` на Node B:
`block_count` и `head_hash` не должны измениться — блок отклонён **до** записи.

### Peer недоступен

```bash
docker stop carleon-node-b
curl -H "X-API-Key: change-me" http://localhost:8000/api/v1/network/peers
# -> peer node-b: reachable=false, error.code=peer_unreachable
docker start carleon-node-b
```

### Несовместимая сеть

В `docker-compose.yml` измените `NETWORK_ID` у `node-b` (например,
`carleon-demo-v2`), затем `docker compose up -d node-b`. Node A пометит peer
как `compatible: false`, а отправка блока вернёт `409 incompatible_peer`.
Верните значение обратно после проверки.

### Порча цепочки через UI (`/blockchain`)

Страница «Блокчейн» содержит панель «Учебная порча данных» (доступна при
`APP_ENV=dev/demo`). Порча применяется только в памяти сервера — JSON-файл
не меняется, после перезапуска ноды цепочка снова целая.

1. Выберите блок и тип изменения: статус записи, ID сделки, хэш записи,
   хэш блока, `previous_hash` или `index`.
2. Нажмите «Повредить» — страница сразу показывает подробный отчёт
   `validate()`: тип ошибки, блок/запись, ожидаемое и фактическое значение.
3. Нажмите «Проверить целостность» — тот же отчёт по кнопке.
4. Нажмите «Восстановить» — цепочка возвращается в валидное состояние.

Те же операции через API:

```bash
# повредить блок (мутации: tx_status, tx_deal_id, tx_content_hash,
#                    block_hash, previous_hash, index)
curl -X POST http://localhost:8000/api/v1/blockchain/demo/tamper \
  -H "X-API-Key: change-me" -H "Content-Type: application/json" \
  -d '{"block_index": 3, "mutation": "previous_hash"}'
# -> data.report.errors[]: тип, сообщение, block_index, expected, actual

curl -X POST http://localhost:8000/api/v1/blockchain/demo/restore \
  -H "X-API-Key: change-me"
```

Проброс произвольного блока через Node A на Node B (dev/demo, для UI-лаборатории):

```bash
curl -X POST "http://localhost:8000/api/v1/network/peers/node-b/blocks/raw" \
  -H "X-API-Key: change-me" -H "Content-Type: application/json" \
  -d '{"block": { ...любой блок... }}'
# валидный -> 200 accepted; поддельный -> 422 invalid_block с errors[]
```

### Повреждение файла цепочки

```bash
docker cp carleon-node-b:/app/data/blockchain.json ./chain_b.json
# отредактируйте chain_b.json (например, поменяйте "status" в транзакции)
docker cp ./chain_b.json carleon-node-b:/app/data/blockchain.json
docker restart carleon-node-b
docker logs carleon-node-b
# -> ChainLoadError: цепочка повреждена, первая проблема: ...
```

Восстановление: `docker compose down -v && docker compose up -d --build`
(удалит тома и создаст чистые цепочки) или верните исходный файл.

## Что показывать на демо (сценарий на 5–7 минут)

1. `network_architecture.md` — схема, идентичность узлов, ограничения.
2. `network_protocol.md` — контракт: запросы, ответы, таблица ошибок.
3. `network_test_scenarios.md` — позитивные и негативные сценарии.
4. `docker compose up -d --build` → `http://localhost:3001/network` →
   ввести `change-me`. Страница — лаборатория с журналом действий:
   - «Обновить состояние нод» — опрос `/info` обеих нод и загрузка цепочки;
   - «Создать блок на Node A» — новая запись статуса → блок;
   - выбор блока в выпадающем списке → «Отправить Node B»,
     «Запросить у Node B», «Отправить повторно (дубликат)»;
   - «Поломки»: выбор типа подделки (`tx_status`, `block_hash`,
     `previous_hash`, `index`…) → «Отправить поддельный блок на Node B»
     (идёт через `POST /network/peers/node-b/blocks/raw`, dev/demo);
   - «Тот же блок без API-ключа» → 401; «Запросить несуществующий блок» → 404;
   - «Авто-демо отказа на подделку» — встроенный негативный сценарий.
   Каждое действие пишет строку в журнал: время, запрос, HTTP-код,
   `code` ошибки и типы `errors` от peer.
5. `http://localhost:3001/blockchain` → панель «Учебная порча данных»:
   выбрать блок и тип подмены → «Повредить» → подробный список ошибок
   целостности → «Восстановить».
6. `python scripts/network_manual_test.py` — живой прогон всех сценариев
   с итоговой сводкой PASS/FAIL.
6. По желанию: `docker exec`/`docker volume` — показать, что
   `blockchain.json` у нод лежит в разных томах.
