import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { getCinemaCities, getCinemas } from '../api'
import EmptyState from '../components/EmptyState'
import ErrorState from '../components/ErrorState'
import LoadingState from '../components/LoadingState'
import Shell from '../components/Shell'
import { mapLink } from '../utils/format'
import { useDocumentTitle } from '../utils/hooks'

const CITY_KEY = 'cinebook_city'

// Step 1 of booking: choose a city, then a theatre in it (searchable by name and area).
export default function Cinemas() {
  const [cinemas, setCinemas] = useState([])
  const [cities, setCities] = useState([])
  const [city, setCity] = useState(() => localStorage.getItem(CITY_KEY) || '')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [chain, setChain] = useState('')
  useDocumentTitle(city ? `Cinemas in ${city}` : 'Cinemas')

  const load = useCallback(() => {
    let active = true
    Promise.all([getCinemas(), getCinemaCities()])
      .then(([data, cityRows]) => {
        if (!active) return
        setCinemas(data)
        setCities(cityRows)
        // Keep the remembered city if it still has theatres, else start with the biggest city.
        setCity(current => (cityRows.some(row => row.city === current) ? current : cityRows[0]?.city || ''))
      })
      .catch(requestError => { if (active) setError(requestError.message) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [])

  useEffect(() => load(), [load])
  useEffect(() => { if (city) localStorage.setItem(CITY_KEY, city) }, [city])

  const inCity = useMemo(() => cinemas.filter(cinema => !city || cinema.city === city), [cinemas, city])
  const chains = useMemo(() => [...new Set(inCity.map(cinema => cinema.chain))].sort(), [inCity])
  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return inCity.filter(cinema => (!chain || cinema.chain === chain) &&
      (!needle || `${cinema.name} ${cinema.area} ${cinema.address || ''}`.toLowerCase().includes(needle)))
  }, [inCity, query, chain])

  return (
    <Shell>
      <div className="section-heading">
        <div><span className="eyebrow">{(city || 'All cities').toUpperCase()}</span><h1 className="page-title">Cinemas<span className="accent">.</span></h1></div>
        <span className="muted">{visible.length} of {inCity.length} cinemas</span>
      </div>
      {cities.length > 0 && (
        <div className="chip-row city-picker" role="group" aria-label="Choose your city">
          <span className="muted">City</span>
          {cities.map(row => (
            <button type="button" key={row.city} className={`chip ${city === row.city ? 'active' : ''}`} aria-pressed={city === row.city}
                    onClick={() => { setCity(row.city); setChain('') }}>{row.city} <small>({row.cinemas_count})</small></button>
          ))}
        </div>
      )}
      {!loading && !error && cinemas.length > 0 && (
        <div className="movie-toolbar">
          <label className="search-field">
            <span aria-hidden="true">⌕</span>
            <input type="search" value={query} onChange={event => setQuery(event.target.value)}
                   placeholder="Search by cinema or area, e.g. Kothrud" aria-label="Search cinemas" />
          </label>
          <div className="chip-row" role="group" aria-label="Filter by chain">
            {['', ...chains].map(item => (
              <button type="button" key={item || 'all'} className={`chip ${chain === item ? 'active' : ''}`}
                      aria-pressed={chain === item} onClick={() => setChain(item)}>{item || 'All'}</button>
            ))}
          </div>
        </div>
      )}
      {loading ? <LoadingState /> : error ? <ErrorState message={error} onRetry={() => { setLoading(true); setError(''); load() }} /> :
        visible.length === 0 ? <EmptyState title="No matching cinemas">Try another area or chain.</EmptyState> : (
          <div className="cinema-grid">
            {visible.map(cinema => (
              <article className="cinema-card" key={cinema.id}>
                <span className="cinema-chain">{cinema.chain}</span>
                <h2><Link to={`/cinemas/${cinema.id}`}>{cinema.name}</Link></h2>
                <p className="cinema-area">{cinema.area}</p>
                {cinema.address && <p className="cinema-address">{cinema.address}</p>}
                <div className="cinema-card-foot">
                  <span>{cinema.screens_count} {cinema.screens_count === 1 ? 'screen' : 'screens'}</span>
                  <a href={mapLink(cinema.latitude, cinema.longitude)} target="_blank" rel="noopener noreferrer">Map ↗</a>
                  <Link className="card-cta" to={`/cinemas/${cinema.id}`}>Showtimes <b>→</b></Link>
                </div>
              </article>
            ))}
          </div>
        )}
    </Shell>
  )
}
