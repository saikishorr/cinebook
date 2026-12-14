import { useEffect, useState } from 'react'
import {
  adminAddMenuItem, adminCreateCinema, adminCreateScreen, adminCreateShow, adminMenu, adminSchedulableFilms,
  adminAddRows, adminRemoveMenuItem, adminScreens, adminUpdateCinema, adminUpdateMenuItem, adminUpdateScreen, adminUpdateSeats,
} from '../../api'
import { CATEGORY_LABELS } from '../../utils/menu'
import { money } from '../../utils/format'

// Admin tools for one theatre: details, screens (with seat layout), scheduling a show, and the food menu.
// Each panel reports problems and successes through `notify` (the page's toast).
// The page renders each panel with key={theatre id}, so switching theatre starts it afresh.

function Field({ label, children, wide = false }) {
  return <label className={`venue-field ${wide ? 'wide' : ''}`}><span>{label}</span>{children}</label>
}

export function AddTheatreForm({ onCreated, notify, onCancel }) {
  const [form, setForm] = useState({ name: '', city: '', area: '', address: '', chain: 'Independent', latitude: '', longitude: '' })
  const [busy, setBusy] = useState(false)
  const set = field => event => setForm(current => ({ ...current, [field]: event.target.value }))

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    try {
      const body = { ...form, area: form.area || null, address: form.address || null,
        latitude: form.latitude === '' ? null : Number(form.latitude), longitude: form.longitude === '' ? null : Number(form.longitude) }
      const created = await adminCreateCinema(body)
      notify(`${created.name} added. Add its screens and menu, then switch it on.`)
      onCreated(created)
    } catch (requestError) {
      notify(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="admin-filters venue-form" onSubmit={submit}>
      <Field label="Theatre name"><input required minLength={2} value={form.name} onChange={set('name')} placeholder="e.g. CineBook Baner" /></Field>
      <Field label="City"><input required minLength={2} value={form.city} onChange={set('city')} placeholder="e.g. Pune" /></Field>
      <Field label="Area"><input value={form.area} onChange={set('area')} placeholder="e.g. Baner" /></Field>
      <Field label="Chain"><input value={form.chain} onChange={set('chain')} /></Field>
      <Field label="Address" wide><input value={form.address} onChange={set('address')} placeholder="Street, area, PIN" /></Field>
      <Field label="Latitude (optional)"><input type="number" step="any" value={form.latitude} onChange={set('latitude')} /></Field>
      <Field label="Longitude (optional)"><input type="number" step="any" value={form.longitude} onChange={set('longitude')} /></Field>
      <div className="venue-actions">
        <button type="button" className="button print-button" onClick={onCancel}>Cancel</button>
        <button className="button primary" disabled={busy}>{busy ? 'Adding…' : 'Add theatre'}</button>
      </div>
    </form>
  )
}

export function TheatreDetails({ cinema, canManage, onSaved, notify }) {
  const [form, setForm] = useState(cinema)
  const [busy, setBusy] = useState(false)
  const set = field => event => setForm(current => ({ ...current, [field]: event.target.value }))

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    try {
      const saved = await adminUpdateCinema(cinema.id, { name: form.name, city: form.city, area: form.area,
        chain: form.chain, address: form.address || null })
      notify('Theatre details saved.')
      onSaved(saved)
    } catch (requestError) {
      notify(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="admin-filters venue-form" onSubmit={submit}>
      <fieldset disabled={!canManage || busy}>
        <Field label="Theatre name"><input required minLength={2} value={form.name} onChange={set('name')} /></Field>
        <Field label="City"><input required minLength={2} value={form.city} onChange={set('city')} /></Field>
        <Field label="Area"><input required minLength={2} value={form.area} onChange={set('area')} /></Field>
        <Field label="Chain"><input required minLength={2} value={form.chain} onChange={set('chain')} /></Field>
        <Field label="Address" wide><input value={form.address || ''} onChange={set('address')} /></Field>
        {canManage && <div className="venue-actions"><button className="button primary">{busy ? 'Saving…' : 'Save details'}</button></div>}
      </fieldset>
    </form>
  )
}

const EMPTY_SCREEN = { name: '', format: '2D', rows: 8, seats_per_row: 12, premium_rows: 2, recliner_rows: 0,
  regular_label: 'Classic', premium_label: 'Premium', recliner_label: 'Recliner' }

export function ScreensPanel({ cinema, canManage, notify, onChanged }) {
  const [screens, setScreens] = useState(null)
  const [form, setForm] = useState(EMPTY_SCREEN)
  const [busy, setBusy] = useState(false)
  const set = (field, number = false) => event => setForm(current => ({ ...current, [field]: number ? Number(event.target.value) : event.target.value }))

  useEffect(() => {
    let active = true
    adminScreens(cinema.id).then(data => { if (active) setScreens(data) }).catch(requestError => notify(requestError.message))
    return () => { active = false }
  }, [cinema.id, notify])

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    try {
      const created = await adminCreateScreen(cinema.id, form)
      setScreens(current => [...(current || []), created].sort((a, b) => a.name.localeCompare(b.name)))
      notify(`${created.name} added with ${created.seats_total} seats.`)
      setForm(EMPTY_SCREEN)
      onChanged()
    } catch (requestError) {
      notify(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  // Screen changes keep every seat id, so past bookings never change. Each asks before acting.
  async function act(screen, action, message) {
    setBusy(true)
    try {
      const saved = await action()
      setScreens(current => current.map(row => (row.id === saved.id ? saved : row)))
      notify(message(saved))
      onChanged()
    } catch (requestError) {
      notify(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  function rename(screen) {
    const name = window.prompt('New name for this screen', screen.name)
    if (name && name.trim() && name.trim() !== screen.name) {
      act(screen, () => adminUpdateScreen(screen.id, { name: name.trim() }), saved => `Renamed to ${saved.name}.`)
    }
  }

  function toggleOpen(screen) {
    const closing = screen.is_active !== false
    if (closing && !window.confirm(`Close ${screen.name}? Its unbooked upcoming shows are cancelled. Shows with bookings must be cancelled first.`)) return
    act(screen, () => adminUpdateScreen(screen.id, { is_active: !closing }), saved => `${saved.name} is ${saved.is_active ? 'open again' : 'closed'}.`)
  }

  function seats(screen) {
    const labels = window.prompt('Which seats? Seat labels or whole rows, comma-separated (e.g. A1, A2, C)')
    if (!labels || !labels.trim()) return
    const choice = window.prompt('What to do? Type one of: block, unblock, regular, premium, recliner', 'block')
    const changes = { block: { is_blocked: true }, unblock: { is_blocked: false }, regular: { seat_type: 'REGULAR' },
      premium: { seat_type: 'PREMIUM' }, recliner: { seat_type: 'RECLINER' } }[(choice || '').trim().toLowerCase()]
    if (!changes) return choice && notify('Choose block, unblock, regular, premium or recliner.')
    act(screen, () => adminUpdateSeats(screen.id, { labels: labels.split(',').map(x => x.trim()).filter(Boolean), ...changes }),
      saved => `${saved.name} updated: ${saved.blocked_seats} seat(s) out of service.`)
  }

  function addRow(screen) {
    const kind = window.prompt('Add one row at the back. Seat category: regular, premium or recliner', 'regular')
    const type = { regular: 'REGULAR', premium: 'PREMIUM', recliner: 'RECLINER' }[(kind || '').trim().toLowerCase()]
    if (type) act(screen, () => adminAddRows(screen.id, 1, type), saved => `${saved.name} now has ${saved.total_rows} rows.`)
  }

  const classic = form.rows - form.premium_rows - form.recliner_rows
  return (
    <>
      {!screens ? <p className="muted">Loading screens…</p> : screens.length === 0 ? <p className="muted">No screens yet.</p> : (
        <div className="table-wrap">
          <table className="admin-table compact">
            <thead><tr><th>Screen</th><th>Format</th><th>Layout</th><th>Seats by category</th><th>Upcoming shows</th>{canManage && <th />}</tr></thead>
            <tbody>
              {screens.map(screen => (
                <tr key={screen.id} className={screen.is_active === false ? 'muted-row' : ''}>
                  <td>{screen.name}{screen.is_active === false && <small>Closed</small>}{screen.blocked_seats > 0 && <small>{screen.blocked_seats} seat(s) out of service</small>}</td>
                  <td>{screen.format}</td>
                  <td>{screen.total_rows} rows × {screen.seats_per_row}</td>
                  <td>{[['R', screen.regular_seats], ['P', screen.premium_seats], ['L', screen.recliner_seats]]
                    .filter(([, count]) => count).map(([code, count]) => `${screen.section_names[code]} ${count}`).join(' · ')}</td>
                  <td>{screen.upcoming_shows}</td>
                  {canManage && (
                    <td className="row-actions">
                      <button type="button" className="link-button" disabled={busy} onClick={() => rename(screen)}>Rename</button>
                      <button type="button" className="link-button" disabled={busy} onClick={() => seats(screen)}>Seats…</button>
                      <button type="button" className="link-button" disabled={busy} onClick={() => addRow(screen)}>Add row</button>
                      <button type="button" className={`link-button ${screen.is_active === false ? '' : 'danger-link'}`} disabled={busy}
                              onClick={() => toggleOpen(screen)}>{screen.is_active === false ? 'Reopen' : 'Close'}</button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {canManage && (
        <>
          <h3>Add a screen</h3>
          <form className="admin-filters venue-form" onSubmit={submit}>
            <Field label="Screen name"><input required value={form.name} onChange={set('name')} placeholder="e.g. Screen 3" /></Field>
            <Field label="Format">
              <select value={form.format} onChange={set('format')}>
                {['2D', '3D', 'IMAX', '4DX', 'ICE', 'Dolby Atmos'].map(format => <option key={format}>{format}</option>)}
              </select>
            </Field>
            <Field label="Rows (A–Z)"><input type="number" min={1} max={26} required value={form.rows} onChange={set('rows', true)} /></Field>
            <Field label="Seats per row"><input type="number" min={1} max={40} required value={form.seats_per_row} onChange={set('seats_per_row', true)} /></Field>
            <Field label="Premium rows (rear)"><input type="number" min={0} max={26} value={form.premium_rows} onChange={set('premium_rows', true)} /></Field>
            <Field label="Recliner rows (back)"><input type="number" min={0} max={26} value={form.recliner_rows} onChange={set('recliner_rows', true)} /></Field>
            <Field label="Front category name"><input required value={form.regular_label} onChange={set('regular_label')} /></Field>
            <Field label="Premium category name"><input required value={form.premium_label} onChange={set('premium_label')} /></Field>
            <p className="venue-hint wide">
              {classic < 0 ? 'Premium and recliner rows cannot be more than the rows.' :
                `${form.rows * form.seats_per_row} seats: ${classic} ${form.regular_label} row${classic === 1 ? '' : 's'}, ` +
                `${form.premium_rows} ${form.premium_label}, ${form.recliner_rows} ${form.recliner_label}. Prices per category are set on each show.`}
            </p>
            <div className="venue-actions"><button className="button primary" disabled={busy || classic < 0}>{busy ? 'Adding…' : 'Add screen'}</button></div>
          </form>
        </>
      )}
    </>
  )
}

export function ScheduleShowForm({ cinema, day, notify, onScheduled }) {
  const [screens, setScreens] = useState([])
  const [films, setFilms] = useState([])
  const [form, setForm] = useState({ screen_id: '', movie_id: '', time: '18:00', regular_price: 200, premium_price: 320, recliner_price: '' })
  const [busy, setBusy] = useState(false)
  const set = field => event => setForm(current => ({ ...current, [field]: event.target.value }))

  useEffect(() => {
    let active = true
    Promise.all([adminScreens(cinema.id), adminSchedulableFilms()])
      .then(([screenRows, filmRows]) => {
        if (!active) return
        setScreens(screenRows)
        setFilms(filmRows)
        setForm(current => ({ ...current, screen_id: screenRows[0]?.id ?? '', movie_id: filmRows[0]?.id ?? '' }))
      })
      .catch(requestError => notify(requestError.message))
    return () => { active = false }
  }, [cinema.id, notify])

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    try {
      await adminCreateShow({
        screen_id: Number(form.screen_id), movie_id: Number(form.movie_id), start_time: `${day}T${form.time}:00`,
        regular_price: form.regular_price, premium_price: form.premium_price, recliner_price: form.recliner_price === '' ? null : form.recliner_price,
      })
      notify('Show scheduled.')
      onScheduled()
    } catch (requestError) {
      notify(requestError.message)                        // e.g. "This screen is busy: it overlaps …"
    } finally {
      setBusy(false)
    }
  }

  if (!screens.length) return <p className="muted">Add a screen before scheduling shows.</p>
  const film = films.find(item => String(item.id) === String(form.movie_id))
  return (
    <form className="admin-filters venue-form" onSubmit={submit}>
      <Field label="Screen">
        <select value={form.screen_id} onChange={set('screen_id')}>{screens.map(screen => <option key={screen.id} value={screen.id}>{screen.name}</option>)}</select>
      </Field>
      <Field label="Film" wide>
        <select value={form.movie_id} onChange={set('movie_id')}>{films.map(item => <option key={item.id} value={item.id}>{item.title} ({item.duration_minutes} min)</option>)}</select>
      </Field>
      <Field label={`Start time on ${day}`}><input type="time" required value={form.time} onChange={set('time')} /></Field>
      <Field label="Classic price ₹"><input type="number" min={0} required value={form.regular_price} onChange={set('regular_price')} /></Field>
      <Field label="Premium price ₹"><input type="number" min={0} required value={form.premium_price} onChange={set('premium_price')} /></Field>
      <Field label="Recliner price ₹ (optional)"><input type="number" min={0} value={form.recliner_price} onChange={set('recliner_price')} /></Field>
      {film && <p className="venue-hint wide">The screen is blocked for {film.duration_minutes} min + a 20 min cleaning gap. Overlapping shows are refused.</p>}
      <div className="venue-actions"><button className="button primary" disabled={busy}>{busy ? 'Scheduling…' : 'Schedule show'}</button></div>
    </form>
  )
}

const EMPTY_ITEM = { name: '', category: 'POPCORN', price: '', description: '' }

export function MenuPanel({ cinema, canManage, notify }) {
  const [items, setItems] = useState(null)
  const [form, setForm] = useState(EMPTY_ITEM)
  const [busyId, setBusyId] = useState(null)
  const set = field => event => setForm(current => ({ ...current, [field]: event.target.value }))

  useEffect(() => {
    let active = true
    adminMenu(cinema.id).then(data => { if (active) setItems(data) }).catch(requestError => notify(requestError.message))
    return () => { active = false }
  }, [cinema.id, notify])

  async function change(item, changes, message) {
    setBusyId(item.id)
    try {
      const saved = await adminUpdateMenuItem(item.id, changes)
      setItems(current => current.map(row => (row.id === saved.id ? saved : row)))
      notify(message(saved))
    } catch (requestError) {
      notify(requestError.message)
    } finally {
      setBusyId(null)
    }
  }

  function editPrice(item) {
    const value = window.prompt(`New price for ${item.name} (₹). Existing bookings keep the price they paid.`, item.price)
    if (value === null || value.trim() === '' || Number(value) === Number(item.price)) return
    change(item, { price: value.trim() }, saved => `${saved.name} now costs ${money(saved.price)}.`)
  }

  async function remove(item) {
    if (!window.confirm(`Remove ${item.name} from the menu? Past bookings keep it.`)) return
    setBusyId(item.id)
    try {
      await adminRemoveMenuItem(item.id)
      setItems(current => current.filter(row => row.id !== item.id))
      notify(`${item.name} removed from the menu.`)
    } catch (requestError) {
      notify(requestError.message)
    } finally {
      setBusyId(null)
    }
  }

  async function add(event) {
    event.preventDefault()
    setBusyId('new')
    try {
      const created = await adminAddMenuItem(cinema.id, { ...form, description: form.description || null })
      setItems(current => [...(current || []), created])
      setForm(EMPTY_ITEM)
      notify(`${created.name} added to the menu.`)
    } catch (requestError) {
      notify(requestError.message)
    } finally {
      setBusyId(null)
    }
  }

  return (
    <>
      {!items ? <p className="muted">Loading menu…</p> : items.length === 0 ? <p className="muted">This theatre has no menu yet.</p> : (
        <div className="table-wrap">
          <table className="admin-table compact">
            <thead><tr><th>Item</th><th>Category</th><th>Price</th><th>Stock</th>{canManage && <th />}</tr></thead>
            <tbody>
              {items.map(item => (
                <tr key={item.id}>
                  <td>{item.name}{item.description && <small>{item.description}</small>}</td>
                  <td>{CATEGORY_LABELS[item.category]}</td>
                  <td>{money(item.price)}</td>
                  <td><span className={`status-pill ${item.is_available ? 'confirmed' : 'cancelled'}`}>{item.is_available ? 'In stock' : 'Out of stock'}</span></td>
                  {canManage && (
                    <td className="row-actions">
                      <button type="button" className="link-button" disabled={busyId === item.id} onClick={() => editPrice(item)}>Edit price</button>
                      <button type="button" className="link-button" disabled={busyId === item.id}
                              onClick={() => change(item, { is_available: !item.is_available },
                                saved => `${saved.name} is ${saved.is_available ? 'back in stock' : 'marked out of stock'}.`)}>
                        {item.is_available ? 'Mark out of stock' : 'Back in stock'}
                      </button>
                      <button type="button" className="link-button danger-link" disabled={busyId === item.id} onClick={() => remove(item)}>Remove</button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {canManage && (
        <>
          <h3>Add a menu item</h3>
          <form className="admin-filters venue-form" onSubmit={add}>
            <Field label="Item name"><input required value={form.name} onChange={set('name')} placeholder="e.g. Cheese Popcorn" /></Field>
            <Field label="Category">
              <select value={form.category} onChange={set('category')}>
                {Object.entries(CATEGORY_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </Field>
            <Field label="Price ₹"><input type="number" min={1} step="0.01" required value={form.price} onChange={set('price')} /></Field>
            <Field label="Description (optional)" wide><input value={form.description} onChange={set('description')} /></Field>
            <div className="venue-actions"><button className="button primary" disabled={busyId === 'new'}>{busyId === 'new' ? 'Adding…' : 'Add item'}</button></div>
          </form>
        </>
      )}
    </>
  )
}
