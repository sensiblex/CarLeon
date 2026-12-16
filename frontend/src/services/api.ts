import type {
  ApiResponse,
  Block,
  BlockReceipt,
  ChainDump,
  ConsensusProposal,
  ConsensusRecord,
  ConsensusRecordReceipt,
  ConsensusStatus,
  Deal,
  DealCreate,
  InvalidBlockEvidence,
  NetworkNodeInfo,
  PeerStatus,
  StatusChange,
  SyncReport,
  TrackingPoint,
  ValidationReport,
} from '../types'

const BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? '/api/v1'

// '' — запросы идут на тот же origin (nginx / vite-прокси).
// Для прямого обращения к node-b/node-c подставляется origin вида http://localhost:8001.
let nodeOrigin = ''

export function setApiNode(origin: string) {
  nodeOrigin = origin.replace(/\/+$/, '')
}

export function apiUrl(path: string): string {
  if (BASE.startsWith('http')) return `${BASE}${path}`
  return `${nodeOrigin}${BASE}${path}`
}

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(message: string, status: number, detail?: unknown) {
    super(message)
    this.status = status
    this.detail = detail
  }
}

function errorMessage(body: unknown, fallback: string): string {
  if (body && typeof body === 'object') {
    const b = body as { detail?: unknown; error?: unknown }
    if (typeof b.detail === 'string') return b.detail
    if (b.detail && typeof b.detail === 'object') {
      const detail = b.detail as { message?: unknown; errors?: unknown }
      const message = typeof detail.message === 'string' ? detail.message : ''
      const errors = Array.isArray(detail.errors)
        ? detail.errors
            .map((e) => (e && typeof e === 'object' && 'message' in e ? String(e.message) : ''))
            .filter(Boolean)
        : []
      return [message, ...errors].filter(Boolean).join(': ') || fallback
    }
    // Ошибки валидации FastAPI: detail — массив объектов
    if (Array.isArray(b.detail)) {
      return b.detail
        .map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : ''))
        .filter(Boolean)
        .join('; ') || fallback
    }
    if (typeof b.error === 'string') return b.error
  }
  return fallback
}

async function request<T>(
  path: string,
  options: { method?: string; body?: unknown; apiKey?: string } = {},
): Promise<T> {
  const headers: Record<string, string> = {}
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  if (options.apiKey) headers['X-API-Key'] = options.apiKey

  let res: Response
  try {
    res = await fetch(apiUrl(path), {
      method: options.method ?? 'GET',
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    })
  } catch {
    throw new ApiError('Не удалось связаться с сервером. Проверьте, что бэкенд запущен.', 0)
  }

  const json: unknown = await res.json().catch(() => null)
  if (!res.ok) {
    const fallback =
      res.status === 401 ? 'Неверный или отсутствующий API-ключ' : `Ошибка сервера (${res.status})`
    const detail = json && typeof json === 'object' ? (json as { detail?: unknown }).detail : undefined
    throw new ApiError(errorMessage(json, fallback), res.status, detail)
  }
  return (json as ApiResponse<T>).data
}

