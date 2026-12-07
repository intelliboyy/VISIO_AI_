'use client'

// A camera still can take seconds (the server may have to wake the stream). The browser keeps downloading an <img>
// after it leaves the page, and a few of those use up every connection to the server, so the next screen waits.
// Emptying `src` when the element is gone aborts the download.
import { useEffect, type RefObject } from 'react'

export function useReleaseImage(ref: RefObject<HTMLImageElement | null>, present: boolean) {
  useEffect(() => {
    const image = ref.current
    if (!image) return
    // Deferred, and only when detached: React runs effects twice in development while the image stays on screen.
    return () => { queueMicrotask(() => { if (!image.isConnected && !image.complete) image.src = '' }) }
  }, [ref, present])
}
