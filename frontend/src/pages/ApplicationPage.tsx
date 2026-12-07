import { useCallback, useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Banner, Spinner } from '../components/ui'
import { api } from '../lib/api'
import { getSession } from '../lib/session'
import type { Application } from '../lib/types'
import CaseView from './CaseView'
import Wizard from './Wizard'

/** Drafts open in the step-by-step form for their owner; everything else opens the case view. */
export default function ApplicationPage() {
  const { id } = useParams<{ id: string }>()
  const [app, setApp] = useState<Application | null>(null)
  const [error, setError] = useState<string | null>(null)
  const reload = useCallback(() => {
    if (!id) return
    api.get(id).then(setApp).catch((e) => setError(e.message))
  }, [id])
  useEffect(reload, [reload])

  if (error) return <Banner>{error}</Banner>
  if (!app) return <Spinner />
  const session = getSession()
  const editable = app.status === 'DRAFT' && app.owner_id === session?.userId
  return editable ? <Wizard app={app} onApp={setApp} reload={reload} /> : <CaseView app={app} onApp={setApp} />
}
