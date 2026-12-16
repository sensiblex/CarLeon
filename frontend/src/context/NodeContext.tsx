import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react'
import { setApiNode } from '../services/api'

const STORAGE_KEY = 'carleon.node'

export interface NodeTarget {
  id: string
  label: string
  // '' — тот же origin, что и UI (nginx/ vite-прокси на node-a)
  origin: string
}

export const NODES: NodeTarget[] = [
  { id: 'node-a', label: 'Node A · :8000', origin: '' },
  { id: 'node-b', label: 'Node B · :8001', origin: 'http://localhost:8001' },
  { id: 'node-c', label: 'Node C · :8002', origin: 'http://localhost:8002' },
]

interface NodeState {
  node: NodeTarget
  setNode: (id: string) => void
}

const NodeContext = createContext<NodeState | null>(null)

function readStored(): NodeTarget {
  try {
    const id = localStorage.getItem(STORAGE_KEY)
    return NODES.find((n) => n.id === id) ?? NODES[0]
  } catch {
    return NODES[0]
  }
}

export function NodeProvider({ children }: { children: ReactNode }) {
  const [node, setNodeState] = useState(() => {
    const initial = readStored()
    setApiNode(initial.origin)
    return initial
  })

  const setNode = useCallback((id: string) => {
    const target = NODES.find((n) => n.id === id)
    if (!target) return
    setApiNode(target.origin)
    try {
      localStorage.setItem(STORAGE_KEY, target.id)
    } catch {
      /* ignore */
    }
    setNodeState(target)
    // Все страницы читают данные при монтировании — проще перезагрузить
    window.location.reload()
  }, [])

  const value = useMemo(() => ({ node, setNode }), [node, setNode])
  return <NodeContext.Provider value={value}>{children}</NodeContext.Provider>
}

export function useNode(): NodeState {
  const ctx = useContext(NodeContext)
  if (!ctx) throw new Error('useNode должен использоваться внутри NodeProvider')
  return ctx
}
