import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'

export function DashboardPage() {
  const docs = useQuery({
    queryKey: ['documents', 'dashboard'],
    queryFn: () => api.listDocuments({ page: 1, page_size: 8 }),
  })
  const review = useQuery({
    queryKey: ['manual-review'],
    queryFn: () => api.manualReview(1),
  })

  const items = docs.data?.items ?? []
  const total = docs.data?.total ?? 0
  const reviewTotal = review.data?.total ?? 0
  const completed = items.filter((d) => d.status === 'COMPLETED').length
  const failed = items.filter((d) => d.status === 'FAILED').length
  const pending = items.filter((d) =>
    ['RECEIVED', 'QUEUED', 'PROCESSING'].includes(d.status),
  ).length

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Dashboard</h1>
          <p>Visão operacional dos comprovativos recebidos</p>
        </div>
      </div>

      <div className="grid-stats">
        <div className="stat">
          <div className="label">Documentos</div>
          <div className="value">{total}</div>
        </div>
        <div className="stat">
          <div className="label">Em fila / processo</div>
          <div className="value">{pending}</div>
        </div>
        <div className="stat">
          <div className="label">Revisão manual</div>
          <div className="value">{reviewTotal}</div>
        </div>
        <div className="stat">
          <div className="label">Concluídos / falhas*</div>
          <div className="value">
            {completed}/{failed}
          </div>
        </div>
      </div>
      <p className="muted" style={{ marginTop: '-0.75rem', marginBottom: '1.25rem', fontSize: '0.8rem' }}>
        * Contagens de estado baseadas na página recente carregada.
      </p>

      <div className="panel">
        <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
          Documentos recentes
        </h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Ficheiro</th>
                <th>Estado</th>
                <th>Referência</th>
                <th>Criado</th>
              </tr>
            </thead>
            <tbody>
              {items.map((d) => (
                <tr key={d.id}>
                  <td>
                    <Link to={`/documents/${d.id}`}>{d.original_filename}</Link>
                  </td>
                  <td>
                    <StatusBadge status={d.status} />
                  </td>
                  <td className="mono">{d.expected_reference ?? d.external_reference ?? '—'}</td>
                  <td>{new Date(d.created_at).toLocaleString()}</td>
                </tr>
              ))}
              {!items.length && (
                <tr>
                  <td colSpan={4} className="muted">
                    Ainda não existem documentos.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </>
  )
}
