import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'

export function ManualReviewPage() {
  const query = useQuery({
    queryKey: ['manual-review-page'],
    queryFn: () => api.manualReview(1),
  })
  const items = query.data?.items ?? []

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Revisão manual</h1>
          <p>Documentos que requerem análise humana</p>
        </div>
      </div>
      <div className="panel table-wrap">
        <table>
          <thead>
            <tr>
              <th>Ficheiro</th>
              <th>Estado</th>
              <th>Referência</th>
              <th>Recebido</th>
            </tr>
          </thead>
          <tbody>
            {items.map((d) => (
              <tr key={d.id}>
                <td><Link to={`/documents/${d.id}`}>{d.original_filename}</Link></td>
                <td><StatusBadge status={d.status} /></td>
                <td className="mono">{d.expected_reference ?? d.external_reference ?? '—'}</td>
                <td>{new Date(d.created_at).toLocaleString()}</td>
              </tr>
            ))}
            {!items.length && (
              <tr>
                <td colSpan={4} className="muted">Fila de revisão vazia.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  )
}
