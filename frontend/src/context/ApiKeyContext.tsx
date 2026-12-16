
import { createContext, useContext, useMemo, type ReactNode } from 'react'

interface ApiKeyState {
  apiKey: string
}

const ApiKeyContext = createContext<ApiKeyState | null>(null)

export function ApiKeyProvider({ children }: { children: ReactNode }) {
  const value = useMemo(() => ({ apiKey: 'change-me' }), [])

  return (
    <ApiKeyContext.Provider value={value}>
      {children}
    </ApiKeyContext.Provider>
  )
}

export function useApiKey(): ApiKeyState {
  const ctx = useContext(ApiKeyContext)
  if (!ctx) throw new Error('useApiKey должен использоваться внутри ApiKeyProvider')
  return ctx
}
