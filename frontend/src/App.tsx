import { useState } from 'react'
import { Link, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { getSession, homeFor, isStaff, isValuer, setSession, type Session } from './lib/session'
import AaSimulator from './pages/AaSimulator'
import ApplicationPage from './pages/ApplicationPage'
import Login from './pages/Login'
import MyApplications from './pages/MyApplications'
import PassportPage from './pages/PassportPage'
import ReportsPage from './pages/ReportsPage'
import MonitoringPage from './pages/MonitoringPage'
import DashboardPage from './pages/DashboardPage'
import { NotificationBell, SaathiChat } from './components/Saathi'
import PolicyPage from './pages/PolicyPage'
import WorkbenchPage from './pages/WorkbenchPage'
import ValuerPage from './pages/ValuerPage'
import VoicePage from './pages/VoicePage'

export default function App() {
  const [session, setS] = useState<Session | null>(getSession())
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const login = (s: Session) => {
    setSession(s)
    setS(s)
    navigate(homeFor(s))
  }
  const logout = () => {
    setSession(null)
    setS(null)
    navigate('/login')
  }
  const home = homeFor(session)

  return (
    <div className="min-h-screen">
      <header className="border-b border-brand-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-5 py-3">
          <Link to={home} className="flex items-center gap-3">
            <span className="rounded-lg bg-brand-700 px-2.5 py-1 text-sm font-bold tracking-wider text-white">NIRNAY</span>
            <span className="hidden text-sm font-medium text-brand-900 sm:inline">Home Loan &amp; LAP Application</span>
          </Link>
          {session && (
            <div className="flex items-center gap-4 text-sm">
              {isStaff(session) ? <><Link className="font-medium text-brand-700" to="/dashboard">Dashboard</Link><Link className="font-medium text-brand-700" to="/queue">Workbench</Link><Link className="font-medium text-brand-700" to="/policy">Policy</Link><Link className="font-medium text-brand-700" to="/reports">Reports</Link><Link className="font-medium text-brand-700" to="/monitoring">Monitoring</Link></> : isValuer(session) ? <Link className="font-medium text-brand-700" to="/valuer">Assignments</Link> : <Link className="font-medium text-brand-700" to="/my">My applications</Link>}
              {!isStaff(session) && !isValuer(session) && <NotificationBell key={session.userId} />}
              <span className="hidden text-slate-500 sm:inline">{session.userId} · {session.role}</span>
              <button onClick={logout} className="font-medium text-slate-600 hover:text-brand-700">Sign out</button>
            </div>
          )}
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-5 py-8">
        <Routes>
          <Route path="/login" element={<Login onLogin={login} />} />
          <Route path="/my" element={session ? <MyApplications /> : <Navigate to="/login" />} />
          <Route path="/voice" element={session && !isStaff(session) && !isValuer(session) ? <VoicePage /> : <Navigate to={home} />} />
          <Route path="/applications/:id" element={session ? <ApplicationPage /> : <Navigate to="/login" />} />
          <Route path="/applications/:id/passport" element={session ? <PassportPage /> : <Navigate to="/login" />} />
          <Route path="/sim/aa/:handle" element={session ? <AaSimulator /> : <Navigate to="/login" />} />
          <Route path="/valuer" element={isValuer(session) ? <ValuerPage /> : <Navigate to={home} />} />
          <Route path="/queue" element={isStaff(session) ? <WorkbenchPage /> : <Navigate to={home} />} />
          <Route path="/policy" element={isStaff(session) ? <PolicyPage /> : <Navigate to={home} />} />
          <Route path="/reports" element={isStaff(session) ? <ReportsPage /> : <Navigate to={home} />} />
          <Route path="/monitoring" element={isStaff(session) ? <MonitoringPage /> : <Navigate to={home} />} />
          <Route path="/dashboard" element={isStaff(session) ? <DashboardPage /> : <Navigate to={home} />} />
          <Route path="*" element={<Navigate to={home} />} />
        </Routes>
      </main>
      {session && !isValuer(session) && pathname !== '/voice' && <SaathiChat key={session.userId} />}
    </div>
  )
}
