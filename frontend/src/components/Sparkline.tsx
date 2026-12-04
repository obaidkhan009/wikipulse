import { useState } from 'react'
import { formatCount, minuteTime } from '../format'
import type { SeriesPoint } from '../types'

// One series (edits per minute over 30 minutes): a 2px line, no legend (the panel title
// names it), a hover crosshair + tooltip, and a table view for screen readers.

const W = 300
const H = 72
const PAD_TOP = 6
const PAD_BOTTOM = 4

interface Props {
  series: SeriesPoint[]
  label: string
}

/**
 * Minutes before the first edit mean "no data yet" (for example, the server just
 * started), not "nobody edited", so they aren't drawn as a flat zero line.
 */
export function trimLeadingEmpty(series: SeriesPoint[]): SeriesPoint[] {
  const first = series.findIndex((p) => p.count > 0)
  if (first === -1) return series.slice(-2)
  return series.slice(Math.min(first, series.length - 2))
}

export default function Sparkline({ series: allPoints, label }: Props) {
  const [hover, setHover] = useState<number | null>(null)
  const series = trimLeadingEmpty(allPoints)
  if (series.length < 2) return null
  const fullWindow = series.length === allPoints.length

  const max = Math.max(1, ...series.map((p) => p.count))
  const x = (i: number) => (i / (series.length - 1)) * W
  const y = (v: number) => PAD_TOP + (1 - v / max) * (H - PAD_TOP - PAD_BOTTOM)
  const line = series.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.count).toFixed(1)}`).join('')
  const last = series.length - 1

  const onMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    const ratio = (event.clientX - box.left) / box.width
    setHover(Math.max(0, Math.min(last, Math.round(ratio * last))))
  }

  const point = hover === null ? null : series[hover]
  return (
    <div className="sparkline">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`${label}: ${formatCount(series[last].count)} this minute, highest ${formatCount(max)}`}
        onPointerMove={onMove}
        onPointerLeave={() => setHover(null)}
      >
        <line className="baseline" x1="0" x2={W} y1={H - PAD_BOTTOM} y2={H - PAD_BOTTOM} />
        <path className="line" d={line} vectorEffect="non-scaling-stroke" />
        {hover !== null && (
          <line className="crosshair" x1={x(hover)} x2={x(hover)} y1="0" y2={H} vectorEffect="non-scaling-stroke" />
        )}
      </svg>
      {point && hover !== null && (
        <div
          className="sparkline-dot"
          style={{ left: `${(hover / last) * 100}%`, top: `${(y(point.count) / H) * 100}%` }}
          aria-hidden="true"
        />
      )}
      {point && hover !== null && (
        <div className="tooltip" style={{ left: `${(hover / last) * 100}%` }} role="status">
          <strong>{minuteTime(point.t)}</strong>
          {hover === last && ' (so far)'}
          <br />
          {formatCount(point.count)} edits · {formatCount(point.human)} human
        </div>
      )}
      <div className="axis">
        <span>{fullWindow ? '30 min ago' : `since ${minuteTime(series[0].t)}`}</span>
        <span>now</span>
      </div>
      <details className="table-view">
        <summary>Show as table</summary>
        <table>
          <thead>
            <tr>
              <th scope="col">Minute</th>
              <th scope="col">Edits</th>
              <th scope="col">Human</th>
            </tr>
          </thead>
          <tbody>
            {allPoints.map((p) => (
              <tr key={p.t}>
                <td>{minuteTime(p.t)}</td>
                <td>{formatCount(p.count)}</td>
                <td>{formatCount(p.human)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  )
}
