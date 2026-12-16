export interface ApiResponse<T> {
  success: boolean
  data: T
}

export interface Deal {
  id: string
  track_code: string
  title: string
  supplier: string
  buyer: string
  status: number
  created_at: string
}

export interface DealCreate {
  track_code: string
  title: string
  supplier: string
  buyer: string
}

export interface TrackingPoint {
  id: string
  deal_id: string
  status: number
  comment: string | null
  tx_hash: string | null
  block_index: number | null
  created_at: string
}

export interface StatusChange {
  deal_id: string
  status: number
  timestamp: number
  file_path: string | null
  file_hash: string | null
  content_hash: string
}

export interface Block {
  index: number
  timestamp: number
  previous_hash: string
  hash: string
  transactions: StatusChange[]
}

export interface ChainDump {
  chain: Block[]
}

export interface ChainError {
  type: string
  message: string
  block_index: number | null
  tx_index: number | null
  expected: string | null
  actual: string | null
}

export interface ValidationReport {
  valid: boolean
  first_break?: ChainError | null
  errors: ChainError[]
}

export interface NetworkNodeInfo {
  node_id: string
  network_id: string
  genesis_hash: string | null
  block_count: number
  height: number
  head_hash: string | null
  valid: boolean
}

export interface PeerStatus {
  peer_id: string
  url?: string
  reachable: boolean
  compatible: boolean
  node: NetworkNodeInfo | null
  sync_state?: string
  first_missing_index?: number | null
  last_sync_at?: number | null
  last_error?: string | null
  error: string | { code: string; message: string; details?: unknown } | null
}

export interface SyncReport {
  peer_id: string
  state: string
  local_height: number
  remote_height: number | null
  common_ancestor_index: number | null
  first_missing_index: number | null
  blocks_received: number
  blocks_sent: number
  duplicates_skipped: number
  errors: string[]
}

export interface BlockReceipt {
  accepted: boolean
  node_id: string
  index: number
  hash: string
  block_count: number
  head_hash: string
  validation: ValidationReport
}

export interface ConsensusVote {
  node_id: string
  proposal_id: string
  decision: 'accept' | 'reject'
  reason: string
  at: number
}

export interface ConsensusProposal {
  proposal_id: string
  index: number
  block_hash: string
  status: string
  created_at: number | null
  expires_at: number | null
  votes: Record<string, ConsensusVote>
  quorum: number | null
  record_ids: string[]
  error: string | null
  commit: { committed_at?: number; committed_by?: string; block_count?: number; head_hash?: string; notify_errors?: Record<string, string> } | null
}

export interface ConsensusStatus {
  node_id: string
  leader_id: string
  is_leader: boolean
  quorum: number
  quorum_configured: number
  total_nodes: number
  vote_timeout_seconds: number
  pending_records: number
  active_proposal: ConsensusProposal | null
  proposals_count: number
  chain_height: number
}

export interface ConsensusRecord extends StatusChange {
  record_id: string
  received_at: number
}

export interface ConsensusRecordReceipt {
  accepted: boolean
  record_id: string
  node_id: string
  forwarded: boolean
  forwarded_to?: string
  proposal?: { proposal: ConsensusProposal; outcome: string }
  proposal_error?: { code: string; message: string } | null
  leader_receipt?: Record<string, unknown>
}

export interface InvalidBlockEvidence {
  accepted: boolean
  peer_id: string
  rejected_hash: string
  error: {
    code: string
    message: string
    errors?: ChainError[]
  }
  receiver_before: NetworkNodeInfo
  receiver_after: NetworkNodeInfo
  receiver_unchanged: boolean
}
