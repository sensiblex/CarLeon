
import { NavLink, Outlet } from 'react-router-dom'
import { NODES, useNode } from '../context/NodeContext'

const links = [
  { to: '/', label: 'Отследить', end: true },
  { to: '/deals', label: 'Сделки', end: false },
  { to: '/blockchain', label: 'Блокчейн', end: false },
  { to: '/network', label: 'Сеть нод', end: false },
]

function NodeControl() {
  const { node, setNode } = useNode()
  return (
    <label className="flex items-center gap-2 text-sm text-slate-600">
      <span className="hidden sm:inline">Нода:</span>
      <select
        className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm outline-none transition focus:border-brand-500"
        value={node.id}
        onChange={(e) => setNode(e.target.value)}
      >
        {NODES.map((n) => (
          <option key={n.id} value={n.id}>
            {n.label}
          </option>
        ))}
      </select>
    </label>
  )
}

export function Layout() {
  return (
    <div className="flex min-h-screen flex-col">
      <header className="sticky top-0 z-20 border-b border-slate-200 bg-white/90 backdrop-blur">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="flex flex-wrap items-center gap-3 sm:gap-8">
            <NavLink to="/" className="text-lg font-bold tracking-tight text-slate-900">
              Car<span className="text-brand-500">Leon</span>
            </NavLink>
            <nav className="flex flex-wrap gap-1">
              {links.map((l) => (
                <NavLink
                  key={l.to}
                  to={l.to}
                  end={l.end}
                  className={({ isActive }) =>
                    `rounded-lg px-3 py-1.5 text-sm font-medium transition ${
                      isActive ? 'bg-brand-50 text-brand-700' : 'text-slate-600 hover:bg-slate-100'
                    }`
                  }
                >
                  {l.label}
                </NavLink>
              ))}
            </nav>
          </div>
          <div className="flex items-center gap-3">
            <NodeControl />
          </div>
        </div>
      </header>

      <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-8">
        <Outlet />
      </main>

    </div>
  )
}
