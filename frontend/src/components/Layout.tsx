import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../auth'

const links = [
  { to: '/', label: 'Dashboard', end: true },
  { to: '/documents', label: 'Documentos' },
  { to: '/manual-review', label: 'Revisão manual' },
  { to: '/applications', label: 'Aplicações' },
  { to: '/settings', label: 'Configurações' },
]

export function Layout() {
  const { user, logout } = useAuth()
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">
            ZYVO <span>ZPI</span>
          </div>
          <div className="brand-sub">Payment Intelligence</div>
        </div>
        <nav className="nav">
          {links.map((l) => (
            <NavLink key={l.to} to={l.to} end={l.end} className={({ isActive }) => (isActive ? 'active' : '')}>
              {l.label}
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div>{user?.full_name}</div>
          <div className="muted">{user?.email}</div>
          <button className="btn secondary" style={{ marginTop: '0.75rem', width: '100%' }} onClick={logout}>
            Terminar sessão
          </button>
        </div>
      </aside>
      <main className="main">
        <Outlet />
      </main>
    </div>
  )
}
