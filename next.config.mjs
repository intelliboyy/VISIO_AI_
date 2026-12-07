// VMS_STATIC_EXPORT=1 → static files in out/ (Windows desktop build: the backend serves them, one origin, no Node.js
// at runtime). Rewrites are dev-only: in the export, /api/v1 and /ws/v1 are already the same origin.
const staticExport = process.env.VMS_STATIC_EXPORT === '1'
if (staticExport) {
  // The desktop app always talks to its own backend (never the built-in mock data) and stays on this PC (no STUN/TURN).
  process.env.NEXT_PUBLIC_USE_MOCK = 'false'
  process.env.NEXT_PUBLIC_ICE_SERVERS = ''
  process.env.NEXT_PUBLIC_DESKTOP = '1'                // no web analytics in the desktop app
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  typescript: {
    ignoreBuildErrors: false,
  },
  images: {
    unoptimized: true,
  },
  experimental: {
    agentUpgrade: "security",
  },
  ...(staticExport
    ? { output: 'export', trailingSlash: true, distDir: 'out' }   // export folder; separate from .next, so it never clobbers `next dev`
    : {
        // Demo backend (FastAPI). Same-origin proxy so the browser never needs CORS for the API.
        async rewrites() {
          const backend = process.env.VMS_BACKEND_URL ?? 'http://127.0.0.1:8000'
          return [
            { source: '/api/v1/:path*', destination: `${backend}/api/v1/:path*` },
            { source: '/ws/v1', destination: `${backend}/ws/v1` }, // WebSocket (if the dev server proxies upgrades)
            { source: '/legal/:path*', destination: `${backend}/legal/:path*` },   // licences / notices
          ]
        },
      }),
}

export default nextConfig
