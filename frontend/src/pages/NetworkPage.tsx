import { useEffect, useRef, useState } from 'react'
import { useApiKey } from '../context/ApiKeyContext'
import { useAsync } from '../hooks/useAsync'
import { ApiError, api } from '../services/api'
import type { Block, ChainDump } from '../types'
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

export function NetworkPage() {
  const { apiKey } = useApiKey()
  const [logs, setLogs] = useState<LogEntry[]>([])
  const [blocks, setBlocks] = useState<Block[]>([])
  const [selectedHash, setSelectedHash] = useState<string>('')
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
    const firstPeer = peers[0]
    const peer = firstPeer ? await api.getPeerInfo(firstPeer.peer_id, apiKey) : undefined
    return { local, peers, peer, chain }
  }, [apiKey])

  useEffect(() => {
    if (overview.data && blocks.length === 0) {
      setBlocks(overview.data.chain.chain)
      const last = overview.data.chain.chain.at(-1)
      if (last) setSelectedHash(last.hash)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [overview.data])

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

  const peerId = overview.data?.peer?.peer_id ?? overview.data?.peers[0]?.peer_id
  const peerReady = Boolean(
    overview.data?.peer?.reachable &&
      overview.data?.peer?.compatible &&
      overview.data?.peer?.node?.valid,
  )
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

  async function refreshNodes() {
    const [local, peers] = await Promise.all([api.getNodeInfo(apiKey), api.getPeers(apiKey)])
    const peer = peers[0] ? await api.getPeerInfo(peers[0].peer_id, apiKey) : null
    log(
      'info',
      `Node A (${local.node_id}): ${local.block_count} блоков, height=${local.height}, valid=${local.valid}, head=${shortHash(local.head_hash)}`,
    )
    if (peer?.node) {
      log(
        peer.compatible && peer.reachable ? 'ok' : 'warn',
        `Node B (${peer.node.node_id}): ${peer.node.block_count} блоков, height=${peer.node.height}, valid=${peer.node.valid}, reachable=${peer.reachable}, compatible=${peer.compatible}`,
      )
    } else {
      log('err', `Node B (${peer?.peer_id ?? 'peer'}): недоступна — ${errorSummary(peer?.error ?? 'нет ответа')}`)
    }
    const chain: ChainDump = await api.getChain()
    setBlocks(chain.chain)
    if (chain.chain.length && !chain.chain.some((b) => b.hash === selectedHash)) {
      setSelectedHash(chain.chain.at(-1)!.hash)
    }
  }

  async function createBlock() {
    const dealId = `manual-${Date.now()}`
    const created = await api.addStatusChange(dealId, 4, apiKey)
    const chain = await api.getChain()
    setBlocks(chain.chain)
    const block = chain.chain[created.block_index]
    if (block) {
      setSelectedHash(block.hash)
      log('ok', `Node A: создан блок #${block.index} hash=${shortHash(block.hash)} (запись ${block.transactions[0]?.deal_id}, статус ${block.transactions[0]?.status})`)
    } else {
      log('warn', `Запись добавлена (tx_hash=${shortHash(created.tx_hash)}), но блок не найден в цепочке`)
    }
  }

  async function sendSelected(again = false) {
    if (!selectedBlock || !peerId) throw new Error('Нет выбранного блока или peer не настроен')
    try {
      const receipt = await api.sendBlock(peerId, selectedBlock.hash, apiKey)
      log('ok', `Node A → Node B: блок #${receipt.index} hash=${shortHash(receipt.hash)} принят, valid=${receipt.validation.valid}, head B=${shortHash(receipt.head_hash)}`)
    } catch (err) {
      // Повторная отправка: block_already_present — ожидаемый отказ, это и есть суть сценария
      if (again && err instanceof ApiError && err.status === 422) {
        const code = (err.detail as { code?: string } | undefined)?.code
        if (code === 'block_already_present') {
          log('ok', `Node B отклонила дубликат: HTTP 422 block_already_present — блок #${selectedBlock.index} уже в цепочке, повтор не добавлен`)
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
      `Node B → Node A: GET /blocks/${shortHash(selectedBlock.hash)} → hash=${shortHash(remote.hash)}, совпал: ${match ? 'ДА' : 'НЕТ'}`,
    )
    if (!match) throw new Error('Хэш полученного блока не совпал с отправленным')
  }

  async function sendTampered() {
    if (!selectedBlock || !peerId) throw new Error('Нет выбранного блока или peer не настроен')
    const tampered = applyTamper(selectedBlock, mutation)
    log('info', `Подделка «${mutation}»: блок #${tampered.index} hash=${shortHash(tampered.hash)} → отправка на Node B`)
    try {
      const receipt = await api.forwardBlock(peerId, tampered, apiKey)
      log('err', `Node B ПРИНЯЛ поддельный блок #${receipt.index} — это сбой принимающей стороны!`)
    } catch (err) {
      log('ok', `Node B отклонил поддельный блок: ${errorSummary(err)}`)
    }
  }

  async function sendWithoutKey() {
    if (!selectedBlock) throw new Error('Нет выбранного блока')
    try {
      await api.receiveBlock(selectedBlock)
      log('err', 'Node A приняла блок БЕЗ API-ключа — это сбой!')
    } catch (err) {
      log('ok', `POST /blocks без X-API-Key → ${errorSummary(err)}`)
    }
  }

  async function fetchUnknownBlock() {
    if (!peerId) throw new Error('Peer не настроен')
    try {
      await api.getPeerBlock(peerId, 'f'.repeat(64), apiKey)
      log('err', 'Node B вернула несуществующий блок — сбой!')
    } catch (err) {
      log('ok', `GET /blocks/${'f'.repeat(12)}… у Node B → ${errorSummary(err)}`)
    }
  }

  async function syncPeer() {
    if (!peerId) throw new Error('Peer не настроен')
    const [local, remote] = await Promise.all([
      api.getNodeInfo(apiKey),
      api.getPeerInfo(peerId, apiKey),
    ])
    if (!remote.node) throw new Error(`Node B недоступна: ${errorSummary(remote.error ?? 'нет ответа')}`)
    const chain = await api.getChain()
    const remoteCount = remote.node.block_count
    if (remoteCount === chain.chain.length) {
      if (remote.node.head_hash !== local.head_hash) {
        log('err', `Цепи разошлись при одинаковой высоте: A head=${shortHash(local.head_hash)}, B head=${shortHash(remote.node.head_hash)}. Автослияния нет.`)
        return
      }
      log('info', 'Цепи уже синхронизированы — отправлять нечего.')
      return
    }
    if (remoteCount > chain.chain.length) {
      log('err', `Node B впереди Node A (${remoteCount} > ${chain.chain.length}) — догонять нечего.`)
      return
    }
    let sent = 0
    for (let i = remoteCount; i < chain.chain.length; i++) {
      const block = chain.chain[i]
      const receipt = await api.sendBlock(peerId, block.hash, apiKey)
      sent += 1
      log('ok', `sync: блок #${receipt.index} hash=${shortHash(receipt.hash)} → Node B (accepted=${receipt.accepted})`)
    }
    log('ok', `Синхронизация завершена: отправлено ${sent} блоков. Node B: ${chain.chain.length} блоков.`)
  }

  async function autoInvalidDemo() {
    if (!peerId) throw new Error('Peer не настроен')
    const ev = await api.probeInvalidBlock(peerId, apiKey)
    const types = ev.error?.errors?.map((e) => e.type).join(', ') ?? ''
    log(
      'ok',
      `Авто-демо: Node B отклонила поддельный блок (${ev.error?.code ?? 'rejected'}${types ? `: ${types}` : ''}); цепь не изменилась: ${ev.receiver_unchanged ? 'да' : 'НЕТ'}`,
    )
  }

  const selectedIndex = blocks.findIndex((b) => b.hash === selectedBlock?.hash)

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Сеть нод</h1>
        <p className="mt-1 text-sm text-slate-600">
          Лаборатория обмена блоками между двумя независимыми нодами. Каждое действие
          пишется в журнал ниже — видно реальный запрос, ответ и код ошибки.
        </p>
      </div>

      {overview.error && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {overview.error} Проверьте API-ключ (для локального Compose: <code>change-me</code>).
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between">
            <h2 className="font-semibold text-slate-800">Node A · отправитель</h2>
            <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${overview.data?.local?.valid ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>
              {overview.data?.local ? (overview.data.local.valid ? 'цепь валидна' : 'цепь невалидна') : '…'}
            </span>
          </div>
          {overview.data?.local ? (
            <dl className="mt-3 grid grid-cols-2 gap-3 text-sm">
              <div><dt className="text-xs text-slate-500">Блоков</dt><dd className="font-mono">{overview.data.local.block_count}</dd></div>
              <div><dt className="text-xs text-slate-500">Высота</dt><dd className="font-mono">{overview.data.local.height}</dd></div>
              <div className="col-span-2"><dt className="text-xs text-slate-500">Вершина</dt><dd className="break-all font-mono text-xs">{overview.data.local.head_hash}</dd></div>
            </dl>
          ) : (
            <p className="mt-3 text-sm text-slate-500">{overview.loading ? 'Загрузка…' : 'Нет данных'}</p>
          )}
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between">
            <h2 className="font-semibold text-slate-800">Node B · получатель (peer)</h2>
            <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${peerReady ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'}`}>
              {overview.data?.peer
                ? !overview.data.peer.reachable
                  ? 'нет связи'
                  : !overview.data.peer.compatible
                    ? 'несовместима'
                    : overview.data.peer.node?.valid
                      ? 'на связи · валидна'
                      : 'цепь невалидна'
                : '…'}
            </span>
          </div>
          {overview.data?.peer?.node ? (
            <dl className="mt-3 grid grid-cols-2 gap-3 text-sm">
              <div><dt className="text-xs text-slate-500">Блоков</dt><dd className="font-mono">{overview.data.peer.node.block_count}</dd></div>
              <div><dt className="text-xs text-slate-500">Высота</dt><dd className="font-mono">{overview.data.peer.node.height}</dd></div>
              <div className="col-span-2"><dt className="text-xs text-slate-500">Вершина</dt><dd className="break-all font-mono text-xs">{overview.data.peer.node.head_hash}</dd></div>
            </dl>
          ) : (
            <p className="mt-3 text-sm text-slate-500">
              {typeof overview.data?.peer?.error === 'object' && overview.data.peer.error
                ? overview.data.peer.error.message
                : 'Узел не опрошен'}
            </p>
          )}
        </section>
      </div>

      <ActionGroup title="Подготовка">
        <button className={btnPrimary} onClick={() => runAction('refresh', refreshNodes)} disabled={busy !== null || overview.loading}>
          Обновить состояние нод и цепочку
        </button>
        <button className={btn} onClick={() => runAction('create', createBlock)} disabled={busy !== null}>
          Создать блок на Node A
        </button>
        <div className="flex items-end gap-2">
          <label className="text-xs font-medium text-slate-600">
            Блок Node A для операций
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

      <ActionGroup title="Обмен блоком (положительные сценарии)">
        <button className={btn} onClick={() => runAction('send', () => sendSelected())} disabled={busy !== null || !selectedBlock || !peerReady}>
          Отправить Node B
        </button>
        <button className={btn} onClick={() => runAction('fetch', fetchSelected)} disabled={busy !== null || !selectedBlock || !peerReady}>
          Запросить у Node B
        </button>
        <button className={btn} onClick={() => runAction('resend', () => sendSelected(true))} disabled={busy !== null || !selectedBlock || !peerReady}>
          Отправить повторно (дубликат)
        </button>
        <p className="w-full text-xs text-slate-500">
          Node B принимает только следующий по счёту блок. Если она отстаёт — сначала «Догнать цепочку Node B», потом отправляйте новые.
        </p>
        <button className={btn} onClick={() => runAction('sync', syncPeer)} disabled={busy !== null || !peerReady}>
          Догнать цепочку Node B
        </button>
        <button className={btn} onClick={() => runAction('auto', autoInvalidDemo)} disabled={busy !== null || !peerReady}>
          Авто-демо отказа на подделку
        </button>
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
          Отправить поддельный блок на Node B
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
            <p className="text-slate-400">Журнал пуст. Нажмите «Обновить состояние нод» или любой шаг выше.</p>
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
          <code className="rounded bg-slate-100 px-1">POST /network/peers/node-b/blocks/raw</code> (dev/demo).
        </p>
      )}
    </div>
  )
}
