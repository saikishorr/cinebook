import { useCallback, useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { cancelMyBooking, getBooking, startPayment } from '../api'
import { useAuth } from '../auth'
import Countdown from '../components/Countdown'
import ErrorState from '../components/ErrorState'
import LoadingState from '../components/LoadingState'
import Shell from '../components/Shell'
import { downloadBookingCalendar } from '../utils/calendar'
import { formatDate, formatTime, money } from '../utils/format'
import { useDocumentTitle, useSecondsUntil } from '../utils/hooks'

const seatLabel = seat => `${seat.row_label}${seat.seat_number}${seat.seat_type === 'RECLINER' ? ' (Recliner)' : seat.seat_type === 'PREMIUM' ? ' ★' : ''}`

// While a booking waits for payment: the seats, the time left, and the button to pay on Razorpay.
function PaymentPanel({ booking, returnedFrom, onExpired }) {
  const [deadline] = useState(() => new Date(Date.now() + (booking.payment_seconds_remaining || 0) * 1000))
  const seconds = useSecondsUntil(deadline) ?? 0
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (seconds <= 0) onExpired()
  }, [seconds, onExpired])

  async function pay() {
    setBusy(true)
    setError('')
    try {
      const payment = await startPayment(booking.booking_ref)
      window.location.assign(payment.payment_url)
    } catch (requestError) {
      setError(requestError.message)
      setBusy(false)
    }
  }

  const failed = returnedFrom === 'failed' || booking.payment_status === 'FAILED'
  return (
    <div className="state-panel payment-panel">
      <span className="eyebrow">BOOKING {booking.booking_ref}</span>
      <h1>{failed ? 'Payment not completed' : 'Complete your payment'}</h1>
      <p>{failed
        ? 'Your payment did not go through and no money was taken. Your seats are still reserved, so you can try again.'
        : 'Your seats are reserved. Pay before the timer runs out to confirm your tickets.'}</p>
      <div className="booking-facts">
        <span>{booking.movie_title}</span>
        <span>{booking.cinema_name}</span>
        <span>{formatDate(booking.start_time)}, {formatTime(booking.start_time)}</span>
        <span>Seats {(booking.seats || []).map(seatLabel).join(', ')}</span>
        {booking.food_items?.length > 0 && <span>{booking.food_items.map(item => `${item.quantity} × ${item.name}`).join(', ')}</span>}
      </div>
      <Countdown seconds={seconds} label="Seats reserved for" />
      {error && <p className="payment-error" role="alert">{error}</p>}
      {booking.payments_enabled ? (
        <button type="button" className="button primary" disabled={busy || seconds <= 0} onClick={pay}>
          {busy ? 'Taking you to payment…' : `${failed ? 'Try again: pay' : 'Pay'} ${money(booking.total_amount)}`}
        </button>
      ) : <p className="payment-error">Online payment is temporarily unavailable. Please try again in a few minutes.</p>}
      <p className="payment-secure">{booking.payment_mode === 'LOCAL_TEST'
        ? 'Test payments are switched on: no real money is charged.'
        : 'Secure payment by Razorpay: UPI, cards, net banking or wallets.'}</p>
    </div>
  )
}

