// E-mail address lists for department recipients (mirrors backend app/security/mailaddr.py).
export const MAX_EMAILS = 20
const STRICT = /^[^@\s]+@[^@\s]+\.[^@\s]+$/
// eslint-disable-next-line no-control-regex
const CONTROL = /[\u0000-\u001f\u007f]/

/** The lowercase address, or null when it is not a plain valid address (display names and control characters are refused). */
export function normalizeEmail(value: string): string | null {
  const a = value.trim()
  if (!a || a.length > 254 || CONTROL.test(a) || !STRICT.test(a) || /[<>,;"()[\]\\]/.test(a)) return null
  return a.toLowerCase()
}

export interface ParsedEmails { emails: string[]; invalid: string[]; tooMany: boolean }

/** Splits a comma / semicolon / whitespace separated list; lowercases, drops duplicates, reports the entries that are not addresses. */
export function parseEmailList(text: string, max = MAX_EMAILS): ParsedEmails {
  const emails: string[] = [], invalid: string[] = []
  for (const part of text.split(/[\s,;]+/).filter(Boolean)) {
    const a = normalizeEmail(part)
    if (a === null) invalid.push(part)
    else if (!emails.includes(a)) emails.push(a)
  }
  return { emails, invalid, tooMany: emails.length > max }
}

/** A message for the form, or '' when the text is a valid list. */
export function emailListError(text: string, max = MAX_EMAILS): string {
  const p = parseEmailList(text, max)
  if (p.invalid.length) return `Not a valid e-mail address: ${p.invalid.slice(0, 3).join(', ')}${p.invalid.length > 3 ? '…' : ''}`
  if (p.tooMany) return `At most ${max} addresses`
  return ''
}
