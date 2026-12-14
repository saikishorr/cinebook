import { money } from '../utils/format'
import { CATEGORY_LABELS } from '../utils/menu'

const MAX_PER_ITEM = 20

// The "Add Food & Beverages" checkout step: the theatre's menu with a quantity stepper per item.
// Out-of-stock items stay visible but cannot be added.
export default function FoodMenu({ menu, cart, error, onChange, onSkip, onContinue }) {
  const groups = Object.keys(CATEGORY_LABELS)
    .map(category => [category, menu.filter(item => item.category === category)])
    .filter(([, items]) => items.length)
  const count = Object.values(cart).reduce((sum, quantity) => sum + quantity, 0)

  return (
    <section className="food-step" aria-labelledby="food-heading">
      <div className="form-heading">
        <span className="eyebrow">SKIP THE QUEUE</span>
        <h3 id="food-heading">Add Food &amp; Beverages</h3>
        <p className="muted">Pre-order from this theatre's menu and collect it at the counter with your booking reference.</p>
      </div>
      {error && <div className="booking-error" role="alert"><span>{error}</span></div>}
      {groups.map(([category, items]) => (
        <div className="food-group" key={category}>
          <h4>{CATEGORY_LABELS[category]}</h4>
          <ul className="food-list">
            {items.map(item => {
              const quantity = cart[item.id] || 0
              return (
                <li key={item.id} className={`food-item ${item.is_available ? '' : 'sold-out'}`}>
                  <div className="food-text">
                    <strong>{item.name}</strong>
                    {item.description && <small>{item.description}</small>}
                  </div>
                  <span className="food-price">{money(item.price)}</span>
                  {!item.is_available ? <span className="status-pill cancelled">Out of stock</span> : (
                    <div className="qty-stepper" role="group" aria-label={`Quantity of ${item.name}`}>
                      <button type="button" onClick={() => onChange(item.id, quantity - 1)} disabled={quantity === 0}
                              aria-label={`One less ${item.name}`}>−</button>
                      <output aria-live="polite">{quantity}</output>
                      <button type="button" onClick={() => onChange(item.id, quantity + 1)} disabled={quantity >= MAX_PER_ITEM}
                              aria-label={`One more ${item.name}`}>+</button>
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        </div>
      ))}
      <div className="food-actions">
        <button type="button" className="button print-button" onClick={onSkip}>Skip, tickets only</button>
        <button type="button" className="button primary" onClick={onContinue} disabled={count === 0}>
          Continue with {count} item{count === 1 ? '' : 's'}
        </button>
      </div>
    </section>
  )
}
