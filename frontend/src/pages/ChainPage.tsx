import { useState } from 'react'
import { buttonClass, Card, ErrorBox, Spinner } from '../components/ui'
import { useApiKey } from '../context/ApiKeyContext'
import { useAsync } from '../hooks/useAsync'
import { api } from '../services/api'
import type { ChainError, ValidationReport } from '../types'
import { formatUnix, shortHash } from '../utils/format'
import { statusLabel } from '../utils/status'
import { TAMPER_MUTATIONS } from '../utils/tamper'

const MUTATIONS = TAMPER_MUTATIONS

function ErrorDetails({ error }: { error: ChainError }) {
  return (
    <li className="rounded-md bg-white/70 px-3 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded bg-red-100 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-red-800">
          {error.type}
        </span>
        {error.block_index !== null && (
          <span className="font-mono text-xs text-slate-500">блок #{error.block_index}</span>
        )}
        {error.tx_index !== null && (
          <span className="font-mono text-xs text-slate-500">запись #{error.tx_index}</span>
        )}
      </div>
      <p className="mt-1 text-xs text-red-900">{error.message}</p>
      {(error.expected !== null || error.actual !== null) && (
        <dl className="mt-1 grid gap-x-4 gap-y-0.5 font-mono text-[11px] text-slate-600 sm:grid-cols-2">
          {error.expected !== null && (
            <div className="flex gap-1">
              <dt className="text-slate-400">ожидалось:</dt>
              <dd className="break-all" title={error.expected}>{shortHash(error.expected, 12)}</dd>
            </div>
          )}
          {error.actual !== null && (
            <div className="flex gap-1">
              <dt className="text-slate-400">получено:</dt>
              <dd className="break-all" title={error.actual}>{shortHash(error.actual, 12)}</dd>
            </div>
          )}
        </dl>
      )}
    </li>
  )
}

function ReportView({ title, report }: { title: string; report: ValidationReport }) {
  return (
    <div
      className={`rounded-lg border px-4 py-3 text-sm ${
        report.valid
          ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
          : 'border-red-200 bg-red-50 text-red-800'
      }`}
    >
      <p className="font-semibold">
        {title}: {report.valid ? 'всё в порядке' : `найдено проблем — ${report.errors.length}`}
      </p>
      {!report.valid && (
        <ul className="mt-2 list-none space-y-2">
          {report.errors.map((e, i) => (
            <ErrorDetails key={i} error={e} />
          ))}
        </ul>
      )}
    </div>
  )
}

