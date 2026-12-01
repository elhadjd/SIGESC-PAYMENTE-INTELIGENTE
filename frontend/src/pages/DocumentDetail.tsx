import { useQuery } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'
import { useAuth } from '../auth'

export function DocumentDetailPage() {
  const { id } = useParams()
  const { token } = useAuth()
  const doc = useQuery({
    queryKey: ['document', id],
    queryFn: () => api.getDocument(id!),
    enabled: !!id,
  })

  const analysis = useQuery({
    queryKey: ['analysis', doc.data?.latest_analysis_id],
    queryFn: () => api.getAnalysis(doc.data!.latest_analysis_id!),
    enabled: !!doc.data?.latest_analysis_id,
  })

  if (doc.isLoading) return <p className="muted">A carregar…</p>
  if (doc.isError || !doc.data) return <div className="error-banner">Documento não encontrado</div>

  const d = doc.data
  const fileUrl = api.documentFileUrl(d.id)

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Documento</h1>
          <p className="mono">{d.id}</p>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem' }}>
          <a
            className="btn secondary"
            href={fileUrl}
            target="_blank"
            rel="noreferrer"
            onClick={(e) => {
              e.preventDefault()
              fetch(fileUrl, { headers: { Authorization: `Bearer ${token}` } })
                .then((r) => r.blob())
                .then((blob) => {
                  const url = URL.createObjectURL(blob)
                  window.open(url, '_blank')
                })
            }}
          >
            Abrir ficheiro
          </a>
          {d.latest_analysis_id && (
            <Link className="btn" to={`/analyses/${d.latest_analysis_id}`}>
              Ver análise
            </Link>
          )}
        </div>
      </div>

      <div className="detail-grid">
        <div className="panel">
          <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>Metadados</h2>
          <dl className="kv">
            <dt>Ficheiro</dt>
            <dd>{d.original_filename}</dd>
            <dt>Estado</dt>
            <dd><StatusBadge status={d.status} /></dd>
            <dt>MIME</dt>
            <dd>{d.mime_type}</dd>
            <dt>Tamanho</dt>
            <dd>{(d.size_bytes / 1024).toFixed(1)} KB</dd>
            <dt>Páginas</dt>
            <dd>{d.page_count ?? '—'}</dd>
            <dt>SHA-256</dt>
            <dd className="mono">{d.sha256}</dd>
            <dt>Referência ext.</dt>
            <dd>{d.external_reference ?? '—'}</dd>
            <dt>Erro</dt>
            <dd>{d.error_message ?? '—'}</dd>
          </dl>
        </div>

        <div className="panel">
          <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
            Cobrança esperada
          </h2>
          <dl className="kv">
            <dt>Valor</dt>
            <dd>{d.expected_amount ?? '—'} {d.expected_currency ?? ''}</dd>
            <dt>Beneficiário</dt>
            <dd>{d.expected_beneficiary ?? '—'}</dd>
            <dt>Conta</dt>
            <dd className="mono">{d.expected_account ?? '—'}</dd>
            <dt>Referência</dt>
            <dd className="mono">{d.expected_reference ?? '—'}</dd>
            <dt>Data</dt>
            <dd>{d.expected_date ?? '—'}</dd>
          </dl>
        </div>
      </div>

      {analysis.data && (
        <div className="panel" style={{ marginTop: '1rem' }}>
          <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
            Resumo da análise
          </h2>
          <div className="grid-stats" style={{ marginBottom: 0 }}>
            <div className="stat">
              <div className="label">Qualidade</div>
              <div className="value">{((analysis.data.document_quality_score ?? 0) * 100).toFixed(0)}%</div>
              <div className="score-bar">
                <span style={{ width: `${(analysis.data.document_quality_score ?? 0) * 100}%` }} />
              </div>
            </div>
            <div className="stat">
              <div className="label">Risco fraude</div>
              <div className="value">{((analysis.data.fraud_risk_score ?? 0) * 100).toFixed(0)}%</div>
              <div className="score-bar risk">
                <span style={{ width: `${(analysis.data.fraud_risk_score ?? 0) * 100}%` }} />
              </div>
            </div>
            <div className="stat">
              <div className="label">Verificação financeira</div>
              <div className="value" style={{ fontSize: '1.1rem' }}>
                <StatusBadge status={analysis.data.financial_verification_status} />
              </div>
              <p className="muted" style={{ fontSize: '0.75rem', margin: '0.4rem 0 0' }}>
                Confirmação requer fonte financeira autorizada
              </p>
            </div>
            <div className="stat">
              <div className="label">Processamento</div>
              <div className="value" style={{ fontSize: '1.1rem' }}>
                <StatusBadge status={analysis.data.processing_status} />
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
