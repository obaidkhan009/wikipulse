import { describe, expect, it } from 'vitest'
import { ago, formatDelta, safeUrl } from './format'

describe('formatDelta', () => {
  it('signs size changes, and a zero change has no minus sign', () => {
    expect(formatDelta(1234)).toBe('+1,234')
    expect(formatDelta(-50)).toBe('−50')
    expect(formatDelta(0)).toBe('±0')
    expect(formatDelta(null)).toBe('')
  })
})

describe('safeUrl', () => {
  it('only allows https links', () => {
    expect(safeUrl('https://en.wikipedia.org/wiki/Mars')).toBe('https://en.wikipedia.org/wiki/Mars')
    expect(safeUrl('javascript:alert(1)')).toBeUndefined()
    expect(safeUrl('http://example.com')).toBeUndefined()
    expect(safeUrl(null)).toBeUndefined()
  })
})

describe('ago', () => {
  it('reads naturally', () => {
    expect(ago(100, 102)).toBe('just now')
    expect(ago(100, 130)).toBe('30s ago')
    expect(ago(100, 400)).toBe('5 min ago')
  })
})
