import { useEffect, useRef, useState } from 'react'
import { ConsensusPanel } from '../components/ConsensusPanel'
import { useApiKey } from '../context/ApiKeyContext'
import { useAsync } from '../hooks/useAsync'
import { ApiError, api } from '../services/api'
import type { Block, ChainDump, PeerStatus, SyncReport } from '../types'
import { shortHash } from '../utils/format'
import { TAMPER_MUTATIONS, applyTamper } from '../utils/tamper'

type LogKind = 'info' | 'ok' | 'err' | 'warn'

interface LogEntry {
  id: number
  time: string
  kind: LogKind
  text: string
}

const LOG_STYLE: Record<LogKind, string> = {
  info: 'text-slate-600',
  ok: 'text-emerald-700',
  err: 'text-rose-700',
  warn: 'text-amber-700',
}

const LOG_TAG: Record<LogKind, string> = {
  info: 'INFO',
  ok: ' OK ',
  err: 'FAIL',
  warn: 'WARN',
}

const SYNC_LABELS: Record<string, string> = {
  in_sync: 'синхронизирован',
  behind: 'отстаёт',
  ahead: 'опережает',
  diverged: 'расхождение',
  unreachable: 'недоступен',
  incompatible: 'несовместим',
  unknown: 'неизвестно',
}

function syncBadge(state: string | undefined, reachable: boolean, compatible: boolean) {
  if (!reachable) return 'bg-rose-100 text-rose-700'
  if (!compatible) return 'bg-amber-100 text-amber-700'
  switch (state) {
    case 'in_sync':
      return 'bg-emerald-100 text-emerald-700'
    case 'behind':
    case 'ahead':
      return 'bg-sky-100 text-sky-700'
    case 'diverged':
      return 'bg-rose-100 text-rose-700'
    default:
      return 'bg-slate-100 text-slate-600'
  }
}

function errorSummary(err: unknown): string {
  if (err instanceof ApiError) {
    const detail = err.detail
    let code = ''
    let types: string[] = []
    if (detail && typeof detail === 'object') {
      const d = detail as { code?: unknown; errors?: unknown }
      if (typeof d.code === 'string') code = ` ${d.code}`
      if (Array.isArray(d.errors)) {
        types = d.errors
          .map((e) => (e && typeof e === 'object' ? String((e as { type?: unknown }).type ?? '') : ''))
          .filter(Boolean)
      }
    }
    const suffix = types.length ? ` [${types.join(', ')}]` : ''
    return `HTTP ${err.status}${code}: ${err.message}${suffix}`
  }
  return err instanceof Error ? err.message : String(err)
}

const btn =
  'inline-flex items-center justify-center rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50'
const btnPrimary =
  'inline-flex items-center justify-center rounded-lg bg-brand-500 px-3.5 py-2 text-sm font-medium text-white transition hover:bg-brand-600 disabled:cursor-not-allowed disabled:opacity-50'
const inputClass =
  'w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm outline-none transition focus:border-brand-500 focus:ring-2 focus:ring-brand-100'

function ActionGroup({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <h2 className="text-sm font-semibold text-slate-800">{title}</h2>
      <div className="mt-3 flex flex-wrap items-end gap-2">{children}</div>
    </section>
  )
}

function PeerCard({
  peer,
  selected,
  onSelect,
  onSync,
  busy,
}: {
  peer: PeerStatus
  selected: boolean
  onSelect: () => void
  onSync: () => void
  busy: boolean
}) {
  const state = peer.sync_state ?? 'unknown'
  return (
    <section
      className={`cursor-pointer rounded-xl border p-4 shadow-sm transition ${
        selected ? 'border-brand-400 bg-brand-50/40' : 'border-slate-200 bg-white hover:border-slate-300'
      }`}
      onClick={onSelect}
    >
      <div className="flex items-center justify-between gap-2">
        <h3 className="font-semibold text-slate-800">{peer.peer_id}</h3>
        <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${syncBadge(state, peer.reachable, peer.compatible)}`}>
          {SYNC_LABELS[state] ?? state}
        </span>
      </div>
      {peer.node ? (
        <dl className="mt-3 grid grid-cols-2 gap-2 text-sm">
          <div><dt className="text-xs text-slate-500">Блоков</dt><dd className="font-mono">{peer.node.block_count}</dd></div>
          <div><dt className="text-xs text-slate-500">Высота</dt><dd className="font-mono">{peer.node.height}</dd></div>
          <div className="col-span-2"><dt className="text-xs text-slate-500">Вершина</dt><dd className="break-all font-mono text-xs">{peer.node.head_hash}</dd></div>
        </dl>
      ) : (
        <p className="mt-3 text-sm text-slate-500">
          {typeof peer.error === 'object' && peer.error ? peer.error.message : 'нет данных'}
        </p>
      )}
      <div className="mt-3 flex items-center justify-between text-xs text-slate-500">
        <span>
          {peer.reachable ? 'на связи' : 'нет связи'}
          {peer.compatible ? '' : ' · несовместима'}
          {peer.first_missing_index != null ? ` · с блока #${peer.first_missing_index}` : ''}
        </span>
        <button
          className="rounded-md border border-slate-300 bg-white px-2 py-1 font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          disabled={busy || !peer.reachable || !peer.compatible}
          onClick={(e) => {
            e.stopPropagation()
            onSync()
          }}
        >
          Синхронизировать
        </button>
      </div>
      {peer.last_error && (
        <p className="mt-2 break-all text-xs text-rose-600">{peer.last_error}</p>
      )}
    </section>
  )
}

