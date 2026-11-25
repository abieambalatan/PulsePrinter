import { useEffect, useState } from 'react'
import { getPaperPrices, savePaperPrices } from './api'

const pesos = new Intl.NumberFormat('en-PH', { style: 'currency', currency: 'PHP' })
const periodLabels = {
  daily: 'Today',
  weekly: 'This week',
  monthly: 'This month',
  yearly: 'This year',
}

export function formatJobPrice(value, status) {
  if (value != null) return pesos.format(value)
  return status === 'Completed' ? 'Unpriced' : '—'
}

export function PrintCostTotals({ costs }) {
  return (
    <section className="card print-costs" aria-label="Print costs">
      <div className="card-header">
        <h2>Print costs</h2>
      </div>
      {costs ? (
        <dl className="print-cost-grid">
          {Object.entries(periodLabels).map(([period, label]) => {
            const { amount, unpriced_jobs: unpricedJobs } = costs.periods[period]
            return (
              <div className="print-cost-period" key={period}>
                <dt>{label}</dt>
                <dd>
                  <strong>{pesos.format(amount)}</strong>
                  {unpricedJobs > 0 && <small>{unpricedJobs.toLocaleString()} unpriced {unpricedJobs === 1 ? 'job' : 'jobs'}</small>}
                </dd>
              </div>
            )
          })}
        </dl>
      ) : <p className="print-cost-unavailable">Print cost totals are unavailable.</p>}
    </section>
  )
}

export function PaperPricingSettings({ onSaved }) {
  const [data, setData] = useState(null)
  const [changes, setChanges] = useState({})
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

  useEffect(() => {
    let current = true
    getPaperPrices()
      .then((prices) => { if (current) setData(prices) })
      .catch(() => { if (current) setError('Could not load paper prices.') })
    return () => { current = false }
  }, [])

  const submit = async (event) => {
    event.preventDefault()
    setError('')
    setMessage('')
    setSaving(true)
    try {
      setData(await savePaperPrices(changes))
      setChanges({})
      setMessage('Paper prices saved.')
      onSaved()
    } catch (saveError) {
      setError(saveError.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className="card profile-card paper-pricing-card" onSubmit={submit}>
      <div className="profile-card-heading">
        <div>
          <h3>Price per printed page</h3>
          <p>Set paper prices in Philippine pesos. Leave a price blank if jobs of that size should remain unpriced.</p>
        </div>
      </div>
      {data ? (
        <div className="profile-fields">
          {data.results.map(({ paper_size: size, label, price_per_page: price }) => (
            <label key={size}>
              {label}
              <input
                type="number"
                inputMode="decimal"
                min="0"
                max={data.maximum_price_per_page}
                step="0.01"
                placeholder="Unpriced"
                value={changes[size] ?? price ?? ''}
                onChange={(event) => {
                  const value = event.target.value
                  setChanges((current) => ({ ...current, [size]: value }))
                  setMessage('')
                }}
                disabled={saving}
              />
            </label>
          ))}
        </div>
      ) : !error && <p className="print-cost-unavailable" role="status">Loading paper prices…</p>}
      {error && <div className="login-error" role="alert">{error}</div>}
      {message && <div className="profile-success" role="status">{message}</div>}
      {data && (
        <div className="profile-form-footer">
          <span>Saving a price also applies it to completed jobs of that size that are awaiting a price.</span>
          <button className="button primary" disabled={saving || !Object.keys(changes).length}>
            {saving ? 'Saving…' : 'Save prices'}
          </button>
        </div>
      )}
    </form>
  )
}
