import { describe, expect, it } from 'vitest'
import { emailListError, normalizeEmail, parseEmailList } from './emails'

describe('normalizeEmail', () => {
  it('lowercases and trims plain addresses', () => expect(normalizeEmail('  Ops@Example.COM ')).toBe('ops@example.com'))
  it.each(['', 'nope', 'a@b', 'a b@example.com', 'Name <a@example.com>', 'a@example.com\r\nBcc: b@example.com', 'a@@example.com', '"a"@example.com'])(
    'refuses %j', (v) => expect(normalizeEmail(v)).toBeNull())
})

describe('parseEmailList', () => {
  it('splits on commas, semicolons and whitespace and drops duplicates', () => {
    expect(parseEmailList('a@example.com, B@example.com;a@EXAMPLE.com\n c@example.com').emails).toEqual(['a@example.com', 'b@example.com', 'c@example.com'])
  })
  it('reports invalid entries and the 20 address limit', () => {
    expect(parseEmailList('a@example.com, oops').invalid).toEqual(['oops'])
    const many = Array.from({ length: 21 }, (_, i) => `u${i}@example.com`).join(',')
    expect(parseEmailList(many).tooMany).toBe(true)
    expect(parseEmailList(many.split(',').slice(0, 20).join(',')).tooMany).toBe(false)
  })
  it('treats an empty field as an empty list', () => expect(parseEmailList('  ').emails).toEqual([]))
})

describe('emailListError', () => {
  it('is empty for a valid list and explains the problem otherwise', () => {
    expect(emailListError('a@example.com')).toBe('')
    expect(emailListError('a@example.com, bad')).toContain('bad')
    expect(emailListError(Array.from({ length: 21 }, (_, i) => `u${i}@example.com`).join(','))).toContain('20')
  })
})
