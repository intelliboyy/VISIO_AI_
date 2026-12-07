'use client'

// Which event's evidence is open. Separate from the dialog so pages that only open it do not pull in its code.
import { create } from 'zustand'

export const useEvidence = create<{ eventId: string | null; open: (id: string) => void; close: () => void }>((set) => ({
  eventId: null, open: (eventId) => set({ eventId }), close: () => set({ eventId: null }),
}))
