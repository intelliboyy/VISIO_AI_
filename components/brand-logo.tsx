/* The Visio-IT VMS mark (public/logo.png). One component for every place the brand appears.
   A plain <img>: images are unoptimized and the desktop build is a static export served from the site root. */
export function BrandLogo({ size = 24, className, withText = false, decorative = false }: { size?: number; className?: string; withText?: boolean; decorative?: boolean }) {
  // With visible text next to it the image is decorative (one accessible name per mark); alone it carries the name.
  const quiet = withText || decorative
  const img = <img src="/logo.png" alt={quiet ? '' : 'Visio-IT VMS'} aria-hidden={quiet ? true : undefined} width={size} height={size} className={className ? `brand-logo ${className}` : 'brand-logo'} draggable={false} />
  return withText ? <span className="brand-logo-lockup">{img}<span>Visio-IT <b>VMS</b></span></span> : img
}
