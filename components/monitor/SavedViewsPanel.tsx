'use client'

import { useState } from 'react'
import { Bookmark, Check, Pencil, Star, Trash2 } from 'lucide-react'
import type { SavedView } from '@/lib/stores/wall-store'

interface SavedViewsPanelProps {
  views: SavedView[]
  onLoad: (id: string) => void
  onRename: (id: string, name: string) => void
  onDelete: (id: string) => void
  onPin: (id: string) => void
  onDefault: (id: string) => void
}

export default function SavedViewsPanel({ views, onLoad, onRename, onDelete, onPin, onDefault }: SavedViewsPanelProps) {
  const [editingId, setEditingId] = useState<string | null>(null)
  const [draft, setDraft] = useState('')

  const commitRename = () => {
    const name = draft.trim()
    if (editingId && name) onRename(editingId, name)
    setEditingId(null)
  }

  return <details className="wall-saved-views">
    <summary><Bookmark />Saved views <span>{views.length}</span></summary>
    <div className="saved-views-popover">
      <div className="saved-views-heading"><b>Saved layouts</b><small>{views.length} view{views.length === 1 ? '' : 's'}</small></div>
      {views.length ? [...views].sort((a, b) => Number(b.isPinned) - Number(a.isPinned) || Number(b.isDefault) - Number(a.isDefault)).map((view) => <div className="saved-view-row" key={view.id}>
        <div className="saved-view-main">
          {editingId === view.id ? <input autoFocus aria-label={`Rename ${view.name}`} value={draft} maxLength={40} onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') commitRename(); if (event.key === 'Escape') setEditingId(null) }} onBlur={commitRename} /> : <button className="saved-view-load" onClick={() => onLoad(view.id)}>{view.name}</button>}
          <small>{view.layout.startsWith('custom:') ? 'Custom layout' : view.layout} {view.isDefault ? '· Default' : ''}</small>
        </div>
        <div className="saved-view-actions">
          <button type="button" title={view.isPinned ? 'Unpin view' : 'Pin view'} aria-label={view.isPinned ? `Unpin ${view.name}` : `Pin ${view.name}`} className={view.isPinned ? 'is-active' : ''} onClick={() => onPin(view.id)}><Bookmark /></button>
          <button type="button" title={view.isDefault ? 'Default view' : 'Set as default'} aria-label={view.isDefault ? `${view.name} is default` : `Set ${view.name} as default`} className={view.isDefault ? 'is-active' : ''} onClick={() => onDefault(view.id)}><Star /></button>
          <button type="button" title="Rename view" aria-label={`Rename ${view.name}`} onClick={() => { setDraft(view.name); setEditingId(view.id) }}><Pencil /></button>
          <button type="button" title="Delete view" aria-label={`Delete ${view.name}`} onClick={() => onDelete(view.id)}><Trash2 /></button>
        </div>
      </div>) : <p className="saved-views-empty">Save a wall layout to find it here.</p>}
      <div className="saved-views-footnote"><Check />Views are saved in this browser.</div>
    </div>
  </details>
}
