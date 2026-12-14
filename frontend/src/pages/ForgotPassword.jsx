import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { forgotPassword, resetPassword } from '../api'
import Shell from '../components/Shell'
import { useDocumentTitle } from '../utils/hooks'

// Reset a forgotten password with a 6-digit code sent by email (valid 15 minutes, 5 tries).
export default function ForgotPassword() {
  const navigate = useNavigate()
  const [step, setStep] = useState('email')
  const [form, setForm] = useState({ email: '', code: '', password: '' })
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useDocumentTitle('Reset password')

  const set = (field, value) => { setForm(current => ({ ...current, [field]: value })); setError('') }

  async function requestCode(event) {
    event.preventDefault()
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(form.email.trim())) return setError('Enter a valid email address.')
    setBusy(true)
    try {
      const answer = await forgotPassword(form.email.trim())
      setMessage(answer.status)
      setStep('code')
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  async function reset(event) {
    event.preventDefault()
    if (!/^\d{6}$/.test(form.code.trim())) return setError('Enter the 6-digit code from the email.')
    if (form.password.length < 8) return setError('Use a password of at least 8 characters.')
    setBusy(true)
    try {
      await resetPassword(form.email.trim(), form.code.trim(), form.password)
      navigate('/login', { replace: true, state: { notice: 'Password changed. Sign in with your new password.' } })
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Shell>
      <div className="auth-card panel">
        <span className="eyebrow">ACCOUNT</span>
        <h1>Reset your password<span className="accent">.</span></h1>
        {step === 'email' ? (
          <form className="auth-form" onSubmit={requestCode} noValidate>
            <p className="muted">Enter your account email and we will send you a 6-digit code.</p>
            <label>Email
              <input type="email" value={form.email} onChange={event => set('email', event.target.value)} autoComplete="email" placeholder="you@example.com" />
            </label>
            {error && <p className="form-error" role="alert">{error}</p>}
            <button className="button primary full" disabled={busy}>{busy ? 'Sending…' : 'Send code'}</button>
          </form>
        ) : (
          <form className="auth-form" onSubmit={reset} noValidate>
            <p className="muted">{message} The code expires in 15 minutes.</p>
            <label>6-digit code
              <input inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={form.code} onChange={event => set('code', event.target.value.replace(/\D/g, ''))} />
            </label>
            <label>New password <em>At least 8 characters</em>
              <input type="password" value={form.password} onChange={event => set('password', event.target.value)} autoComplete="new-password" />
            </label>
            {error && <p className="form-error" role="alert">{error}</p>}
            <button className="button primary full" disabled={busy}>{busy ? 'Please wait…' : 'Change password'}</button>
            <button type="button" className="link-button" onClick={() => { setStep('email'); setForm({ ...form, code: '' }) }}>Send a new code</button>
          </form>
        )}
        <p className="auth-switch">Remembered it? <Link to="/login">Sign in</Link></p>
      </div>
    </Shell>
  )
}
