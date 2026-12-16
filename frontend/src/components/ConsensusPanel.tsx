import { useState } from 'react'
import { useAsync } from '../hooks/useAsync'
import { api } from '../services/api'
import type { ConsensusProposal, ConsensusStatus } from '../types'
import { shortHash } from '../utils/format'

const btn =
  'inline-flex items-center justify-center rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50'
const btnPrimary =
  'inline-flex items-center justify-center rounded-lg bg-brand-500 px-3.5 py-2 text-sm font-medium text-white transition hover:bg-brand-600 disabled:cursor-not-allowed disabled:opacity-50'
const inputClass =
  'w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm outline-none transition focus:border-brand-500 focus:ring-2 focus:ring-brand-100'

const STATUS_LABELS: Record<string, string> = {
  proposed: 'голосование',
  committed: 'подтверждён',
  rejected: 'отклонён',
  expired: 'истёк',
  aborted: 'отменён',
}

const STATUS_STYLE: Record<string, string> = {
  proposed: 'bg-sky-100 text-sky-700',
  committed: 'bg-emerald-100 text-emerald-700',
  rejected: 'bg-rose-100 text-rose-700',
  expired: 'bg-amber-100 text-amber-700',
  aborted: 'bg-slate-100 text-slate-600',
}

function statusBadge(status: string | null | undefined) {
  const key = status ?? 'unknown'
  return (
    <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${STATUS_STYLE[key] ?? 'bg-slate-100 text-slate-600'}`}>
      {STATUS_LABELS[key] ?? key}
    </span>
  )
}

function ProposalCard({ proposal }: { proposal: ConsensusProposal }) {
  const votes = Object.values(proposal.votes)
  const accepts = votes.filter((v) => v.decision === 'accept').length
  return (
    <div className="rounded-lg border border-slate-200 p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-mono text-xs">{proposal.proposal_id}</span>
        {statusBadge(proposal.status)}
      </div>
      <dl className="mt-2 grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
        <div><dt className="text-slate-500">Позиция</dt><dd className="font-mono">#{proposal.index}</dd></div>
        <div><dt className="text-slate-500">Блок</dt><dd className="font-mono">{shortHash(proposal.block_hash)}</dd></div>
        <div><dt className="text-slate-500">Голоса</dt><dd className="font-mono">{accepts}/{votes.length} accept · кворум {proposal.quorum ?? '—'}</dd></div>
        <div><dt className="text-slate-500">Записей</dt><dd className="font-mono">{proposal.record_ids.length}</dd></div>
      </dl>
      {votes.length > 0 && (
        <ul className="mt-2 space-y-1">
          {votes.map((v) => (
            <li key={v.node_id} className="flex items-center gap-2 text-xs">
              <span className={`rounded px-1.5 py-0.5 font-medium ${v.decision === 'accept' ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'}`}>
                {v.decision}
              </span>
              <span className="font-mono">{v.node_id}</span>
              <span className="text-slate-500">{v.reason}</span>
            </li>
          ))}
        </ul>
      )}
      {proposal.error && <p className="mt-2 break-all text-xs text-rose-600">{proposal.error}</p>}
      {proposal.commit?.notify_errors && (
        <p className="mt-2 break-all text-xs text-amber-700">
          commit-уведомления не дошли: {Object.keys(proposal.commit.notify_errors).join(', ')}
        </p>
      )}
    </div>
  )
}