export function NetworkPage() {
  const { apiKey } = useApiKey()
  const [logs, setLogs] = useState<LogEntry[]>([])
  const [blocks, setBlocks] = useState<Block[]>([])
  const [selectedHash, setSelectedHash] = useState<string>('')
  const [selectedPeerId, setSelectedPeerId] = useState<string>('')
  const [mutation, setMutation] = useState(TAMPER_MUTATIONS[0].value)
  const [busy, setBusy] = useState<string | null>(null)
  const logId = useRef(0)
  const logBoxRef = useRef<HTMLDivElement>(null)

  const overview = useAsync(async () => {
    const [local, peers, chain] = await Promise.all([
      api.getNodeInfo(apiKey),
      api.getPeers(apiKey),
      api.getChain(),
    ])
    return { local, peers, chain }
  }, [apiKey])

  // Автообновление: push/pull синхронизация идёт на бэкенде, UI просто опрашивает
  useEffect(() => {
    const timer = setInterval(() => overview.reload(), 4000)
    return () => clearInterval(timer)
  }, [overview.reload])

  useEffect(() => {
    if (overview.data && blocks.length === 0) {
      setBlocks(overview.data.chain.chain)
      const last = overview.data.chain.chain.at(-1)
      if (last) setSelectedHash(last.hash)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [overview.data])

  useEffect(() => {
    const peers = overview.data?.peers ?? []
    if (!selectedPeerId && peers.length > 0) setSelectedPeerId(peers[0].peer_id)
    if (selectedPeerId && !peers.some((p) => p.peer_id === selectedPeerId)) {
      setSelectedPeerId(peers[0]?.peer_id ?? '')
    }
  }, [overview.data, selectedPeerId])

  useEffect(() => {
    logBoxRef.current?.scrollTo({ top: logBoxRef.current.scrollHeight })
  }, [logs])

  function log(kind: LogKind, text: string) {
    logId.current += 1
    setLogs((prev) => [
      ...prev,
      { id: logId.current, time: new Date().toLocaleTimeString('ru-RU'), kind, text },
    ])
  }

  const peers = overview.data?.peers ?? []
  const peer = peers.find((p) => p.peer_id === selectedPeerId) ?? peers[0]
  const peerId = peer?.peer_id
  const peerReady = Boolean(peer?.reachable && peer?.compatible && peer?.node?.valid)
  const selectedBlock = blocks.find((b) => b.hash === selectedHash) ?? blocks.at(-1)

  async function runAction(id: string, fn: () => Promise<void>) {
    if (busy) return
    if (!apiKey) {
      log('err', 'Сначала укажите API-ключ в правом верхнем углу (для Compose: change-me).')
      return
    }
    setBusy(id)
    try {
      await fn()
    } catch (err) {
      log('err', errorSummary(err))
    } finally {
      setBusy(null)
      overview.reload()
    }
  }

  function describeSync(report: SyncReport): string {
    const parts = [
      `state=${report.state}`,
      `local_h=${report.local_height}`,
      `remote_h=${report.remote_height ?? '?'}`,
    ]
    if (report.common_ancestor_index != null) parts.push(`ancestor=#${report.common_ancestor_index}`)
    if (report.first_missing_index != null) parts.push(`с блока #${report.first_missing_index}`)
    if (report.blocks_received) parts.push(`получено=${report.blocks_received}`)
    if (report.blocks_sent) parts.push(`отправлено=${report.blocks_sent}`)
    if (report.duplicates_skipped) parts.push(`дубликатов=${report.duplicates_skipped}`)
    if (report.errors.length) parts.push(`errors=${report.errors.length}`)
    return parts.join(', ')
  }

  async function refreshNodes() {
    const [local, peerList] = await Promise.all([api.getNodeInfo(apiKey), api.getPeers(apiKey)])
    log(
      'info',
      `Текущая нода (${local.node_id}): ${local.block_count} блоков, height=${local.height}, valid=${local.valid}, head=${shortHash(local.head_hash)}`,
    )
    for (const p of peerList) {
      const state = p.sync_state ?? (p.reachable ? 'unknown' : 'unreachable')
      log(
        p.reachable && p.compatible ? 'ok' : 'warn',
        `Peer ${p.peer_id}: ${p.node ? `${p.node.block_count} блоков, height=${p.node.height}` : 'нет данных'} · ${state}`,
      )
    }
    const chain: ChainDump = await api.getChain()
    setBlocks(chain.chain)
    if (chain.chain.length && !chain.chain.some((b) => b.hash === selectedHash)) {
      setSelectedHash(chain.chain.at(-1)!.hash)
    }
  }

  async function createBlock() {
    const dealId = `manual-${Date.now()}`
    const receipt = await api.submitConsensusRecord(dealId, 4, apiKey)
    const chain = await api.getChain()
    setBlocks(chain.chain)
    const last = chain.chain.at(-1)
    if (last) setSelectedHash(last.hash)
    if (receipt.proposal) {
      const p = receipt.proposal.proposal
      log(
        receipt.proposal.outcome === 'committed' ? 'ok' : 'warn',
        `Запись ${receipt.record_id} → proposal #${p.index} (${p.proposal_id}): ${receipt.proposal.outcome}` +
          (receipt.forwarded ? ` · переслана лидеру ${receipt.forwarded_to}` : ''),
      )
    } else {
      log(
        'info',
        `Запись ${receipt.record_id} принята` +
          (receipt.forwarded ? ` и переслана лидеру ${receipt.forwarded_to}` : ' (pending)'),
      )
    }
  }

  async function syncNow(targetPeerId: string) {
    const report = await api.syncPeerNow(targetPeerId, apiKey)
    const kind = report.state === 'in_sync' ? 'ok' : report.state === 'diverged' || report.state === 'error' ? 'warn' : 'info'
    log(kind, `sync ${report.peer_id}: ${describeSync(report)}`)
    if (report.errors.length) {
      for (const e of report.errors.slice(0, 3)) log('err', `  ${e}`)
    }
  }

  async function sendSelected(again = false) {
    if (!selectedBlock || !peerId) throw new Error('Нет выбранного блока или peer не настроен')
    try {
      const receipt = await api.sendBlock(peerId, selectedBlock.hash, apiKey)
      log('ok', `Отправка → ${peerId}: блок #${receipt.index} hash=${shortHash(receipt.hash)} принят, valid=${receipt.validation.valid}, head=${shortHash(receipt.head_hash)}`)
    } catch (err) {
      if (again && err instanceof ApiError && err.status === 422) {
        const code = (err.detail as { code?: string } | undefined)?.code
        if (code === 'block_already_present') {
          log('ok', `${peerId} отклонила дубликат: HTTP 422 block_already_present — блок #${selectedBlock.index} уже в цепочке`)
          return
        }
      }
      throw err
    }
  }

  async function fetchSelected() {
    if (!selectedBlock || !peerId) throw new Error('Нет выбранного блока или peer не настроен')
    const remote = await api.getPeerBlock(peerId, selectedBlock.hash, apiKey)
    const match = remote.hash === selectedBlock.hash
    log(
      match ? 'ok' : 'err',
      `${peerId} → текущая: GET /blocks/${shortHash(selectedBlock.hash)} → hash=${shortHash(remote.hash)}, совпал: ${match ? 'ДА' : 'НЕТ'}`,
    )
    if (!match) throw new Error('Хэш полученного блока не совпал с отправленным')
  }

  async function sendTampered() {
    if (!selectedBlock || !peerId) throw new Error('Нет выбранного блока или peer не настроен')
    const tampered = applyTamper(selectedBlock, mutation)
    log('info', `Подделка «${mutation}»: блок #${tampered.index} hash=${shortHash(tampered.hash)} → отправка на ${peerId}`)
    try {
      const receipt = await api.forwardBlock(peerId, tampered, apiKey)
      log('err', `${peerId} ПРИНЯЛА поддельный блок #${receipt.index} — это сбой принимающей стороны!`)
    } catch (err) {
      log('ok', `${peerId} отклонила поддельный блок: ${errorSummary(err)}`)
    }
  }

  async function sendWithoutKey() {
    if (!selectedBlock) throw new Error('Нет выбранного блока')
    try {
      await api.receiveBlock(selectedBlock)
      log('err', 'Нода приняла блок БЕЗ API-ключа — это сбой!')
    } catch (err) {
      log('ok', `POST /blocks без X-API-Key → ${errorSummary(err)}`)
    }
  }

  async function fetchUnknownBlock() {
    if (!peerId) throw new Error('Peer не выбран')
    try {
      await api.getPeerBlock(peerId, 'f'.repeat(64), apiKey)
      log('err', 'Peer вернула несуществующий блок — сбой!')
    } catch (err) {
      log('ok', `GET /blocks/${'f'.repeat(12)}… у ${peerId} → ${errorSummary(err)}`)
    }
  }

  async function autoInvalidDemo() {
    if (!peerId) throw new Error('Peer не выбран')
    const ev = await api.probeInvalidBlock(peerId, apiKey)
    const types = ev.error?.errors?.map((e) => e.type).join(', ') ?? ''
    log(
      'ok',
      `Авто-демо: ${peerId} отклонила поддельный блок (${ev.error?.code ?? 'rejected'}${types ? `: ${types}` : ''}); цепь не изменилась: ${ev.receiver_unchanged ? 'да' : 'НЕТ'}`,
    )
  }

  const selectedIndex = blocks.findIndex((b) => b.hash === selectedBlock?.hash)

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Сеть нод</h1>
        <p className="mt-1 text-sm text-slate-600">
          Три независимые ноды с автоматической синхронизацией: новая запись запускает
          push-уведомление, а фоновый опрос (pull) догоняет отставшие цепочки.
          Выберите ноду в шапке, чтобы смотреть её состояние. Журнал ниже показывает
          ручные сценарии и ошибки.
        </p>
      </div>

      {overview.error && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {overview.error} Проверьте API-ключ (для локального Compose: <code>change-me</code>).
        </div>
      )}

      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex items-center justify-between">
          <h2 className="font-semibold text-slate-800">Текущая нода</h2>
          <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${overview.data?.local?.valid ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>
            {overview.data?.local ? (overview.data.local.valid ? 'цепь валидна' : 'цепь невалидна') : '…'}
          </span>
        </div>
        {overview.data?.local ? (
          <dl className="mt-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
            <div><dt className="text-xs text-slate-500">Нода</dt><dd className="font-mono">{overview.data.local.node_id}</dd></div>
            <div><dt className="text-xs text-slate-500">Блоков</dt><dd className="font-mono">{overview.data.local.block_count}</dd></div>
            <div><dt className="text-xs text-slate-500">Высота</dt><dd className="font-mono">{overview.data.local.height}</dd></div>
            <div><dt className="text-xs text-slate-500">Сеть</dt><dd className="font-mono text-xs">{overview.data.local.network_id}</dd></div>
            <div className="col-span-2 sm:col-span-4"><dt className="text-xs text-slate-500">Вершина</dt><dd className="break-all font-mono text-xs">{overview.data.local.head_hash}</dd></div>
          </dl>
        ) : (
          <p className="mt-3 text-sm text-slate-500">{overview.loading ? 'Загрузка…' : 'Нет данных'}</p>
        )}
      </section>

      <ConsensusPanel apiKey={apiKey} />

      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-slate-800">Известные peers</h2>
          <button className="text-xs font-medium text-slate-500 underline underline-offset-2 hover:text-slate-700" onClick={() => overview.reload()}>
            Обновить
          </button>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          {peers.map((p) => (
            <PeerCard
              key={p.peer_id}
              peer={p}
              selected={p.peer_id === peerId}
              onSelect={() => setSelectedPeerId(p.peer_id)}
              onSync={() => runAction(`sync-${p.peer_id}`, () => syncNow(p.peer_id))}
              busy={busy !== null}
            />
          ))}
          {peers.length === 0 && (
            <p className="text-sm text-slate-500">Peers не настроены (PEERS_JSON пуст).</p>
          )}
        </div>
      </section>

      <ActionGroup title="Данные">
        <button className={btnPrimary} onClick={() => runAction('refresh', refreshNodes)} disabled={busy !== null || overview.loading}>
          Обновить состояние и цепочку
        </button>
        <button className={btn} onClick={() => runAction('create', createBlock)} disabled={busy !== null}>
          Добавить запись (консенсус)
        </button>
        <button className={btn} onClick={() => runAction('syncall', async () => {
          const reports = await api.syncAllNow(apiKey)
          for (const r of reports) log(r.state === 'in_sync' ? 'ok' : 'warn', `sync ${r.peer_id}: ${describeSync(r)}`)
        })} disabled={busy !== null}>
          Синхронизировать со всеми
        </button>
        <div className="flex items-end gap-2">
          <label className="text-xs font-medium text-slate-600">
            Блок для операций
            <select
              className={`${inputClass} mt-1 w-72`}
              value={selectedBlock?.hash ?? ''}
              onChange={(e) => setSelectedHash(e.target.value)}
            >
              {blocks.length === 0 && <option value="">— цепочка не загружена —</option>}
              {[...blocks].reverse().map((b) => (
                <option key={b.hash} value={b.hash}>
                  #{b.index} · {shortHash(b.hash)} · {b.transactions.length} записей
                </option>
              ))}
            </select>
          </label>
        </div>
      </ActionGroup>

      <ActionGroup title={`Операции с peer: ${peerId ?? '—'}`}>
        <button className={btn} onClick={() => runAction('send', () => sendSelected())} disabled={busy !== null || !selectedBlock || !peerReady}>
          Отправить блок
        </button>
        <button className={btn} onClick={() => runAction('fetch', fetchSelected)} disabled={busy !== null || !selectedBlock || !peerReady}>
          Запросить блок
        </button>
        <button className={btn} onClick={() => runAction('resend', () => sendSelected(true))} disabled={busy !== null || !selectedBlock || !peerReady}>
          Отправить повторно (дубликат)
        </button>
        <button className={btn} onClick={() => runAction('syncpeer', () => syncNow(peerId!))} disabled={busy !== null || !peerReady}>
          Принудительная синхронизация
        </button>
        <button className={btn} onClick={() => runAction('auto', autoInvalidDemo)} disabled={busy !== null || !peerReady}>
          Авто-демо отказа на подделку
        </button>
        <p className="w-full text-xs text-slate-500">
          Peer принимает только следующий по счёту блок. Если он отстаёт — «Принудительная
          синхронизация» догонит его по диапазону блоков.
        </p>
      </ActionGroup>

      <ActionGroup title="Поломки (негативные сценарии)">
        <label className="text-xs font-medium text-slate-600">
          Тип подделки
          <select
            className={`${inputClass} mt-1 w-64`}
            value={mutation}
            onChange={(e) => setMutation(e.target.value)}
          >
            {TAMPER_MUTATIONS.map((m) => (
              <option key={m.value} value={m.value}>{m.label}</option>
            ))}
          </select>
        </label>
        <button className={btn} onClick={() => runAction('tamper', sendTampered)} disabled={busy !== null || !selectedBlock || !peerReady}>
          Отправить поддельный блок
        </button>
        <button className={btn} onClick={() => runAction('nokey', sendWithoutKey)} disabled={busy !== null || !selectedBlock}>
          Тот же блок без API-ключа
        </button>
        <button className={btn} onClick={() => runAction('unknown', fetchUnknownBlock)} disabled={busy !== null || !peerId}>
          Запросить несуществующий блок
        </button>
      </ActionGroup>

      <section className="rounded-xl border border-slate-200 bg-white shadow-sm">
        <header className="flex items-center justify-between border-b border-slate-100 px-4 py-3">
          <h2 className="text-sm font-semibold text-slate-800">Журнал действий</h2>
          <button className="text-xs font-medium text-slate-500 underline underline-offset-2 hover:text-slate-700" onClick={() => setLogs([])}>
            Очистить
          </button>
        </header>
        <div ref={logBoxRef} className="h-72 overflow-y-auto bg-slate-50 p-3 font-mono text-xs leading-5">
          {logs.length === 0 && (
            <p className="text-slate-400">Журнал пуст. Нажмите «Обновить состояние» или любой шаг выше. Автосинхронизация работает в фоне и в журнал не пишется.</p>
          )}
          {logs.map((entry) => (
            <p key={entry.id} className={LOG_STYLE[entry.kind]}>
              <span className="text-slate-400">[{entry.time}]</span>{' '}
              <span className="font-semibold">{LOG_TAG[entry.kind]}</span>{' '}
              {entry.text}
            </p>
          ))}
        </div>
      </section>

      {selectedIndex >= 0 && (
        <p className="text-xs text-slate-500">
          Выбран блок #{selectedBlock?.index} ({shortHash(selectedBlock?.hash)}) — позиция {selectedIndex + 1} от генезиса.
          Подделки применяются к копии блока на клиенте и отправляются через{' '}
          <code className="rounded bg-slate-100 px-1">POST /network/peers/{peerId ?? '{peer}'}/blocks/raw</code> (dev/demo).
        </p>
      )}
    </div>
  )
}
