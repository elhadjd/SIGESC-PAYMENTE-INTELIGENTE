import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { AuthProvider, useAuth } from './auth'
import { Layout } from './components/Layout'
import { AnalysisPage } from './pages/Analysis'
import { ApplicationsPage } from './pages/Applications'
import { DashboardPage } from './pages/Dashboard'
import { DocumentDetailPage } from './pages/DocumentDetail'
import { DocumentsPage } from './pages/Documents'
import { LoginPage } from './pages/Login'
import { ManualReviewPage } from './pages/ManualReview'
import { SettingsPage } from './pages/Settings'

const qc = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
})

function Protected({ children }: { children: React.ReactNode }) {
  const { token, loading } = useAuth()
  if (loading) return <div className="login-page muted">A carregar sessão…</div>
  if (!token) return <Navigate to="/login" replace />
  return children
}

export default function App() {
  return (
    <QueryClientProvider client={qc}>
      <AuthProvider>
        <BrowserRouter>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route
              path="/"
              element={
                <Protected>
                  <Layout />
                </Protected>
              }
            >
              <Route index element={<DashboardPage />} />
              <Route path="documents" element={<DocumentsPage />} />
              <Route path="documents/:id" element={<DocumentDetailPage />} />
              <Route path="analyses/:id" element={<AnalysisPage />} />
              <Route path="manual-review" element={<ManualReviewPage />} />
              <Route path="applications" element={<ApplicationsPage />} />
              <Route path="settings" element={<SettingsPage />} />
            </Route>
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </BrowserRouter>
      </AuthProvider>
    </QueryClientProvider>
  )
}
