// The server address typed by the user. On the local network the server speaks plain http; from outside (the tunnel
// address from Settings → Remote access) only https is accepted, so a password never crosses the internet unencrypted.
// Parsed by hand: React Native's URL class does not implement `hostname`.

/** Names and addresses that cannot be reached from the internet. */
export function isLocalHost(host: string): boolean {
  const h = host.toLowerCase()
  if (h.startsWith('[')) return /^\[(::1\]|f[cd][0-9a-f]{2}:|fe[89ab][0-9a-f]:)/.test(h)
  const ip = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(h)
  if (ip) {
    const [a, b] = [Number(ip[1]), Number(ip[2])]
    return a === 10 || a === 127 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 169 && b === 254) || (a === 100 && b >= 64 && b <= 127)
  }
  return !h.includes('.') || h.endsWith('.local') || h.endsWith('.lan')
}

export function normalizeBase(raw: string): string {
  const text = raw.trim()
  if (!text) throw new Error('Enter the Sentinel server address')
  const match = /^(?:(https?):\/\/)?(\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+)(:\d{1,5})?(\/[^\s?#]*)?$/i.exec(text)
  if (!match) throw new Error('That does not look like a valid server address')
  const [, scheme, host, port = '', path = ''] = match
  const local = isLocalHost(host)
  const protocol = scheme?.toLowerCase() ?? (local ? 'http' : 'https')
  if (protocol === 'http' && !local) throw new Error('An address outside your network must start with https://')
  const value = `${protocol}://${host}${port}${path}`.replace(/\/+$/, '')
  return /\/api\/v1$/i.test(value) ? value : `${value}/api/v1`
}