export const api = {
  // Сделки
  listDeals: () => request<Deal[]>('/deals?limit=500'),
  getDeal: (trackCode: string) => request<Deal>(`/deals/${encodeURIComponent(trackCode)}`),
  createDeal: (payload: DealCreate, apiKey: string) =>
    request<Deal>('/deals', { method: 'POST', body: payload, apiKey }),
  deleteDeal: (trackCode: string, apiKey: string) =>
    request<{ deleted: string }>(`/deals/${encodeURIComponent(trackCode)}`, {
      method: 'DELETE',
      apiKey,
    }),

  // Трекинг
  listTracking: (trackCode: string) =>
    request<TrackingPoint[]>(`/deals/${encodeURIComponent(trackCode)}/tracking`),
  addTracking: (trackCode: string, status: number, comment: string | null, apiKey: string) =>
    request<TrackingPoint>(`/deals/${encodeURIComponent(trackCode)}/tracking`, {
      method: 'POST',
      body: { status, comment },
      apiKey,
    }),

  // Блокчейн
  getChain: () => request<ChainDump>('/blockchain'),
  validateChain: () => request<ValidationReport>('/blockchain/validate'),
  verifyFiles: () => request<ValidationReport>('/blockchain/files/verify'),
  dealHistory: (dealId: string) =>
    request<StatusChange[]>(`/blockchain/deals/${encodeURIComponent(dealId)}/history`),

  // Node-to-node network API
  getNodeInfo: (apiKey: string) =>
    request<NetworkNodeInfo>('/network/info', { apiKey }),
  getPeers: (apiKey: string) =>
    request<PeerStatus[]>('/network/peers', { apiKey }),
  addPeer: (peerId: string, url: string, apiKey: string) =>
    request<Record<string, unknown>>('/network/peers', {
      method: 'POST',
      body: { peer_id: peerId, url },
      apiKey,
    }),
  syncPeerNow: (peerId: string, apiKey: string) =>
    request<SyncReport>(`/network/peers/${encodeURIComponent(peerId)}/sync`, {
      method: 'POST',
      apiKey,
    }),
  syncAllNow: (apiKey: string) =>
    request<SyncReport[]>('/network/sync', { method: 'POST', apiKey }),
  getPeerBlocks: (peerId: string, fromIndex: number, toIndex: number, apiKey: string) =>
    request<{ blocks: Block[] }>(
      `/network/peers/${encodeURIComponent(peerId)}/blocks?from_index=${fromIndex}&to_index=${toIndex}`,
      { apiKey },
    ),
  getPeerInfo: (peerId: string, apiKey: string) =>
    request<PeerStatus>(`/network/peers/${encodeURIComponent(peerId)}/info`, { apiKey }),
  getPeerBlock: (peerId: string, hash: string, apiKey: string) =>
    request<Block>(`/network/peers/${encodeURIComponent(peerId)}/blocks/${encodeURIComponent(hash)}`, { apiKey }),
  sendBlock: (peerId: string, hash: string, apiKey: string) =>
    request<BlockReceipt>(
      `/network/peers/${encodeURIComponent(peerId)}/blocks/${encodeURIComponent(hash)}/send`,
      { method: 'POST', apiKey },
    ),
  probeInvalidBlock: (peerId: string, apiKey: string) =>
    request<InvalidBlockEvidence>(`/network/peers/${encodeURIComponent(peerId)}/invalid-block-demo`, {
      method: 'POST',
      apiKey,
    }),
  // Проброс произвольного блока на peer (dev/demo) — для ручных негативных сценариев
  forwardBlock: (peerId: string, block: Block, apiKey: string) =>
    request<BlockReceipt>(`/network/peers/${encodeURIComponent(peerId)}/blocks/raw`, {
      method: 'POST',
      body: { block },
      apiKey,
    }),
  // Приём блока локальной нодой; без apiKey — проверка 401
  receiveBlock: (block: Block, apiKey?: string) =>
    request<BlockReceipt>('/network/blocks', {
      method: 'POST',
      body: { block },
      apiKey,
    }),
  addStatusChange: (dealId: string, status: number, apiKey: string) =>
    request<{ tx_hash: string; block_index: number }>('/blockchain/status', {
      method: 'POST',
      body: { deal_id: dealId, status },
      apiKey,
    }),

  // Консенсус
  getConsensusStatus: (apiKey: string) =>
    request<ConsensusStatus>('/network/consensus/status', { apiKey }),
  getConsensusRecords: (apiKey: string) =>
    request<{ records: ConsensusRecord[] }>('/network/consensus/records', { apiKey }),
  getConsensusProposals: (apiKey: string) =>
    request<{ proposals: ConsensusProposal[] }>('/network/consensus/proposals', { apiKey }),
  submitConsensusRecord: (dealId: string, status: number, apiKey: string) =>
    request<ConsensusRecordReceipt>('/network/consensus/records', {
      method: 'POST',
      body: { deal_id: dealId, status },
      apiKey,
    }),
  createConsensusProposal: (apiKey: string) =>
    request<{ proposal: ConsensusProposal; outcome: string }>('/network/consensus/proposals', {
      method: 'POST',
      apiKey,
    }),
  abortConsensusProposal: (proposalId: string, apiKey: string) =>
    request<ConsensusProposal>(`/network/consensus/proposals/${encodeURIComponent(proposalId)}/abort`, {
      method: 'POST',
      apiKey,
    }),

  // Блокчейн: учебная порча цепочки (доступно при APP_ENV=dev/demo)
  demoState: (apiKey: string) =>
    request<{ tampered: boolean }>('/blockchain/demo/state', { apiKey }),
  tamperBlock: (blockIndex: number, mutation: string, apiKey: string) =>
    request<{
      tampered: boolean
      mutation: string
      block_index: number
      report: ValidationReport
    }>('/blockchain/demo/tamper', {
      method: 'POST',
      body: { block_index: blockIndex, mutation },
      apiKey,
    }),
  restoreChain: (apiKey: string) =>
    request<{ tampered: boolean; report: ValidationReport }>(
      '/blockchain/demo/restore',
      { method: 'POST', apiKey },
    ),
}
