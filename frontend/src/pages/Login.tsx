import { useState } from 'react'
import { Banner, Button, Card, Select, TextInput } from '../components/ui'
import type { Session } from '../lib/session'
import type { Role } from '../lib/types'

/** Development sign-in: picks the identity sent in X-User-Id / X-User-Role.
 *  Replaced by OTP / SSO login in the authentication feature. */
export default function Login({ onLogin }: { onLogin: (s: Session) => void }) {
  const [userId, setUserId] = useState('rahul.sharma')
  const [role, setRole] = useState<Role>('borrower')
  const valid = /^[A-Za-z0-9_.@-]{1,64}$/.test(userId)
  return (
    <div className="mx-auto max-w-md">
      <Card title="Sign in" subtitle="Development sign-in for the hackathon demo.">
        <div className="space-y-4">
          <Banner kind="info">Real OTP / SSO login replaces this screen in the authentication feature.</Banner>
          <TextInput label="User ID" value={userId} onChange={setUserId} required error={valid ? undefined : 'Letters, digits and . _ @ - only'} />
          <Select label="Role" value={role} onChange={(v) => setRole((v as Role) ?? 'borrower')} required
            options={[{ value: 'borrower', label: 'Borrower (apply for a loan)' }, { value: 'underwriter', label: 'Underwriter (review the queue)' }, { value: 'credit_manager', label: 'Credit manager (sanctioning authority)' }, { value: 'admin', label: 'Admin' }, { value: 'valuer', label: 'Valuer (empanelled panel)' }]} />
          <Button disabled={!valid} onClick={() => onLogin({ userId, role })}>Continue</Button>
        </div>
      </Card>
    </div>
  )
}
