import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'

export function SettingsPage() {
  const settings = useQuery({ queryKey: ['settings'], queryFn: api.settings })

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Configurações</h1>
          <p>Parâmetros da plataforma (somente leitura nesta fase)</p>
        </div>
      </div>
      <div className="panel">
        {settings.isLoading && <p className="muted">A carregar…</p>}
        {settings.data && (
          <dl className="kv">
            <dt>Aplicação</dt>
            <dd>{settings.data.app_name}</dd>
            <dt>OCR</dt>
            <dd>{settings.data.ocr_engine}</dd>
            <dt>Upload máx.</dt>
            <dd>{(settings.data.max_upload_bytes / (1024 * 1024)).toFixed(1)} MB</dd>
            <dt>Páginas PDF máx.</dt>
            <dd>{settings.data.max_pdf_pages}</dd>
            <dt>Extensões</dt>
            <dd>{settings.data.allowed_extensions.join(', ')}</dd>
            <dt>Rate limit</dt>
            <dd>{settings.data.rate_limit_per_minute} / min</dd>
            <dt>Confirmação financeira</dt>
            <dd>{settings.data.extras.financial_confirmation}</dd>
          </dl>
        )}
      </div>
    </>
  )
}
