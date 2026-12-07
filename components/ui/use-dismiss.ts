'use client'

// Shared behaviour for popovers and dialogs: Escape, press-outside, focus return.
import { useEffect, useRef } from 'react'

/** Close a popover on Escape or a press outside the returned ref. */
export function useDismiss<T extends HTMLElement>(open: boolean, close: () => void) {
  const ref = useRef<T>(null)
  const closeRef = useRef(close)
  closeRef.current = close
  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.stopPropagation(); closeRef.current() } }
    const onPress = (event: PointerEvent) => { if (!ref.current?.contains(event.target as Node)) closeRef.current() }
    window.addEventListener('keydown', onKey, true)
    document.addEventListener('pointerdown', onPress, true)
    return () => { window.removeEventListener('keydown', onKey, true); document.removeEventListener('pointerdown', onPress, true) }
  }, [open])
  return ref
}

const stack: { close: () => void }[] = []

/**
 * Modal dialog behaviour: Escape closes only the top-most open dialog, and focus returns to whatever opened it.
 * Elements marked `data-keeps-escape` (the drawing canvas) handle Escape themselves.
 */
export function useDialog(close: () => void, open = true) {
  const closeRef = useRef(close)
  closeRef.current = close
  useEffect(() => {
    if (!open) return
    const opener = document.activeElement as HTMLElement | null
    const entry = { close: () => closeRef.current() }
    stack.push(entry)
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || stack[stack.length - 1] !== entry) return
      if (event.target instanceof Element && event.target.closest('[data-keeps-escape]')) return
      event.preventDefault()
      event.stopImmediatePropagation()
      entry.close()
    }
    window.addEventListener('keydown', onKey, true)
    return () => {
      window.removeEventListener('keydown', onKey, true)
      stack.splice(stack.indexOf(entry), 1)
      if (opener?.isConnected) opener.focus()
    }
  }, [open])
}

/** True while any modal dialog is open (page-level keyboard shortcuts stay quiet). */
export const dialogOpen = () => stack.length > 0

/** True when a key press belongs to a form control, so single-letter shortcuts must ignore it. */
export function isTypingTarget(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest('input, textarea, select, [contenteditable="true"]'))
}
