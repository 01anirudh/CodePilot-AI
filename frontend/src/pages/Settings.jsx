import { useEffect, useState } from 'react'
import { taskApi } from '../services/api'
import './Settings.css'

export default function Settings() {
  const [health, setHealth] = useState(null)
  const [error, setError] = useState(false)

  useEffect(() => {
    let active = true
    taskApi.health().then(({ data }) => {
      if (active) setHealth(data)
    }).catch(() => {
      if (active) setError(true)
    })
    return () => { active = false }
  }, [])

  return (
    <div className="settings-page animate-fade-up">
      <div className="page-header"><h1>Settings</h1></div>
      <div className="settings-form">
        <section className="settings-section card">
          <h3>Service status</h3>
          {error ? <p role="alert">Service status unavailable</p> : !health ? <p>Checking services…</p> :
            <dl>{['database', 'redis', 'qdrant'].map(name => (
              <div key={name}><dt>{name}</dt><dd>{health[name]}</dd></div>
            ))}</dl>}
          <p className="text-muted">This check covers storage and the broker. Worker and provider availability are checked during a run.</p>
        </section>
        <section className="settings-section card">
          <h3>Provider credentials</h3>
          <p>Model and repository credentials are managed on the server. Ask the operator to configure your account for repository access.</p>
          <p className="text-muted">The current workflow generates test drafts. Publication is blocked when executed tests are required.</p>
        </section>
      </div>
    </div>
  )
}