export function ConsensusPanel({ apiKey }: { apiKey: string }) {
  const [dealId, setDealId] = useState('')
  const [statusValue, setStatusValue] = useState(4)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const overview = useAsync(async () => {
    const [status, proposals, records] = await Promise.all([
      api.getConsensusStatus(apiKey),
      api.getConsensusProposals(apiKey),
      api.getConsensusRecords(apiKey),
    ])
    return { status, proposals: proposals.proposals, records: records.records }
  }, [apiKey])

  const status: ConsensusStatus | undefined = overview.data?.status
  const proposals = overview.data?.proposals ?? []
  const records = overview.data?.records ?? []

  async function run(fn: () => Promise<string>) {
    if (busy) return
    setBusy(true)
    setNotice(null)
    try {
      setNotice(await fn())
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
      overview.reload()
    }
  }

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold text-slate-800">Консенсус</h2>
        {status && (
          <div className="flex items-center gap-2 text-xs">
            <span className="text-slate-500">лидер</span>
            <span className="font-mono font-medium">{status.leader_id}</span>
            {status.is_leader && <span className="rounded-full bg-brand-100 px-2 py-0.5 text-brand-700">это вы</span>}
            <span className="text-slate-500">· кворум {status.quorum}/{status.total_nodes}</span>
          </div>
        )}
      </div>

      {status && (
        <dl className="mt-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
          <div><dt className="text-xs text-slate-500">Высота цепи</dt><dd className="font-mono">{status.chain_height}</dd></div>
          <div><dt className="text-xs text-slate-500">Pending записей</dt><dd className="font-mono">{status.pending_records}</dd></div>
          <div><dt className="text-xs text-slate-500">Proposals</dt><dd className="font-mono">{status.proposals_count}</dd></div>
          <div><dt className="text-xs text-slate-500">Активный proposal</dt><dd className="font-mono">{status.active_proposal ? `#${status.active_proposal.index}` : '—'}</dd></div>
        </dl>
      )}

      <div className="mt-4 flex flex-wrap items-end gap-2">
        <label className="text-xs font-medium text-slate-600">
          deal_id
          <input className={`${inputClass} mt-1 w-48`} value={dealId} onChange={(e) => setDealId(e.target.value)} placeholder="deal-123" />
        </label>
        <label className="text-xs font-medium text-slate-600">
          статус
          <select className={`${inputClass} mt-1 w-28`} value={statusValue} onChange={(e) => setStatusValue(Number(e.target.value))}>
            {Array.from({ length: 10 }, (_, i) => (
              <option key={i} value={i}>{i}</option>
            ))}
          </select>
        </label>
        <button
          className={btnPrimary}
          disabled={busy || !dealId.trim()}
          onClick={() =>
            run(async () => {
              const r = await api.submitConsensusRecord(dealId.trim(), statusValue, apiKey)
              if (r.proposal) {
                const p = r.proposal.proposal
                return `Запись ${r.record_id} → ${r.forwarded ? `forwarded на ${r.forwarded_to}` : 'лидер'}; proposal #${p.index}: ${r.proposal.outcome}`
              }
              return `Запись ${r.record_id} принята (${r.forwarded ? `переслана лидеру ${r.forwarded_to}` : 'pending'})`
            })
          }
        >
          Отправить запись
        </button>
        <button
          className={btn}
          disabled={busy || !status?.is_leader}
          title={status?.is_leader ? '' : `Только лидер ${status?.leader_id ?? ''} может формировать proposal`}
          onClick={() =>
            run(async () => {
              const r = await api.createConsensusProposal(apiKey)
              return `Proposal #${r.proposal.index} (${r.proposal.proposal_id}): ${r.outcome}`
            })
          }
        >
          Сформировать proposal
        </button>
        {status?.active_proposal && status.is_leader && (
          <button
            className={btn}
            disabled={busy}
            onClick={() =>
              run(async () => {
                const p = await api.abortConsensusProposal(status.active_proposal!.proposal_id, apiKey)
                return `Proposal ${p.proposal_id} → ${p.status}`
              })
            }
          >
            Отменить proposal
          </button>
        )}
      </div>

      {notice && <p className="mt-3 text-sm text-slate-700">{notice}</p>}
      {overview.error && <p className="mt-3 text-sm text-amber-700">{overview.error}</p>}

      {records.length > 0 && (
        <div className="mt-4">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Pending-записи</h3>
          <ul className="mt-2 space-y-1 text-xs">
            {records.map((r) => (
              <li key={r.record_id} className="flex gap-2 font-mono">
                <span className="text-slate-400">{r.record_id}</span>
                <span>{r.deal_id}</span>
                <span className="text-slate-500">status={r.status}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {proposals.length > 0 && (
        <div className="mt-4 space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Proposals</h3>
          {proposals.slice(-5).reverse().map((p) => (
            <ProposalCard key={p.proposal_id} proposal={p} />
          ))}
        </div>
      )}
    </section>
  )
}
