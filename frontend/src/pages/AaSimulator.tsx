import { useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Banner, Button, Card, Spinner } from '../components/ui'
import { ApiError, data } from '../lib/api'

/** Development stand-in for the customer's Account Aggregator app (Finvu, OneMoney, …). */
export default function AaSimulator() {
  const { handle } = useParams<{ handle: string }>()
  const [v, setV] = useState<Awaited<ReturnType<typeof data.aaView>> | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { if (handle) data.aaView(handle).then(setV).catch((e) => setError(e.message)) }, [handle])
  const decide = async (approve: boolean) => {
    try {
      await data.aaDecide(handle!, approve)
      setDone(approve ? 'Approved. Your bank will share the data securely with NIRNAY. You can close this window.' : 'Declined. No data will be shared.')
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Failed')
    }
  }
  if (error) return <Banner>{error}</Banner>
  if (!v) return <Spinner />
  return (
    <div className="mx-auto max-w-lg">
      <Card title="Account Aggregator (simulator)" subtitle="This screen stands in for your AA app during development.">
        {done ? <Banner kind="success">{done}</Banner> : v.status !== 'PENDING' ? <Banner kind="info">This request is {v.status.toLowerCase()}.</Banner> : (
          <div className="space-y-4 text-sm">
            <p><b>{v.fiu}</b> requests your bank data for <b>{v.purpose.toLowerCase()}</b>.</p>
            <ul className="list-disc pl-5 text-slate-700">
              <li>Period: {v.range.from.slice(0, 10)} to {v.range.to.slice(0, 10)}</li>
              <li>Kept for: {v.data_life.value} {v.data_life.unit.toLowerCase()}(s), then deleted</li>
              <li>One-time fetch; you can withdraw any time</li>
            </ul>
            <div>
              <p className="mb-1 font-semibold">Accounts to share</p>
              {v.accounts.length === 0 ? <p>No linked accounts found.</p> : v.accounts.map((a) => (
                <label key={a.maskedAccNumber} className="flex items-center gap-2 rounded border border-brand-100 p-2"><input type="checkbox" defaultChecked /> {a.bank} · {a.accType.toLowerCase()} · {a.maskedAccNumber}</label>
              ))}
            </div>
            <div className="flex gap-2"><Button onClick={() => decide(true)}>Approve</Button><Button variant="danger" onClick={() => decide(false)}>Reject</Button></div>
          </div>
        )}
      </Card>
    </div>
  )
}
