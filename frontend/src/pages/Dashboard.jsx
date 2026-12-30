import { useEffect, useState } from 'react'
import {
  GitBranch, Workflow, Bot, CheckCircle, Clock,
  TrendingUp, Activity, Zap, ArrowRight, Star
} from 'lucide-react'
import { AreaChart, Area, ResponsiveContainer, Tooltip } from 'recharts'
import { Link } from 'react-router-dom'
import KPICard from '../components/KPICard'
import WorkflowPipeline from '../components/WorkflowPipeline'
import useAppStore from '../stores/appStore'
import './Dashboard.css'
import '../components/KPICard.css'

const STATUS_BADGE = {
  completed: 'badge-success',
  running: 'badge-info',
  waiting_for_approval: 'badge-warning',
  failed: 'badge-error',
  queued: 'badge-muted',
}

export default function Dashboard() {
  const { user, repositories, workflows, fetchRepositories, fetchWorkflows } = useAppStore()
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    const init = async () => {
      try {
        await Promise.all([fetchRepositories(), fetchWorkflows()])
      } finally {
        setLoading(false)
      }
    }
    init()
  }, [])

  const completedWorkflows = workflows.filter(w => w.status?.toLowerCase() === 'completed').length
  const runningWorkflows = workflows.filter(w => w.status?.toLowerCase() === 'running').length

  const scores = workflows.map(w => w.result?.review_result?.overall_score).filter(Number.isFinite)
  const averageScore = scores.length ? Math.round(scores.reduce((sum, score) => sum + score, 0) / scores.length) : '–'
  const recentWorkflows = workflows.slice(0, 4)
  
  const activityData = Array.from({ length: 7 }, (_, i) => {
    const d = new Date()
    d.setDate(d.getDate() - (6 - i))
    const dayStr = d.toLocaleDateString('en-US', { weekday: 'short' })
    const dayDate = d.toDateString()
    
    const dayWfs = workflows.filter(w => new Date(w.created_at).toDateString() === dayDate)
    return {
      day: dayStr,
      workflows: dayWfs.length,
      bugs: dayWfs.filter(w => w.type === 'bug_fix').length
    }
  })

  const latestWorkflow = workflows[0]
  let latestCompletedSteps = []
  let latestCurrentAgent = ''
  if (latestWorkflow && latestWorkflow.result) {
      latestCompletedSteps = latestWorkflow.result.completed_steps || []
      const status = latestWorkflow.status?.toLowerCase() || ''
      if (status === 'running') latestCurrentAgent = latestWorkflow.current_agent || ''
      if (status.startsWith('routing_to_')) {
          latestCurrentAgent = status.replace('routing_to_', '')
      }
      if (['completed', 'failed', 'rejected', 'waiting_for_approval'].includes(status)) {
          latestCurrentAgent = ''
      }
  }

  return (
    <div className="dashboard animate-fade-up">
      {/* Hero Header */}
      <div className="dashboard-hero">
        <div className="hero-text">
          <h1>
            Welcome back, <span className="gradient-text">{user?.full_name?.split(' ')[0] || user?.username || 'Developer'}</span> 👋
          </h1>
          <p className="hero-subtitle">
            Recent repository and workflow activity.
            {runningWorkflows > 0 && ` ${runningWorkflows} workflow${runningWorkflows > 1 ? 's' : ''} running.`}
          </p>
        </div>
        <div className="hero-actions">
          <Link to="/workflows" className="btn btn-primary">
            <Zap size={16} />
            New Workflow
          </Link>
          <Link to="/repositories" className="btn btn-secondary">
            <GitBranch size={16} />
            Add Repository
          </Link>
        </div>
      </div>

      {/* KPI Row */}
      <div className="grid-4" style={{ marginBottom: '2rem' }}>
        <KPICard
          title="Repositories"
          value={loading ? '–' : repositories.length}
          subtitle="Connected repos"
          icon={GitBranch}
          color="#6366f1"
          loading={loading}
        />
        <KPICard
          title="Recent workflows"
          value={loading ? '–' : workflows.length}
          subtitle={`${completedWorkflows} completed`}
          icon={Workflow}
          color="#06b6d4"
          loading={loading}
        />
        <KPICard
          title="Running workflows"
          value={loading ? "–" : runningWorkflows}
          subtitle="In recent results"
          icon={Bot}
          color="#10b981"
        />
        <KPICard
          title="Avg Review Score"
          value={loading ? "–" : averageScore}
          subtitle={scores.length + " recent AI reviews"}
          icon={Star}
          color="#f59e0b"
        />
      </div>

      {/* Main Grid */}
      <div className="dashboard-main-grid">
        {/* Activity Chart */}
        <div className="card chart-card">
          <div className="card-header-row">
            <div>
              <h3>Workflow Activity</h3>
              <p className="text-muted">Last 7 days within loaded workflows</p>
            </div>
            <span className="badge badge-info">
              <Activity size={12} />
              Snapshot
            </span>
          </div>
          <ResponsiveContainer width="100%" height={180}>
            <AreaChart data={activityData}>
              <defs>
                <linearGradient id="wfGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#6366f1" stopOpacity={0.3} />
                  <stop offset="95%" stopColor="#6366f1" stopOpacity={0} />
                </linearGradient>
                <linearGradient id="bugGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#06b6d4" stopOpacity={0.3} />
                  <stop offset="95%" stopColor="#06b6d4" stopOpacity={0} />
                </linearGradient>
              </defs>
              <Tooltip
                contentStyle={{ background: '#13131f', border: '1px solid #2a2a42', borderRadius: '8px', color: '#f1f1f8' }}
              />
              <Area type="monotone" dataKey="workflows" stroke="#6366f1" strokeWidth={2} fill="url(#wfGrad)" name="Workflows" />
              <Area type="monotone" dataKey="bugs" stroke="#06b6d4" strokeWidth={2} fill="url(#bugGrad)" name="Bug fix requests" />
            </AreaChart>
          </ResponsiveContainer>
          <div className="chart-legend">
            <span className="legend-item"><span className="legend-dot" style={{ background: '#6366f1' }} />Workflows</span>
            <span className="legend-item"><span className="legend-dot" style={{ background: '#06b6d4' }} />Bug fix requests</span>
          </div>
        </div>

        {/* Recent Workflows */}
        <div className="card">
          <div className="card-header-row">
            <h3>Recent Workflows</h3>
            <Link to="/workflows" className="btn btn-ghost btn-sm">
              View all <ArrowRight size={14} />
            </Link>
          </div>
          <div className="recent-list">
            {recentWorkflows.length === 0 ? (
                <p className="text-muted" style={{ padding: '1rem' }}>No workflows yet.</p>
            ) : recentWorkflows.map(wf => (
              <div key={wf.id} className="recent-item">
                <div className="recent-item-info">
                  <span className={`badge ${STATUS_BADGE[wf.status?.toLowerCase()] || 'badge-muted'}`}>
                    {wf.status.replace('_', ' ')}
                  </span>
                  <p className="recent-task">{wf.task_description || 'No description'}</p>
                  <p className="recent-meta">
                    <GitBranch size={12} />
                    {new Date(wf.created_at).toLocaleString()}
                  </p>
                </div>
                {wf.result?.review_result?.overall_score && (
                  <div className="recent-score">
                    <span>{wf.result.review_result.overall_score}</span>
                    <span className="score-label">score</span>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Agent Pipeline Demo */}
      <div className="card pipeline-showcase">
        <div className="card-header-row">
          <div>
            <h3>Agent Pipeline</h3>
            <p className="text-muted">Latest workflow snapshot</p>
          </div>
          <Link to="/agents" className="btn btn-secondary btn-sm">
            Manage Agents <ArrowRight size={14} />
          </Link>
        </div>
        <WorkflowPipeline
          completedSteps={latestCompletedSteps}
          currentAgent={latestCurrentAgent}
          errors={latestWorkflow?.result?.errors || []}
        />
        <div className="pipeline-status-row">
          <span className={`badge ${latestCurrentAgent ? 'badge-info' : 'badge-muted'}`}>
            {latestCurrentAgent && <span className="dot dot-info animate-pulse-ring" />}
            {latestCurrentAgent ? `${latestCurrentAgent} agent is running` : (latestWorkflow ? `Status: ${latestWorkflow.status.replace('_', ' ')}` : 'No active workflows')}
          </span>
          {latestWorkflow && (
              <span className="text-muted" style={{ fontSize: '0.8125rem' }}>
                {latestCompletedSteps.length} steps recorded
              </span>
          )}
        </div>
      </div>
    </div>
  )
}
