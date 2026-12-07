// App URLs that carry an id. Query parameters (not dynamic path segments) so the UI can be exported as static files
// and served by the backend itself (Windows desktop build: one origin, no Node.js at runtime).
export const sessionHref = (id: string) => `/analytics/session/?id=${encodeURIComponent(id)}`
