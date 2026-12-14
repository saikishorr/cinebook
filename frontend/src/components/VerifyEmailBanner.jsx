import { useState } from 'react'
import { sendVerificationCode, verifyEmail } from '../api'
import { useAuth } from '../auth'

// Shown to a signed-in customer whose email is not verified yet: enter the 6-digit code we emailed.
export default function VerifyEmailBanner() {
  const { user, updateUser } = useAuth()
  const [code, setCode] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  if (!user || user.email_verified !== false) return null

  async function act(action) {
    setBusy(true)
    try {
      await action()
    } catch (requestError) {
      setNote(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel verify-banner" aria-live="polite">
      <div>
        <strong>Verify your email</strong>
        <small>We sent a 6-digit code to {user.email}. {note}</small>
      </div>
      <form onSubmit={event => { event.preventDefault(); act(async () => updateUser(await verifyEmail(code))) }}>
        <input inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={code} placeholder="123456"
               aria-label="Verification code" onChange={event => setCode(event.target.value.replace(/\D/g, ''))} />
        <button className="button primary" disabled={busy || code.length !== 6}>Verify</button>
        <button type="button" className="link-button" disabled={busy}
                onClick={() => act(async () => { await sendVerificationCode(); setNote('A new code is on its way.') })}>Send a new code</button>
      </form>
    </section>
  )
}
