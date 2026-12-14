import { formatCountdown } from '../utils/format'

export default function Countdown({ seconds, compact = false, label = 'Hold expires in' }) {
  const urgent = seconds < 60
  const formatted = formatCountdown(seconds)

  return compact ? (
    <div className={`countdown-box ${urgent ? 'urgent' : ''}`}>
      <span>◷</span>
      <div><small>{label}</small><b>{formatted}</b></div>
    </div>
  ) : (
    <div className={`countdown ${urgent ? 'urgent' : ''}`} role="timer" aria-live={urgent ? 'polite' : 'off'}>
      <span>{label.toUpperCase()}</span>
      <strong>{formatted}</strong>
    </div>
  )
}
