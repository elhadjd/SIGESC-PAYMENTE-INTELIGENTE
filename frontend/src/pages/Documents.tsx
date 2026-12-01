import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'

const STATUSES = ['', 'RECEIVED', 'QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED', 'MANUAL_REVIEW']

export function DocumentsPage() {
  const [status, setStatus] = useState('')
  const [reference, setReference] = useState('')
  const [page, setPage] = useState(1)

  const query = useQuery({
    queryKey: ['documents', status, reference, page],
    queryFn: () =>
      api.listDocuments({
        status: status || undefined,
        reference: reference || undefined,
        page,
        page_size: 20,
      }),
  })

  const items = query.data?.items ?? []
  const total = query.data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / 20))

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Documentos</h1>
          <p>Comprovativos recebidos pelas aplicações consumidoras</p>
        </div>
      </div>

      <div className="toolbar">
        <select value={status} onChange={(e) => { setStatus(e.target.value); setPage(1) }}>
          <option value="">Todos os estados</option>
          {STATUSES.filter(Boolean).map((s) => (
            <option key={s} value={s}>{s}</option>
          ))}
        </select>
        <input
          placeholder="Pesquisar referência…"
          value={reference}
          onChange={(e) => setReference(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && setPage(1)}
        />
        <button className="btn secondary" onClick={() => setPage(1)}>
          Filtrar
        </button>
      </div>

      <div className="panel table-wrap">
        <table>
          <thead>
            <tr>
              <th>Ficheiro</th>
              <th>Estado</th>
              <th>SHA-256</th>
              <th>Referência</th>
              <th>Recebido</th>
            </tr>
          </thead>
          <tbody>
            {items.map((d) => (
              <tr key={d.id}>
                <td>
                  <Link to={`/documents/${d.id}`}>{d.original_filename}</Link>
                </td>
                <td><StatusBadge status={d.status} /></td>
                <td className="mono">{d.sha256.slice(0, 12)}…</td>
                <td className="mono">{d.expected_reference ?? d.external_reference ?? '—'}</td>
                <td>{new Date(d.created_at).toLocaleString()}</td>
              </tr>
            ))}
            {!items.length && (
              <tr>
                <td colSpan={5} className="muted">Nenhum documento encontrado.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="toolbar" style={{ marginTop: '1rem' }}>
        <button className="btn secondary" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
          Anterior
        </button>
        <span className="muted">
          Página {page} / {pages} · {total} registos
        </span>
        <button className="btn secondary" disabled={page >= pages} onClick={() => setPage((p) => p + 1)}>
          Seguinte
        </button>
      </div>
    </>
  )
}
