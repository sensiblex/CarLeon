# CarLeon

## Структура проекта

```
CarLeon/
├── backend/                  # FastAPI бэкенд (один Docker-образ = одна нода)
│   ├── app/
│   │   ├── api/
│   │   │   ├── v1/           # REST-эндпоинты v1
│   │   │   │   ├── deals.py          # сделки (CRUD)
│   │   │   │   ├── tracking.py       # точки трекинга + запись в цепочку
│   │   │   │   ├── blockchain.py     # чтение/проверка цепочки
│   │   │   │   ├── network.py        # узел↔узел: info, peers, блоки
│   │   │   │   └── consensus.py      # консенсус: записи, proposals, голоса, commit
│   │   │   ├── deps.py        # зависимости FastAPI (сервисы)
│   │   │   └── router.py      # сборка /api/v1
│   │   ├── blockchain/        # Собственный блокчейн
│   │   │   ├── block.py       # Block: хэш, сериализация
│   │   │   ├── chain.py       # Blockchain: валидация, добавление блоков
│   │   │   ├── storage.py     # JSON-хранилище (атомарная запись, загрузка)
│   │   │   └── transaction.py # StatusChange, DealStatus, хэши файлов
│   │   ├── consensus/         # Консенсус: фиксированный лидер, proposal/vote/commit
│   │   │   ├── service.py     # state machine, кворум, валидация proposal
│   │   │   └── pending.py     # durable pending-состояние (consensus_pending.json)
│   │   ├── core/              # config (env), security (X-API-Key)
│   │   ├── models/            # SQLAlchemy ORM: Deal, TrackingPoint
│   │   ├── schemas/           # Pydantic-схемы запросов/ответов
│   │   ├── services/          # бизнес-логика
│   │   │   ├── blockchain_service.py  # записи в цепочку, приём peer-блоков
│   │   │   ├── network_service.py     # HTTP-клиент пиров, push/pull синхронизация
│   │   │   ├── peer_store.py          # persistent-хранилище известных узлов
│   │   │   ├── deal_service.py
│   │   │   └── tracking_service.py   # смена статуса → запись через консенсус
│   │   ├── db/                # engine, сессии, Base
│   │   └── main.py            # FastAPI app, lifespan
│   ├── tests/                 # pytest: chain, API, сеть, синхронизация, трекинг, консенсус
│   ├── alembic/               # миграции БД (сейчас create_all на старте)
│   ├── demo.py                # консольное демо блокчейна (одна нода)
│   ├── data/                  # runtime JSON-цепочки (gitignored)
│   ├── Dockerfile             # python:3.13-slim + uvicorn
│   ├── requirements.txt
│   └── .env.example
│
├── frontend/                  # React SPA (Vite + Tailwind)
│   ├── src/
│   │   ├── components/        # Layout, StatusBadge, StatusProgress, ui,
│   │   │                      # ConsensusPanel (лидер, proposals, голоса)
│   │   ├── pages/             # TrackPage, DealsPage, DealPage,
│   │   │                      # ChainPage, NetworkPage (ноды, peers, синхронизация)
│   │   ├── hooks/             # useAsync
│   │   ├── services/api.ts    # API-клиент
│   │   ├── utils/             # статусы, форматирование
│   │   ├── context/           # ApiKeyContext, NodeContext (выбор ноды)
│   │   └── types/             # TypeScript-типы ответов API
│   ├── Dockerfile             # multi-stage: vite build → nginx
│   ├── nginx.conf             # статика + прокси /api → node-a:8000
│   └── package.json
│
├── scripts/
│   └── network_manual_test.py  # ручной прогон сетевых сценариев (stdlib)
├── docker-compose.yml         # node-a :8000, node-b :8001, node-c :8002, frontend :3001, postgres
├── architecture.md            # общая архитектура
├── network_architecture.md    # сетевое взаимодействие нод (спринт 4)
├── network_protocol.md        # контракт peer-API
├── consensus_protocol.md      # протокол консенсуса (лидер, кворум, commit)
├── network_test_scenarios.md  # позитивные/негативные сценарии
├── network_manual_test.md     # инструкция ручного тестирования и демо
├── data_format.md             # форматы блоков, записей, API
├── analytics.md               # целевые метрики и отчёты
├── structure.md               # этот файл
└── README.md
```

## Ключевые потоки

- **Смена статуса**: `POST /deals/{track}/tracking` → запись `TrackingPoint`
  в PostgreSQL + `StatusChange` через консенсус (`/blockchain/status` и
  трекинг идут тем же путём): запись принимается любой нодой, пересылается
  лидеру (`LEADER_NODE_ID`), лидер собирает proposal, участники голосуют,
  при кворуме блок коммитится (`tx_hash`, `block_index` проставляются в
  точку трекинга; для pending-записи они `null`).
- Обмен и автосинхронизация блоками между нодами (push + pull) и модель
  доступа — см. [network_architecture.md](network_architecture.md) и
  [network_protocol.md](network_protocol.md).
