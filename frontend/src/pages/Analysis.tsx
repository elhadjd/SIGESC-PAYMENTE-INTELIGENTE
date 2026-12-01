import { useQuery } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'

export function AnalysisPage() {
  const { id } = useParams()
  const query = useQuery({
    queryKey: ['analysis', id],
    queryFn: () => api.getAnalysis(id!),
    enabled: !!id,
  })

  if (query.isLoading) return <p className="muted">A carregar…</p>
  if (query.isError || !query.data) return <div className="error-banner">Análise não encontrada</div>

  const a = query.data

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Resultados da análise</h1>
          <p className="mono">{a.id}</p>
        </div>
        <Link className="btn secondary" to={`/documents/${a.document_id}`}>
          Voltar ao documento
        </Link>
      </div>

      <div className="grid-stats">
        <div className="stat">
          <div className="label">document_quality_score</div>
          <div className="value">{a.document_quality_score ?? '—'}</div>
        </div>
        <div className="stat">
          <div className="label">fraud_risk_score</div>
          <div className="value">{a.fraud_risk_score ?? '—'}</div>
        </div>
        <div className="stat">
          <div className="label">financial_verification_status</div>
          <div className="value" style={{ fontSize: '1rem' }}>
            <StatusBadge status={a.financial_verification_status} />
          </div>
        </div>
        <div className="stat">
          <div className="label">processing_status</div>
          <div className="value" style={{ fontSize: '1rem' }}>
            <StatusBadge status={a.processing_status} />
          </div>
        </div>
      </div>

      <div className="detail-grid">
        <div className="panel">
          <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
            Campos extraídos
          </h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Campo</th>
                  <th>Valor</th>
                  <th>Confiança</th>
                  <th>Pág.</th>
                </tr>
              </thead>
              <tbody>
                {a.extracted_fields.map((f, i) => (
                  <tr key={`${f.field_name}-${i}`}>
                    <td>{f.field_name}</td>
                    <td>{f.field_value ?? '—'}</td>
                    <td>{f.confidence != null ? `${(f.confidence * 100).toFixed(0)}%` : '—'}</td>
                    <td>{f.page_number ?? '—'}</td>
                  </tr>
                ))}
                {!a.extracted_fields.length && (
                  <tr><td colSpan={4} className="muted">Sem campos extraídos</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="panel">
          <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
            Verificações
          </h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Check</th>
                  <th>Resultado</th>
                  <th>Mensagem</th>
                </tr>
              </thead>
              <tbody>
                {a.verification_checks.map((c, i) => (
                  <tr key={`${c.check_name}-${i}`}>
                    <td>{c.check_name}</td>
                    <td><StatusBadge status={c.result} /></td>
                    <td>{c.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="panel" style={{ marginTop: '1rem' }}>
        <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
          Alertas antifraude
        </h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Código</th>
                <th>Severidade</th>
                <th>Mensagem</th>
                <th>Contribuição</th>
              </tr>
            </thead>
            <tbody>
              {a.fraud_alerts.map((al, i) => (
                <tr key={`${al.alert_code}-${i}`}>
                  <td className="mono">{al.alert_code}</td>
                  <td><StatusBadge status={al.severity === 'HIGH' || al.severity === 'CRITICAL' ? 'FAIL' : 'WARN'} /></td>
                  <td>{al.message}</td>
                  <td>{al.score_contribution}</td>
                </tr>
              ))}
              {!a.fraud_alerts.length && (
                <tr><td colSpan={4} className="muted">Sem alertas</td></tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="muted" style={{ marginBottom: 0, marginTop: '1rem', fontSize: '0.85rem' }}>
          Indicadores de risco são explicáveis e não constituem classificação definitiva de fraude
          apenas por diferenças visuais ou metadados. A confirmação financeira permanece PENDING
          até existir fonte financeira autorizada.
        </p>
      </div>
    </>
  )
}
