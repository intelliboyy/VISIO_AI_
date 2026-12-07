'use client'

// Last resort: the shell itself failed. It replaces the root layout, so it brings its own document and styles.
export default function GlobalError({ error }: { error: Error }) {
  return <html lang="en"><body style={{ margin: 0, minHeight: '100vh', display: 'grid', placeItems: 'center', background: '#070a0e', color: '#f0f4f8', font: '14px system-ui, sans-serif' }}>
    <div role="alert" style={{ textAlign: 'center', padding: 24 }}><h1 style={{ fontSize: 18 }}>Visio-IT VMS could not display this screen</h1><p style={{ color: '#94a3b8' }}>{error.message || 'Unexpected error'}</p>
      <button type="button" onClick={() => window.location.assign('/')} style={{ padding: '8px 16px', borderRadius: 6, border: 0, background: '#38bdf8', color: '#071116', fontWeight: 600, cursor: 'pointer' }}>Reload</button></div>
  </body></html>
}
