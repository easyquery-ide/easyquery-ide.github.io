import { useEffect, useRef, useState, type FormEvent } from 'react'
import { message, request } from '../lib/api'

type Column = { name: string; type: string }
type Point = { category: unknown; value: string | null; rows: number }
type Chart = { row_count: number; truncated: boolean; points: Point[] }

function categoryText(value: unknown): string {
  if (value === null) return '(null)'
  return typeof value === 'string' ? value : JSON.stringify(value)
}

export default function ResultChart({ base, jobId, schema }: { base: string; jobId: string; schema: Column[] }) {
  const [group, setGroup] = useState('0')
  const [aggregation, setAggregation] = useState<'count' | 'sum'>('count')
  const [chartType, setChartType] = useState<'bar' | 'line' | 'area'>('bar')
  const [valueColumn, setValueColumn] = useState('0')
  const [chart, setChart] = useState<Chart | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])

  async function draw(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !schema.length) return
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    setError('')
    setChart(null)
    try {
      const data = await request<Chart>(`${base}/queries/${encodeURIComponent(jobId)}/chart`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          group_index: Number(group),
          aggregation,
          ...(aggregation === 'sum' ? { value_index: Number(valueColumn) } : {}),
        }),
        signal: controller.signal,
      })
      if (!controller.signal.aborted) setChart(data)
    } catch (err) {
      if (!controller.signal.aborted) setError(message(err))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (pending.current === controller) pending.current = null
    }
  }

  const numeric = chart?.points.map((point) => point.value === null ? 0 : Number(point.value)) ?? []
  const drawable = numeric.every(Number.isFinite)
  const magnitude = Math.max(0, ...numeric.map(Math.abs))
  const scaled = numeric.map((value) => magnitude ? value / magnitude : 0)
  const minimum = Math.min(0, ...scaled)
  const maximum = Math.max(0, ...scaled)
  const span = maximum - minimum || 1
  const position = (value: number) => 200 + ((value - minimum) / span) * 360
  const zero = position(0)
  const x = (index: number) => 20 + index * 540 / Math.max(1, numeric.length - 1)
  const y = (value: number) => 250 - ((value - minimum) / span) * 220
  const segments: { index: number; value: number }[][] = []
  chart?.points.forEach((point, index) => {
    if (point.value === null) return
    if (index === 0 || chart.points[index - 1].value === null) segments.push([])
    segments[segments.length - 1].push({ index, value: scaled[index] })
  })

  return (
    <div className="result-chart">
      <p>Chart the captured snapshot, not the source table. No SQL is rerun; at most 100 groups are supported.</p>
      <form className="workspace-toolbar" onSubmit={(event) => void draw(event)}>
        <label>Group column <select value={group} disabled={busy || !schema.length} onChange={(event) => { setGroup(event.target.value); setChart(null) }}>
          {schema.map((column, index) => <option key={index} value={index}>{index + 1}: {column.name} ({column.type})</option>)}
        </select></label>
        <label>Aggregation <select value={aggregation} disabled={busy} onChange={(event) => { setAggregation(event.target.value === 'sum' ? 'sum' : 'count'); setChart(null) }}>
          <option value="count">Count rows</option><option value="sum">Sum numeric values</option>
        </select></label>
        {aggregation === 'sum' && <label>Value column <select value={valueColumn} disabled={busy || !schema.length} onChange={(event) => { setValueColumn(event.target.value); setChart(null) }}>
          {schema.map((column, index) => <option key={index} value={index}>{index + 1}: {column.name} ({column.type})</option>)}
        </select></label>}
        <button type="submit" disabled={busy || !schema.length}>{busy ? 'Drawing…' : 'Draw chart'}</button>
      </form>
      {error && <p role="alert">{error}</p>}
      {chart && <>
        <label>Chart type <select value={chartType} onChange={(event) => {
          const value = event.target.value
          if (value === 'bar' || value === 'line' || value === 'area') setChartType(value)
        }}><option value="bar">Bar</option><option value="line">Line</option><option value="area">Area</option></select></label>
        <p>{chart.row_count} captured rows{chart.truncated ? ' · partial result (limit reached)' : ''}. Chart positions are approximate; exact values are in the table. Line and area charts follow first-seen group order.</p>
        {chart.points.length === 0 ? <p>No captured rows to chart.</p> : drawable ? (
          <div className="result-chart-plot">
            {chartType === 'bar' ? <svg role="img" aria-label="Snapshot chart" viewBox={`0 0 580 ${chart.points.length * 28 + 8}`}>
              <line x1={zero} x2={zero} y1="0" y2={chart.points.length * 28} stroke="currentColor" />
              {chart.points.map((point, index) => {
                const text = categoryText(point.category)
                const x = position(scaled[index])
                return <g key={index}>
                  <text x="0" y={index * 28 + 17}>{text.length > 25 ? `${text.slice(0, 24)}…` : text}<title>{text}</title></text>
                  {point.value !== null && <rect x={Math.min(x, zero)} y={index * 28 + 5} width={Math.abs(x - zero)} height="16" fill="var(--accent)">
                    <title>{text}: {point.value ?? 'null'}</title>
                  </rect>}
                </g>
              })}
            </svg> : <svg role="img" aria-label="Snapshot chart" viewBox="0 0 580 280">
              <line x1="20" x2="560" y1={y(0)} y2={y(0)} stroke="currentColor" />
              {segments.map((segment, index) => {
                const points = segment.map((point) => `${x(point.index)},${y(point.value)}`).join(' ')
                return <g key={index}>
                  {chartType === 'area' && segment.length > 1 && <polygon
                    points={`${x(segment[0].index)},${y(0)} ${points} ${x(segment[segment.length - 1].index)},${y(0)}`}
                    fill="var(--accent)" opacity="0.2"
                  />}
                  <polyline points={points} fill="none" stroke="var(--accent)" strokeWidth="2" />
                  {segment.map((point) => <circle key={point.index} cx={x(point.index)} cy={y(point.value)} r="3" fill="var(--accent)">
                    <title>{categoryText(chart.points[point.index].category)}: {chart.points[point.index].value}</title>
                  </circle>)}
                </g>
              })}
            </svg>}
          </div>
        ) : <p>Values are outside the chart's display range; see the exact values below.</p>}
        <table className="results-fields">
          <thead><tr><th scope="col">Group</th><th scope="col">{aggregation === 'sum' ? 'Sum' : 'Count'}</th><th scope="col">Rows</th></tr></thead>
          <tbody>{chart.points.map((point, index) => <tr key={index}><td>{categoryText(point.category)}</td><td>{point.value ?? 'null'}</td><td>{point.rows}</td></tr>)}</tbody>
        </table>
      </>}
    </div>
  )
}