export default function BookingConfirmation() {
  const { bookingRef } = useParams()
  const [searchParams] = useSearchParams()
  const returnedFrom = searchParams.get('payment')            // 'success' or 'failed' after Razorpay
  const [booking, setBooking] = useState(null)
  const [loading, setLoading] = useState(true)
  const [notFound, setNotFound] = useState(false)
  const [error, setError] = useState('')
  const [waiting, setWaiting] = useState(false)
  const [retry, setRetry] = useState(0)
  const [copied, setCopied] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [cancelError, setCancelError] = useState('')
  const { user } = useAuth()
  useDocumentTitle(`Booking ${bookingRef}`)

  async function cancelBooking() {
    if (!window.confirm(`Cancel booking ${bookingRef}? The full amount will be refunded to your original payment method.`)) return
    setCancelling(true)
    setCancelError('')
    try {
      setBooking(await cancelMyBooking(bookingRef))
    } catch (requestError) {
      setCancelError(requestError.message)
    } finally {
      setCancelling(false)
    }
  }

  async function copyReference() {
    try {
      await navigator.clipboard.writeText(bookingRef)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      // Clipboard blocked: the reference is on screen to copy by hand.
    }
  }

  const fetchBooking = useCallback(async () => {
    try {
      const data = await getBooking(bookingRef)
      setBooking(data)
      setError('')
      setNotFound(false)
      return data
    } catch (requestError) {
      if (requestError.status === 404) setNotFound(true)
      else setError(requestError.message)
      return null
    } finally {
      setLoading(false)
    }
  }, [bookingRef])

  // Just back from a successful payment: the confirmation can take a moment, so check again briefly.
  useEffect(() => {
    let active = true
    let timer
    const started = Date.now()
    async function check() {
      const data = await fetchBooking()
      if (!active || !data || data.status !== 'PENDING' || returnedFrom !== 'success') return
      if (Date.now() - started >= 60000) {
        setWaiting(true)
        return
      }
      timer = setTimeout(check, 2000)
    }
    check()
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [fetchBooking, retry, returnedFrom])

  const expired = useCallback(() => { fetchBooking() }, [fetchBooking])

  if (loading) return <Shell><LoadingState /></Shell>
  if (notFound) return <Shell><div className="state-panel"><span className="state-icon">!</span><h1>Booking not found</h1><p>We couldn't find booking reference {bookingRef}.</p><Link className="button primary" to="/">Back to movies</Link></div></Shell>
  if (error && !booking) return <Shell><ErrorState message={error} onRetry={() => { setLoading(true); setRetry(value => value + 1) }} /></Shell>
  if (!booking) return null

  const confirming = booking.status === 'PENDING' && returnedFrom === 'success' && booking.payment_status !== 'FAILED'
  const refundText = booking.refund_ref
    ? ` A refund of ${money(booking.total_amount)} ${booking.refund_status === 'FAILED' ? 'is being handled by our support team' : 'has been started to your original payment method'} (reference ${booking.refund_ref}).`
    : ''

  return (
    <Shell>
      {confirming ? waiting ? (
        <div className="state-panel"><span className="state-icon">…</span><h1>This is taking longer than usual</h1><p>Your booking reference is {bookingRef}. We'll email your tickets as soon as Razorpay confirms the payment. If the payment does not go through, any money taken is refunded automatically.</p><button className="button primary" onClick={() => { setWaiting(false); setLoading(true); setRetry(value => value + 1) }}>Check again</button></div>
      ) : (
        <div className="state-panel pending-panel"><span className="pending-spinner" aria-hidden="true" /><span className="eyebrow">BOOKING {bookingRef}</span><h1>Confirming your booking…</h1><p>We're confirming your payment and preparing your ticket.</p></div>
      ) : booking.status === 'PENDING' ? (
        <PaymentPanel booking={booking} returnedFrom={returnedFrom} onExpired={expired} key={booking.payment_status || 'new'} />
      ) : booking.status === 'CONFIRMED' ? (
        <section className="ticket-wrap">
          <div className="ticket-card">
            <div className="ticket-top"><span className="eyebrow">CINEBOOK · ADMIT ONE</span><span className="ticket-status">CONFIRMED</span></div>
            <p className="ticket-ref-label">BOOKING REFERENCE</p>
            <div className="ticket-ref-row"><h1 className="ticket-ref">{booking.booking_ref}</h1><button type="button" className="copy-button" onClick={copyReference} aria-label="Copy booking reference">{copied ? 'Copied ✓' : 'Copy'}</button></div>
            <div className="ticket-rule" />
            <span className="eyebrow">YOUR MOVIE</span><h2 className="ticket-movie">{booking.movie_title}</h2>
            <div className="ticket-details">
              <div><small>DATE</small><strong>{formatDate(booking.start_time)}</strong></div>
              <div><small>TIME</small><strong>{formatTime(booking.start_time)}</strong></div>
              {booking.cinema_name && <div className="ticket-wide"><small>CINEMA</small><strong>{booking.cinema_name}</strong>{booking.cinema_address && <span className="ticket-address">{booking.cinema_address}</span>}</div>}
              <div><small>SCREEN</small><strong>{booking.screen_name}{booking.screen_format && booking.screen_format !== '2D' ? ` · ${booking.screen_format}` : ''}</strong></div>
              <div><small>SEATS</small><strong>{(booking.seats || []).map(seatLabel).join(' · ')}</strong></div>
            </div>
            {booking.food_items?.length > 0 && (
              <div className="ticket-food">
                <small>FOOD &amp; BEVERAGES · collect at the counter</small>
                <ul>
                  {booking.food_items.map(item => (
                    <li key={item.menu_item_id}><span>{item.quantity} × {item.name}</span><span>{money(item.line_total)}</span></li>
                  ))}
                </ul>
                <div className="ticket-food-totals">
                  <span>Tickets {money(booking.ticket_amount)}</span><span>Food {money(booking.food_amount)}</span>
                </div>
              </div>
            )}
            <div className="ticket-payment"><span>{booking.food_items?.length ? 'Grand total paid' : 'Total paid'}<strong>{money(booking.total_amount)}</strong></span><span>Payment reference<strong>{booking.payment_ref || '—'}</strong></span></div>
            <p className="ticket-email">A confirmation email has been sent to {booking.email_masked}.</p>
            {booking.sms_consent && <p className="ticket-sms">An SMS with a chat link has been sent to {booking.sms_phone_masked}.</p>}
          </div>
          <div className="ticket-actions"><Link className="button primary" to="/">Book another movie</Link><button type="button" className="button print-button" onClick={() => downloadBookingCalendar(booking, booking.duration_minutes)}>Add to calendar</button><button type="button" className="button print-button" onClick={() => window.print()}>Print ticket</button>
            {user && booking.cancellable && booking.is_owner && (
              <button type="button" className="button danger-button" disabled={cancelling} onClick={cancelBooking}>{cancelling ? 'Cancelling…' : 'Cancel booking'}</button>
            )}</div>
          {booking.cancellable && booking.cancel_deadline && <p className="ticket-note">Free cancellation until {formatDate(booking.cancel_deadline)}, {formatTime(booking.cancel_deadline)}.</p>}
          {cancelError && <p className="form-error ticket-note" role="alert">{cancelError}</p>}
        </section>
      ) : (
        <div className="state-panel"><span className="state-icon">!</span><h1>{booking.status === 'FAILED' ? 'Booking could not be completed' : 'Booking cancelled'}</h1><p>{booking.status === 'FAILED' ? 'The time to pay ran out and the seats were released. If any money was taken, it is refunded automatically. Please choose your seats again.' : `This booking was cancelled.${refundText}`}</p><Link className="button primary" to="/">Back to movies</Link></div>
      )}
    </Shell>
  )
}
