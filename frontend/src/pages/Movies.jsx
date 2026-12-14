import { useCallback, useEffect, useMemo, useState } from 'react'
import { getMovies } from '../api'
import EmptyState from '../components/EmptyState'
import ErrorState from '../components/ErrorState'
import LoadingState from '../components/LoadingState'
import MovieCard from '../components/MovieCard'
import Shell from '../components/Shell'
import { releaseInfo } from '../utils/format'
import { useDocumentTitle } from '../utils/hooks'

const ALL = 'All'

export default function Movies() {
  const [movies, setMovies] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [language, setLanguage] = useState(ALL)
  useDocumentTitle('Now Showing in Pune')

  const load = useCallback(() => {
    let active = true
    getMovies()
      .then(data => { if (active) setMovies(data) })
      .catch(requestError => { if (active) setError(requestError.message) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [])

  useEffect(() => load(), [load])

  function retry() {
    setLoading(true)
    setError('')
    load()
  }

  // Released films with shows are "now showing"; films before their release date are "coming soon".
  const [nowShowing, comingSoon] = useMemo(() => [
    movies.filter(movie => !releaseInfo(movie).upcoming && movie.cinemas_count > 0),
    movies.filter(movie => releaseInfo(movie).upcoming)
      .sort((a, b) => a.release_date.localeCompare(b.release_date) || a.title.localeCompare(b.title)),
  ], [movies])
  const listed = useMemo(() => [...nowShowing, ...comingSoon], [nowShowing, comingSoon])
  const languages = useMemo(() => [ALL, ...new Set(listed.map(movie => movie.language).filter(Boolean))], [listed])

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return movie => (language === ALL || movie.language === language) &&
      (!needle || `${movie.title} ${movie.description || ''}`.toLowerCase().includes(needle))
  }, [query, language])
  const visible = nowShowing.filter(matches)
  const visibleSoon = comingSoon.filter(matches)

  const filtering = query.trim() !== '' || language !== ALL

  return (
    <Shell>
      <section className="hero">
        <div>
          <span className="eyebrow"><i /> NOW PLAYING</span>
          <h1>Now Showing in Pune<span className="accent">.</span></h1>
          <p>Every language, at Pune's cinemas. Pick a film, a cinema and your seats.</p>
        </div>
        <div className="hero-side">
          <span>CURATED FOR YOUR NEXT NIGHT OUT</span>
          <strong>Stories worth<br />leaving home for.</strong>
        </div>
      </section>
      <div className="section-heading">
        <div><span className="eyebrow">THE BIG SCREEN</span><h2>In cinemas now</h2></div>
        <span className="muted">{filtering ? `${visible.length} of ${nowShowing.length}` : nowShowing.length} films</span>
      </div>

      {!loading && !error && listed.length > 0 && (
        <div className="movie-toolbar">
          <label className="search-field">
            <span aria-hidden="true">⌕</span>
            <input type="search" value={query} onChange={event => setQuery(event.target.value)}
                   placeholder="Search movies" aria-label="Search movies" />
          </label>
          {languages.length > 2 && (
            <div className="chip-row" role="group" aria-label="Filter by language">
              {languages.map(item => (
                <button type="button" key={item} className={`chip ${language === item ? 'active' : ''}`}
                        aria-pressed={language === item} onClick={() => setLanguage(item)}>{item}</button>
              ))}
            </div>
          )}
        </div>
      )}

      {loading ? <LoadingState /> : error ? <ErrorState message={error} onRetry={retry} /> : nowShowing.length === 0 ? (
        <EmptyState title="No movies showing right now">Check back soon for the latest releases.</EmptyState>
      ) : visible.length === 0 ? (
        <EmptyState title="No matching movies">
          Try another search, or <button type="button" className="link-button" onClick={() => { setQuery(''); setLanguage(ALL) }}>clear the filters</button>.
        </EmptyState>
      ) : (
        <div className="movie-grid">{visible.map(movie => <MovieCard movie={movie} key={movie.id} />)}</div>
      )}

      {!loading && !error && visibleSoon.length > 0 && (
        <>
          <div className="section-heading">
            <div><span className="eyebrow">ADVANCE BOOKING</span><h2>Coming soon</h2></div>
            <span className="muted">{visibleSoon.length} films</span>
          </div>
          <div className="movie-grid">{visibleSoon.map(movie => <MovieCard movie={movie} key={movie.id} />)}</div>
        </>
      )}
    </Shell>
  )
}
