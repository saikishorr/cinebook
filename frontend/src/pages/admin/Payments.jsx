import { useCallback, useEffect, useState } from 'react'
import { adminPaymentSettings, adminSetPaymentMode } from '../../api'
import ErrorState from '../../components/ErrorState'
import Toast from '../../components/Toast'
import { shortDateTime, useToast } from './ui'

const DESCRIPTIONS = {
  RAZORPAY: 'Customers pay on Razorpay (UPI, cards, net banking, wallets). Uses RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET from backend/.env.',
  LOCAL_TEST: 'Customers see CineBook\'s test payment page and choose whether the payment succeeds. No money moves.',
}

// Which payment gateway new payments use. Only super admins see this page.
export default function Payments({ onSignOut }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useToast()

  const load = useCallback(() => {
    adminPaymentSettings().then(setData).catch(requestError => {
      if (requestError.status === 401) onSignOut()
      else setError(requestError.message)
    })
  }, [onSignOut])

  useEffect(() => { load() }, [load])

  async function choose(option) {
    if (option.mode === data.mode || !option.available) return
    const warning = option.mode === 'LOCAL_TEST'
      ? 'Switch to test payments? Customers will be able to confirm tickets without paying.'
      : `Switch to Razorpay (${data.razorpay_env} keys)?`
    if (!window.confirm(warning)) return
    setBusy(true)
    try {
      setData(await adminSetPaymentMode(option.mode))
      setToast(`New payments now use ${option.label}.`)
    } catch (requestError) {
      setToast(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="admin-section">
      <div className="section-heading admin-head">
        <div><span className="eyebrow">SETTINGS</span><h1 className="admin-title">Payments</h1></div>
      </div>
      {error ? <ErrorState message={error} /> : !data ? <p className="muted">Loading…</p> : (
        <>
          <div className="payment-modes" role="radiogroup" aria-label="Payment gateway">
            {data.options.map(option => {
              const active = option.mode === data.mode
              return (
                <button type="button" key={option.mode} role="radio" aria-checked={active}
                        className={`panel payment-mode ${active ? 'active' : ''}`}
                        disabled={busy || (!option.available && !active)} onClick={() => choose(option)}>
                  <span className={`mode-switch ${active ? 'on' : ''}`} aria-hidden="true"><i /></span>
                  <span className="payment-mode-text">
                    <strong>{option.label}</strong>
                    <small>{DESCRIPTIONS[option.mode]}</small>
                    {option.problem && <small className="mode-problem">{option.problem}</small>}
                  </span>
                  {active && <span className="status-pill confirmed">In use</span>}
                </button>
              )
            })}
          </div>
          <p className="muted payment-mode-note">
            Payments already started finish with the gateway they began on, including their refunds.
            {data.updated_by && ` Last changed by ${data.updated_by}, ${shortDateTime(data.updated_at)}.`}
          </p>
        </>
      )}
      <Toast message={toast} />
    </div>
  )
}
