import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { completeTestPayment, getTestPayment } from '../api'
import LoadingState from '../components/LoadingState'
import Shell from '../components/Shell'
import { formatDate, formatTime, money } from '../utils/format'
import { useDocumentTitle } from '../utils/hooks'

// CineBook's own test payment page, used when the admin console's payment mode is "test payments".
// It stands in for the gateway: the customer chooses how the payment ends, and no money moves.
export default function TestPayment() {
  const { txnid } = useParams()
  const [searchParams] = useSearchParams()
  const token = searchParams.get('token') || ''
  const navigate = useNavigate()
  const [payment, setPayment] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  useDocumentTitle('Test payment')

  useEffect(() => {
    let active = true
    getTestPayment(txnid, token)
      .then(data => { if (active) setPayment(data) })
      .catch(requestError => { if (active) setError(requestError.message) })
    return () => { active = false }
  }, [txnid, token])

  async function finish(outcome) {
    setBusy(outcome)
    try {
      const result = await completeTestPayment(txnid, token, outcome)
      navigate(`/booking/${result.booking_ref}?payment=${result.payment}`, { replace: true })
    } catch (requestError) {
      setError(requestError.message)
      setBusy('')
    }
  }

  if (error) return <Shell><div className="state-panel"><span className="state-icon">!</span><h1>Payment not available</h1><p>{error}</p><Link className="button primary" to="/my-bookings">My bookings</Link></div></Shell>
  if (!payment) return <Shell><LoadingState /></Shell>
  const done = payment.status !== 'INITIATED'

  return (
    <Shell>
      <div className="state-panel payment-panel test-gateway">
        <span className="eyebrow">TEST PAYMENT · NO MONEY IS CHARGED</span>
        <h1>{money(payment.amount)}</h1>
        <p>Booking {payment.booking_ref}: {payment.movie_title} at {payment.cinema_name}, {formatDate(payment.start_time)} {formatTime(payment.start_time)}.</p>
        {done ? (
          <>
            <p>This payment has already been completed.</p>
            <Link className="button primary" to={`/booking/${payment.booking_ref}`}>View booking</Link>
          </>
        ) : (
          <div className="test-gateway-actions">
            <button type="button" className="button primary" disabled={Boolean(busy)} onClick={() => finish('success')}>
              {busy === 'success' ? 'Paying…' : 'Simulate successful payment'}
            </button>
            <button type="button" className="button print-button" disabled={Boolean(busy)} onClick={() => finish('failure')}>Simulate failed payment</button>
            <button type="button" className="cancel-button" disabled={Boolean(busy)} onClick={() => finish('cancelled')}>Cancel payment</button>
          </div>
        )}
        <p className="payment-secure">Test environment. Switch to Razorpay in the admin console to take real payments.</p>
      </div>
    </Shell>
  )
}
