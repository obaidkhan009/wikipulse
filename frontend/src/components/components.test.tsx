import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { makeEdit, makeFlag } from '../state.test'
import LiveFeed from './LiveFeed'
import { FlaggedEdits, TopPages } from './Panels'
import { trimLeadingEmpty } from './Sparkline'
import type { Stats } from '../types'

afterEach(cleanup)

// Two comments from the supplied sample_events.jsonl (lines 1209 and 1730).
const XSS_SCRIPT = '<script>alert("xss")</script> Updated description of the article.'
const XSS_IMG = '<img src=x onerror=alert("xss")> Minor formatting changes.'

describe('LiveFeed', () => {
  it('shows attack text from the sample as plain text, never as HTML', () => {
    const { container } = render(
      <LiveFeed
        edits={[makeEdit('a', { comment: XSS_SCRIPT }), makeEdit('b', { title: XSS_IMG })]}
        flaggedKeys={new Set()}
      />,
    )
    expect(screen.getByText(XSS_SCRIPT)).toBeTruthy()
    expect(screen.getByText(XSS_IMG)).toBeTruthy()
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
  })

  it('marks flagged edits with an icon and text, not just colour', () => {
    const { container } = render(<LiveFeed edits={[makeEdit('a'), makeEdit('b')]} flaggedKeys={new Set(['b'])} />)
    const rows = container.querySelectorAll('li')
    expect(rows[0].className).toBe('')
    expect(rows[1].className).toBe('flagged')
    expect(rows[1].textContent).toContain('⚠')
    expect(rows[1].textContent).toContain('Flagged')
  })

  it('only links to https URLs', () => {
    render(<LiveFeed edits={[makeEdit('a', { title: 'Safe' }), makeEdit('b', { title: 'Unsafe', title_url: 'javascript:alert(1)' })]} flaggedKeys={new Set()} />)
    expect(screen.getByText('Safe').closest('a')?.getAttribute('href')).toBe('https://en.wikipedia.org/wiki/a')
    expect(screen.getByText('Unsafe').closest('a')).toBeNull()
  })

  it('handles missing title, user and size change', () => {
    render(<LiveFeed edits={[makeEdit('a', { title: null, user: null, delta: null, user_kind: 'unknown' })]} flaggedKeys={new Set()} />)
    expect(screen.getByText('(untitled)')).toBeTruthy()
    expect(screen.getByText(/by \(unknown\)/)).toBeTruthy()
  })

  it('shows a waiting message with no edits', () => {
    render(<LiveFeed edits={[]} flaggedKeys={new Set()} />)
    expect(screen.getByText('Waiting for edits…')).toBeTruthy()
  })
})

describe('FlaggedEdits', () => {
  it('shows the reason, who decided it, and a diff link', () => {
    render(<FlaggedEdits flags={[makeFlag('a', { source: 'ai', reason: 'Spam links added', diff_url: 'https://en.wikipedia.org/w/index.php?diff=2&oldid=1' })]} />)
    expect(screen.getByText('Spam links added')).toBeTruthy()
    expect(screen.getByText('AI')).toBeTruthy()
    expect(screen.getByText('View diff').getAttribute('href')).toContain('diff=2')
    expect(screen.getByText('Possible vandalism (1)')).toBeTruthy()
  })
})

describe('TopPages', () => {
  it('lists pages with counts and marks rising ones in text', () => {
    const stats = {
      filter: { wiki: '', include_bots: false, articles_only: true },
      top_pages: [
        { wiki: 'enwiki', title: 'Comet X', count: 6, url: null, rising: true },
        { wiki: 'enwiki', title: 'Mars', count: 3, url: null, rising: false },
      ],
    } as unknown as Stats
    const { container } = render(<TopPages stats={stats} />)
    const items = container.querySelectorAll('ol li')
    expect(items).toHaveLength(2)
    expect(items[0].textContent?.startsWith('1.')).toBe(true)
    expect(items[1].textContent?.startsWith('2.')).toBe(true)
    expect(items[0].textContent).toContain('rising')
    expect(items[1].textContent).not.toContain('rising')
    expect(screen.getByText('Human edits · articles · all wikis')).toBeTruthy()
  })
})

describe('trimLeadingEmpty', () => {
  const point = (t: number, count: number) => ({ t, count, human: count })
  it('drops minutes before the first edit but keeps zeros after it', () => {
    const series = [point(1, 0), point(2, 0), point(3, 5), point(4, 0), point(5, 7)]
    expect(trimLeadingEmpty(series).map((p) => p.t)).toEqual([3, 4, 5])
  })
  it('keeps at least two points so a line can be drawn', () => {
    expect(trimLeadingEmpty([point(1, 0), point(2, 0), point(3, 4)]).map((p) => p.t)).toEqual([2, 3])
    expect(trimLeadingEmpty([point(1, 0), point(2, 0), point(3, 0)])).toHaveLength(2)
  })
})
