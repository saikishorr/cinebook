import { useCallback, useEffect, useState } from 'react'
import { adminEmailConfig, adminEmails, adminResendEmail, adminRetryEmail, adminSendTestEmail, adminTestEmailConnection } from '../../api'
import ErrorState from '../../components/ErrorState'
import Toast from '../../components/Toast'
import { shortDateTime, useToast } from './ui'

const STATUSES = ['PENDING', 'SENDING', 'SENT', 'FAILED']
const PILL = { PENDING: 'pending', SENDING: 'pending', SENT: 'confirmed', FAILED: 'failed' }
const KINDS = ['BOOKING_CONFIRMED', 'PAYMENT_RECEIPT', 'BOOKING_CANCELLED', 'SHOW_CHANGED', 'REFUND_STATUS', 'SHOW_REMINDER',
  'WELCOME', 'VERIFY_EMAIL', 'PASSWORD_RESET', 'ADMIN_ALERT', 'TEST']
const label = kind => kind.toLowerCase().replace(/_/g, ' ')

// Email delivery: what was queued, sent and failed; connection test, test email, retry and resend.
// SENT means the mail server accepted the email; it cannot confirm the email reached the inbox.
export default function Emails({ onSignOut }) {
  const [page, setPage] = useState(null)
  const [config, setConfig] = useState(null)
  const [error, setError] = useState('')
  const [filters, setFilters] = useState({ status: '', kind: '', q: '' })
  const [testTo, setTestTo] = useState('')
  const [busy, setBusy] = useState('')
  const [toast, setToast] = useToast()

  const fail = useCallback(requestError => {
    if (requestError.status === 401) onSignOut()
    else setError(requestError.message)
  }, [onSignOut])

  const load = useCallback(() => {
    adminEmails({ ...filters, limit: 50 }).then(setPage).catch(fail)
  }, [filters, fail])

  useEffect(() => { load() }, [load])
  useEffect(() => { adminEmailConfig().then(setConfig).catch(fail) }, [fail])

  async function run(name, action, message) {
    setBusy(name)
    try {
      const result = await action()
      setToast(typeof message === 'function' ? message(result) : message)
      load()
    } catch (requestError) {
      setToast(requestError.message)
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="admin-section">
      <div className="section-heading admin-head">
        <div><span className="eyebrow">NOTIFICATIONS</span><h1 className="admin-title">Email delivery</h1></div>
        <button type="button" className="button" onClick={load}>Refresh</button>
      </div>

      {config && (
        <section className="panel admin-card email-config">
          <h2>Mail service <span className={`status-pill ${config.mode === 'live' ? 'confirmed' : 'pending'}`}>{config.mode === 'live' ? 'LIVE' : 'DEMO'}</span></h2>
          <dl>
            <dt>Provider</dt><dd>{config.provider}{config.host ? ` · ${config.host}:${config.port} · ${config.security}` : ''}</dd>
            {config.username && (<><dt>Account</dt><dd>{config.username} · password {config.password_set ? 'set' : 'NOT set'}</dd></>)}
            <dt>Sender</dt><dd>{config.sender}</dd>
            {config.redirect_to && (<><dt>Demo redirect</dt><dd>every email goes to {config.redirect_to}</dd></>)}
            <dt>Retries</dt><dd>up to {config.max_attempts} attempts · reminders {config.reminder_hours_before} h before the show</dd>
          </dl>
          <p className="muted">{config.note}</p>
          <div className="admin-filters">
            <button type="button" className="button" disabled={busy === 'conn'}
                    onClick={() => run('conn', adminTestEmailConnection, result => `${result.ok ? 'Connected' : 'Failed'}: ${result.message}`)}>
              {busy === 'conn' ? 'Testing…' : 'Test connection'}
            </button>
            <input type="email" value={testTo} onChange={event => setTestTo(event.target.value)} placeholder="Send a test email to…" aria-label="Test email address" />
            <button type="button" className="button primary" disabled={!testTo.includes('@') || busy === 'test'}
                    onClick={() => run('test', () => adminSendTestEmail(testTo), result => result.status === 'SENT'
                      ? 'Test email accepted by the mail server. Check the inbox (and spam).' : `Not sent: ${result.last_error || result.status}`)}>
              {busy === 'test' ? 'Sending…' : 'Send test email'}
            </button>
          </div>
        </section>
      )}

      {page && (
        <div className="kpi-row email-counts">
          {STATUSES.map(status => (
            <button type="button" key={status} className={`panel kpi ${filters.status === status ? 'active' : ''}`}
                    onClick={() => setFilters({ ...filters, status: filters.status === status ? '' : status })}>
              <small>{status}</small><strong>{page.counts[status]}</strong>
            </button>
          ))}
        </div>
      )}

      <div className="admin-filters">
        <select value={filters.kind} onChange={event => setFilters({ ...filters, kind: event.target.value })} aria-label="Email type">
          <option value="">All types</option>
          {KINDS.map(kind => <option key={kind} value={kind}>{label(kind)}</option>)}
        </select>
        <input value={filters.q} onChange={event => setFilters({ ...filters, q: event.target.value })} placeholder="Booking ref or address" aria-label="Search emails" />
      </div>

      {error ? <ErrorState message={error} /> : !page ? <p className="muted">Loading emails…</p> : (
        <div className="table-wrap">
          <table className="admin-table">
            <thead><tr><th>#</th><th>Type</th><th>To</th><th>Subject</th><th>Status</th><th>Tries</th><th>Created</th><th /></tr></thead>
            <tbody>
              {page.items.length === 0 && <tr><td colSpan={8} className="muted">No emails match.</td></tr>}
              {page.items.map(item => (
                <tr key={item.id}>
                  <td>{item.id}{item.resend_of ? <small>copy of #{item.resend_of}</small> : null}</td>
                  <td>{label(item.kind)}{item.booking_ref && <small>{item.booking_ref}</small>}</td>
                  <td>{item.to}</td>
                  <td>{item.subject}{item.last_error && <small className="danger-text" title={item.last_error}>{item.last_error.slice(0, 90)}</small>}</td>
                  <td>
                    <span className={`status-pill ${PILL[item.status]}`}>{item.status}</span>
                    {item.status === 'SENT' && <small title="The mail server accepted it; inbox delivery is not confirmed by SMTP">accepted {shortDateTime(item.sent_at)}</small>}
                    {item.status === 'PENDING' && item.next_attempt_at && <small>next try {shortDateTime(item.next_attempt_at)}</small>}
                  </td>
                  <td>{item.attempts}</td>
                  <td>{shortDateTime(item.created_at)}</td>
                  <td className="row-actions">
                    {(item.status === 'FAILED' || item.status === 'PENDING') && (
                      <button type="button" className="link-button" disabled={busy === `r${item.id}`}
                              onClick={() => run(`r${item.id}`, () => adminRetryEmail(item.id), result => `Email #${item.id}: ${result.status}`)}>Retry now</button>
                    )}
                    {item.can_resend && (
                      <button type="button" className="link-button" disabled={busy === `s${item.id}`}
                              onClick={() => run(`s${item.id}`, () => adminResendEmail(item.id), result => `Copy #${result.id}: ${result.status}`)}>Resend</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Toast message={toast} />
    </div>
  )
}
