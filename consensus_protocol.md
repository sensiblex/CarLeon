# Протокол консенсуса

Базовый префикс: `/api/v1/network/consensus`. Лидер фиксированный
(`LEADER_NODE_ID`), автоперевыборов нет. Кворум для сети из 3 нод — 2 голоса
(`CONSENSUS_QUORUM`, не больше числа известных нод).

## Диаграмма состояний proposal

```
            create_proposal (только лидер)
   [pending records] ──────────────► PROPOSED ──► голосование
                                          │
        ┌─────────────────────────────────┼──────────────────────────┐
        ▼                                 ▼                          ▼
   votes >= quorum                  любой reject              timeout /
        │                                 │                quorum не набран
        ▼                                 ▼                          ▼
   COMMITTED                        REJECTED                    EXPIRED
   (блок в цепочке)              (записи остаются pending)   (записи остаются pending)
        ▲
        │ abort_proposal (только лидер, до финализации)
   ABORTED
```

`COMMITTED`, `REJECTED`, `EXPIRED`, `ABORTED` — финальные состояния.
Повторный commit того же блока идемпотентен. Для одного `index` существует
не более одного активного proposal (`position_conflict`).

## Сообщения

Все peer-запросы идут с `X-API-Key` и возвращают
`{"success": true, "data": ...}`.

### Запись от пользователя

`POST /consensus/records`

```json
{"deal_id": "deal-1", "status": 4, "file_path": null}
```

Любая нода принимает запись, но в цепочку не добавляет. Лидер складывает её
в pending и сразу формирует proposal. Follower пересылает запись лидеру
(`POST /consensus/records` с `{"record": {...}}`) и возвращает
`forwarded: true`. До commit запись не подтверждена.

Ответ: `accepted`, `record_id`, `node_id`, `forwarded`, `proposal`
(результат голосования на лидере).

### Proposal

`POST /consensus/proposals` — только лидер, `403 not_leader` иначе.
Блок считается из всех pending-записей: `index = height + 1`,
`previous_hash = head`, `hash` и `content_hash` пересчитываются.
Proposal хранится в pending-хранилище (`consensus_pending.json`),
в `blockchain.json` не попадает до commit.

Структура proposal:

```json
{
  "proposal_id": "prop-...",
  "leader_id": "node-a",
  "index": 3,
  "block": { "...": "сериализованный Block" },
  "status": "proposed",
  "created_at": 0.0,
  "expires_at": 0.0,
  "quorum": 2,
  "record_ids": ["rec-00001"],
  "votes": { "node-a": {"decision": "accept", ...} }
}
```

### Голосование

`POST /consensus/proposals/receive` — вызывается лидером на каждом peer.
Участник проверяет: структуру блока, `index`, `previous_hash`, `hash`,
`content_hash` записей, отсутствие конфликта по позиции и соответствие
текущему состоянию цепочки (`chain.validate_next_block`). Ответ — голос:

```json
{"node_id": "node-b", "proposal_id": "prop-...",
 "decision": "accept|reject", "reason": "...", "errors": [...]}
```

Лидер учитывает свой голос автоматически. Сбой сети/таймаут peer
фиксируется в `vote_errors` и считается отсутствием голоса.

`GET /consensus/proposals`, `GET /consensus/proposals/{id}` — список и
детали (голоса, ошибки, commit). `POST /consensus/proposals/{id}/abort` —
отмена лидером до финализации.

### Commit

После кворума лидер добавляет блок в свою цепочку
(`accept_peer_block` — полная проверка) и рассылает:

`POST /consensus/commits/receive`

```json
{"proposal_id": "prop-...", "leader_id": "node-a", "block": {...}}
```

Участник сверяет `proposal_id`/`hash` с известным proposal (если его нет —
catch-up: блок проверяется как следующий и фиксируется как committed),
добавляет блок в цепочку и помечает proposal `committed`. Повторный commit
того же блока возвращает `already_committed` без дубликата.

## Таймауты и сбои

- `expires_at` proposal = `created_at + 2 * CONSENSUS_VOTE_TIMEOUT_SECONDS`.
- `check_timeouts()` помечает просроченные proposal как `expired` при
  любом обращении к API; записи возвращаются в пул для следующего proposal.
- Follower недоступен: кворум 2/3 достигается парой «лидер + один участник»,
  блок фиксируется; отставший догоняет цепочку обычной синхронизацией.
- Лидер недоступен: новые proposal не создаются, записи накапливаются в
  pending и ждут; followers отвечают `leader_unavailable` при попытке
  записи. После возвращения лидера работа продолжается.
- Перезапуск: `consensus_pending.json` восстанавливает proposals, голоса и
  pending-записи; `_reconcile()` помечает `committed` те proposal, чей блок
  уже в цепочке, и `expired` просроченные.

## Статус

`GET /consensus/status` → `node_id`, `leader_id`, `is_leader`, `quorum`,
`total_nodes`, `pending_records`, `active_proposal` (голоса, статус),
`proposals_count`, `chain_height`.

## Ошибки

`403 not_leader`, `404 proposal_not_found`, `409 proposal_in_progress`,
`409 position_conflict`, `409 commit_conflict`, `409 commit_mismatch`,
`409 invalid_state`, `409 no_pending_records`, `422 invalid_record`,
`422 invalid_proposal` (с `errors`), `422 invalid_commit`,
`422 invalid_block`, `422 invalid_status`, `422 file_not_found`,
`503 leader_unavailable`.
