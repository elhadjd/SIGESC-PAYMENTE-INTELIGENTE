import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type CredentialCreated } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'

export function ApplicationsPage() {
  const qc = useQueryClient()
  const apps = useQuery({ queryKey: ['applications'], queryFn: api.listApplications })
  const [selected, setSelected] = useState<string | null>(null)
  const [newKey, setNewKey] = useState<CredentialCreated | null>(null)
  const [form, setForm] = useState({ name: '', slug: '', description: '' })

  const createApp = useMutation({
    mutationFn: () => api.createApplication(form),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['applications'] })
      setForm({ name: '', slug: '', description: '' })
    },
  })

  const creds = useQuery({
    queryKey: ['credentials', selected],
    queryFn: () => api.listCredentials(selected!),
    enabled: !!selected,
  })

  const createCred = useMutation({
    mutationFn: () => api.createCredential(selected!, 'default'),
    onSuccess: (data) => {
      setNewKey(data)
      qc.invalidateQueries({ queryKey: ['credentials', selected] })
    },
  })

  function onCreate(e: FormEvent) {
    e.preventDefault()
    createApp.mutate()
  }

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Aplicações</h1>
          <p>Aplicações consumidoras e credenciais de API</p>
        </div>
      </div>

      <div className="detail-grid">
        <div className="panel">
          <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
            Registar aplicação
          </h2>
          <form className="form-stack" onSubmit={onCreate}>
            <label>
              Nome
              <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
            </label>
            <label>
              Slug
              <input
                value={form.slug}
                onChange={(e) => setForm({ ...form, slug: e.target.value.toLowerCase() })}
                pattern="[a-z0-9-]+"
                required
              />
            </label>
            <label>
              Descrição
              <input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </label>
            <button className="btn" type="submit" disabled={createApp.isPending}>
              Criar
            </button>
          </form>
        </div>

        <div className="panel">
          <h2 style={{ marginTop: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
            Lista
          </h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Nome</th>
                  <th>Slug</th>
                  <th>Estado</th>
                </tr>
              </thead>
              <tbody>
                {(apps.data ?? []).map((a) => (
                  <tr
                    key={a.id}
                    style={{ cursor: 'pointer', background: selected === a.id ? 'var(--bg-soft)' : undefined }}
                    onClick={() => { setSelected(a.id); setNewKey(null) }}
                  >
                    <td>{a.name}</td>
                    <td className="mono">{a.slug}</td>
                    <td><StatusBadge status={a.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {selected && (
        <div className="panel" style={{ marginTop: '1rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <h2 style={{ margin: 0, fontFamily: 'var(--font-display)', fontWeight: 400 }}>
              Credenciais
            </h2>
            <button className="btn" onClick={() => createCred.mutate()}>
              Gerar chave
            </button>
          </div>
          {newKey && (
            <div className="error-banner" style={{ background: 'rgba(45,212,168,0.12)', borderColor: 'rgba(45,212,168,0.35)', color: 'var(--accent)', marginTop: '1rem' }}>
              Guarde esta chave agora — não será mostrada novamente:
              <div className="mono" style={{ marginTop: '0.5rem', wordBreak: 'break-all' }}>{newKey.api_key}</div>
            </div>
          )}
          <div className="table-wrap" style={{ marginTop: '1rem' }}>
            <table>
              <thead>
                <tr>
                  <th>Nome</th>
                  <th>Prefixo</th>
                  <th>Estado</th>
                  <th>Ações</th>
                </tr>
              </thead>
              <tbody>
                {(creds.data ?? []).map((c) => (
                  <tr key={c.id}>
                    <td>{c.name}</td>
                    <td className="mono">{c.key_prefix}…</td>
                    <td><StatusBadge status={c.status} /></td>
                    <td style={{ display: 'flex', gap: '0.4rem' }}>
                      {c.status === 'ACTIVE' && (
                        <>
                          <button
                            className="btn secondary"
                            onClick={async () => {
                              const rotated = await api.rotateCredential(selected, c.id)
                              setNewKey(rotated)
                              qc.invalidateQueries({ queryKey: ['credentials', selected] })
                            }}
                          >
                            Rodar
                          </button>
                          <button
                            className="btn danger"
                            onClick={async () => {
                              await api.revokeCredential(selected, c.id)
                              qc.invalidateQueries({ queryKey: ['credentials', selected] })
                            }}
                          >
                            Revogar
                          </button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  )
}
