const STATUS_CLASS: Record<string, string> = {
  PENDING: 'pending',
  CONFIRMED: 'confirmed',
  REJECTED: 'rejected',
  MANUAL_REVIEW: 'review',
  RECEIVED: 'received',
  QUEUED: 'queued',
  PROCESSING: 'processing',
  COMPLETED: 'completed',
  FAILED: 'failed',
  MATCHED: 'completed',
  MISMATCH: 'rejected',
  INCONCLUSIVE: 'review',
  PASS: 'pass',
  FAIL: 'fail',
  WARN: 'warn',
  SKIP: 'skip',
  ACTIVE: 'completed',
  REVOKED: 'rejected',
  ROTATED: 'warn',
}

export function StatusBadge({ status }: { status: string }) {
  const cls = STATUS_CLASS[status] ?? 'pending'
  return <span className={`badge ${cls}`}>{status}</span>
}
