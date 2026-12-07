import { Analytics } from '@vercel/analytics/next'
import type { Metadata, Viewport } from 'next'
// Global styles first: component stylesheets imported below must be able to refine them.
import './globals.css'
import Providers from '@/components/providers'

export const metadata: Metadata = {
  title: 'Visio-IT VMS',
  description: 'Industrial video management and AI analytics command center.',
}

export const viewport: Viewport = {
  colorScheme: 'dark light',
  themeColor: '#0a0e14',
}

// Runs before first paint so a light-theme user never sees a dark flash. Same rules as applyPreferences().
const THEME_SCRIPT = `try{var r=document.documentElement,p={};try{p=JSON.parse(localStorage.getItem('sentinel-preferences')||'{}')}catch(e){}var t=localStorage.getItem('sentinel-theme')||p.theme||'dark',d=t==='dark'||(t==='system'&&matchMedia('(prefers-color-scheme: dark)').matches);r.classList.add(d?'dark':'light');r.style.colorScheme=d?'dark':'light';if(p.accent)r.dataset.accent=p.accent;if(p.reduceMotion)r.classList.add('reduce-motion');if(p.density==='compact')r.classList.add('compact-density')}catch(e){}`

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en" suppressHydrationWarning><head><script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} /></head><body className="antialiased"><Providers>{children}</Providers>{process.env.NODE_ENV === 'production' && process.env.NEXT_PUBLIC_DESKTOP !== '1' && <Analytics />}</body></html>
}