export function ChainPage() {
  const { apiKey } = useApiKey()
  const chain = useAsync(() => api.getChain(), [])
  const [reports, setReports] = useState<{ chain?: ValidationReport; files?: ValidationReport }>({})
  const [checking, setChecking] = useState(false)
  const [checkError, setCheckError] = useState<string | null>(null)
  const [tampered, setTampered] = useState(false)
  useAsync(async () => {
    try {
      const state = await api.demoState(apiKey)
      setTampered(state.tampered)
    } catch {
      // dev/demo-эндпоинт может быть выключен (APP_ENV=prod) — просто не показываем баннер
    }
    return null
  }, [apiKey])
  const [blockIndex, setBlockIndex] = useState<number | null>(null)
  const [mutation, setMutation] = useState(MUTATIONS[0].value)
  const [demoBusy, setDemoBusy] = useState(false)
  const [demoError, setDemoError] = useState<string | null>(null)

  async function runChecks() {
    setChecking(true)
    setCheckError(null)
    try {
      const [c, f] = await Promise.all([api.validateChain(), api.verifyFiles()])
      setReports({ chain: c, files: f })
    } catch (err) {
      setCheckError(err instanceof Error ? err.message : 'Проверка не удалась')
    } finally {
      setChecking(false)
    }
  }

  async function runTamper() {
    if (!apiKey) {
      setDemoError('Укажите API-ключ в правом верхнем углу (для docker-compose: change-me).')
      return
    }
    if (blockIndex === null) return
    setDemoBusy(true)
    setDemoError(null)
    try {
      const result = await api.tamperBlock(blockIndex, mutation, apiKey)
      setTampered(result.tampered)
      setReports((prev) => ({ ...prev, chain: result.report }))
      chain.reload()
    } catch (err) {
      setDemoError(err instanceof Error ? err.message : 'Порча не удалась')
    } finally {
      setDemoBusy(false)
    }
  }

  async function runRestore() {
    if (!apiKey) {
      setDemoError('Укажите API-ключ в правом верхнем углу (для docker-compose: change-me).')
      return
    }
    setDemoBusy(true)
    setDemoError(null)
    try {
      const result = await api.restoreChain(apiKey)
      setTampered(result.tampered)
      setReports((prev) => ({ ...prev, chain: result.report }))
      chain.reload()
    } catch (err) {
      setDemoError(err instanceof Error ? err.message : 'Восстановление не удалось')
    } finally {
      setDemoBusy(false)
    }
  }

  // Свежие блоки сверху
  const blocks = chain.data ? [...chain.data.chain].reverse() : []
  const selectedBlock = blockIndex ?? (blocks.length > 1 ? blocks[1].index : blocks[0]?.index ?? 0)

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Блокчейн</h1>
          <p className="mt-1 text-sm text-slate-600">
            Журнал смен статусов. Каждый блок хранит хэш предыдущего, поэтому подмена записи задним числом ломает цепочку.
          </p>
        </div>
        <button className={buttonClass} onClick={runChecks} disabled={checking}>
          {checking ? 'Проверяем…' : 'Проверить целостность'}
        </button>
      </div>

      {checkError && <ErrorBox message={checkError} />}
      {(reports.chain || reports.files) && (
        <div className="grid gap-3 sm:grid-cols-2">
          {reports.chain && <ReportView title="Цепочка блоков" report={reports.chain} />}
          {reports.files && <ReportView title="Прикреплённые файлы" report={reports.files} />}
        </div>
      )}

      {chain.data && (
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="font-semibold">Учебная порча данных</p>
              <p className="mt-1 text-xs text-slate-500">
                Меняет блок только в памяти сервера — файл цепочки не трогается,
                после перезапуска ноды данные снова целые. Доступно при APP_ENV=dev/demo.
              </p>
            </div>
            {tampered && (
              <span className="rounded-full bg-red-100 px-3 py-1 text-xs font-semibold text-red-800">
                цепочка повреждена
              </span>
            )}
          </div>
          <div className="mt-4 grid gap-3 sm:grid-cols-[1fr_1.4fr_auto_auto] sm:items-end">
            <label className="text-xs font-medium text-slate-600">
              Блок
              <select
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
                value={selectedBlock}
                onChange={(e) => setBlockIndex(Number(e.target.value))}
              >
                {chain.data.chain.map((b) => (
                  <option key={b.index} value={b.index}>
                    #{b.index} · {b.transactions.length} записей
                  </option>
                ))}
              </select>
            </label>
            <label className="text-xs font-medium text-slate-600">
              Что изменить
              <select
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
                value={mutation}
                onChange={(e) => setMutation(e.target.value)}
              >
                {MUTATIONS.map((m) => (
                  <option key={m.value} value={m.value}>{m.label}</option>
                ))}
              </select>
              <span className="mt-1 block text-[11px] font-normal text-slate-400">
                {MUTATIONS.find((m) => m.value === mutation)?.hint}
              </span>
            </label>
            <button
              className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-red-700 disabled:opacity-50"
              onClick={runTamper}
              disabled={demoBusy || chain.data.chain.length === 0}
            >
              Повредить
            </button>
            <button
              className={buttonClass}
              onClick={runRestore}
              disabled={demoBusy}
            >
              Восстановить
            </button>
          </div>
          {demoError && <div className="mt-3"><ErrorBox message={demoError} /></div>}
        </Card>
      )}

      {chain.loading && <Spinner />}
      {chain.error && <ErrorBox message={chain.error} onRetry={chain.reload} />}

      {chain.data && (
        <p className="text-sm text-slate-500">Блоков в цепочке: {chain.data.chain.length}</p>
      )}

      <div className="space-y-3">
        {blocks.map((b) => (
          <Card key={b.index}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="font-semibold">Блок #{b.index}</p>
              <p className="text-xs text-slate-500">{formatUnix(b.timestamp)}</p>
            </div>
            <dl className="mt-2 grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2">
              <div className="flex gap-2">
                <dt className="text-slate-500">Хэш</dt>
                <dd className="font-mono" title={b.hash}>{shortHash(b.hash, 10)}</dd>
              </div>
              <div className="flex gap-2">
                <dt className="text-slate-500">Предыдущий</dt>
                <dd className="font-mono" title={b.previous_hash}>{shortHash(b.previous_hash, 10)}</dd>
              </div>
            </dl>
            {b.transactions.length > 0 && (
              <ul className="mt-3 divide-y divide-slate-100 border-t border-slate-100 text-sm">
                {b.transactions.map((tx, i) => (
                  <li key={i} className="flex flex-wrap items-center justify-between gap-2 py-2">
                    <span>
                      <span className="font-medium">{statusLabel(tx.status)}</span>
                      <span className="text-slate-500"> · сделка </span>
                      <span className="font-mono text-xs text-slate-500" title={tx.deal_id}>
                        {shortHash(tx.deal_id, 6)}
                      </span>
                    </span>
                    {tx.file_path && (
                      <span className="text-xs text-slate-500" title={tx.file_hash ?? ''}>
                        📎 {tx.file_path}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Card>
        ))}
      </div>
    </div>
  )
}
