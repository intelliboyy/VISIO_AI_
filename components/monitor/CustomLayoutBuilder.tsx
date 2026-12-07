'use client'

import { useMemo, useState } from 'react'
import { Check, Grid2X2, X } from 'lucide-react'
import { useDialog } from '@/components/ui/use-dismiss'
import type { CustomLayout, GridRegion } from '@/lib/stores/wall-store'

interface CustomLayoutBuilderProps {
  onClose: () => void
  onSave: (layout: CustomLayout) => void
}

interface Cell { row: number; column: number }

function rectangle(from: Cell, to: Cell): GridRegion {
  const row = Math.min(from.row, to.row)
  const column = Math.min(from.column, to.column)
  return { row, column, rowSpan: Math.abs(from.row - to.row) + 1, columnSpan: Math.abs(from.column - to.column) + 1 }
}

function covers(region: GridRegion, row: number, column: number): boolean {
  return row >= region.row && row < region.row + region.rowSpan && column >= region.column && column < region.column + region.columnSpan
}

function overlaps(a: GridRegion, b: GridRegion): boolean {
  return a.row < b.row + b.rowSpan && a.row + a.rowSpan > b.row && a.column < b.column + b.columnSpan && a.column + a.columnSpan > b.column
}

export default function CustomLayoutBuilder({ onClose, onSave }: CustomLayoutBuilderProps) {
  useDialog(onClose)
  const [name, setName] = useState('')
  const [rows, setRows] = useState(4)
  const [columns, setColumns] = useState(4)
  const [mergedRegions, setMergedRegions] = useState<GridRegion[]>([])
  const [dragStart, setDragStart] = useState<Cell | null>(null)
  const [dragEnd, setDragEnd] = useState<Cell | null>(null)
  const [message, setMessage] = useState('Drag across adjacent cells to merge them. Click a merged region to unmerge it.')

  const preview = useMemo(() => dragStart && dragEnd ? rectangle(dragStart, dragEnd) : null, [dragEnd, dragStart])
  const isTopLeft = (region: GridRegion, row: number, column: number) => region.row === row && region.column === column

  const finishDrag = (cell: Cell) => {
    if (!dragStart) return
    const region = rectangle(dragStart, cell)
    const existing = mergedRegions.find((item) => covers(item, cell.row, cell.column))
    if (region.rowSpan * region.columnSpan === 1 && existing) {
      setMergedRegions((current) => current.filter((item) => item !== existing))
      setMessage('Merged region removed.')
    } else if (region.rowSpan * region.columnSpan > 1) {
      if (mergedRegions.some((item) => overlaps(item, region))) {
        setMessage('That selection overlaps an existing merge. Unmerge it first.')
      } else {
        setMergedRegions((current) => [...current, region])
        setMessage(`${region.rowSpan} × ${region.columnSpan} cells merged.`)
      }
    }
    setDragStart(null)
    setDragEnd(null)
  }

  const save = () => {
    const cleanName = name.trim()
    if (!cleanName) return
    onSave({ id: `custom-${Date.now()}`, name: cleanName, rows, columns, mergedRegions })
  }

  return <div className="wall-dialog-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
    <section className="wall-dialog custom-layout-dialog" role="dialog" aria-modal="true" aria-labelledby="custom-layout-title">
      <header className="wall-dialog-header"><div><span className="dialog-eyebrow">MONITOR CONFIGURATION</span><h2 id="custom-layout-title">Create a custom layout</h2><p>Build a camera wall from 1 × 1 up to 12 × 12 tiles.</p></div><button className="wall-icon" type="button" aria-label="Close custom layout builder" onClick={onClose}><X /></button></header>
      <div className="custom-layout-settings"><label>Layout name<input value={name} onChange={(event) => setName(event.target.value)} maxLength={36} placeholder="e.g. North perimeter" /></label><label>Rows<input type="number" min={1} max={12} value={rows} onChange={(event) => { setRows(Math.max(1, Math.min(12, Number(event.target.value) || 1))); setMergedRegions([]) }} /></label><label>Columns<input type="number" min={1} max={12} value={columns} onChange={(event) => { setColumns(Math.max(1, Math.min(12, Number(event.target.value) || 1))); setMergedRegions([]) }} /></label><span className="custom-layout-count">{rows * columns} cells</span></div>
      <div className="custom-layout-grid-wrap"><div className="custom-layout-grid" style={{ gridTemplateColumns: `repeat(${columns}, minmax(24px, 1fr))`, gridTemplateRows: `repeat(${rows}, minmax(24px, 1fr))` }} onPointerUp={(event) => { const target = (event.target as HTMLElement).closest<HTMLElement>('[data-cell]'); const match = target?.dataset.cell?.match(/^(\d+):(\d+)$/); if (match) finishDrag({ row: Number(match[1]), column: Number(match[2]) }) }}>
        {Array.from({ length: rows * columns }, (_, index) => {
          const row = Math.floor(index / columns)
          const column = index % columns
          const region = mergedRegions.find((item) => covers(item, row, column))
          if (region && !isTopLeft(region, row, column)) return null
          const active = preview && row >= preview.row && row < preview.row + preview.rowSpan && column >= preview.column && column < preview.column + preview.columnSpan
          return <button key={`${row}:${column}`} type="button" data-cell={`${row}:${column}`} className={`custom-layout-cell${region ? ' merged' : ''}${active ? ' is-preview' : ''}`} style={region ? { gridRow: `${row + 1} / span ${region.rowSpan}`, gridColumn: `${column + 1} / span ${region.columnSpan}` } : undefined} aria-label={region ? `Merged tile, ${region.rowSpan} rows by ${region.columnSpan} columns. Click to unmerge.` : `Row ${row + 1}, column ${column + 1}`} onPointerDown={(event) => { if (event.button !== 0) return; event.preventDefault(); setDragStart({ row, column }); setDragEnd({ row, column }) }} onPointerEnter={() => { if (dragStart) setDragEnd({ row, column }) }}><span>{region ? `${region.rowSpan} × ${region.columnSpan}` : `${row + 1}.${column + 1}`}</span></button>
        })}
      </div></div>
      <p className="custom-layout-help" aria-live="polite"><Grid2X2 />{message}</p>
      <footer className="wall-dialog-footer"><button className="wall-button ghost" type="button" onClick={onClose}>Cancel</button><button className="wall-button primary" type="button" disabled={!name.trim()} onClick={save}><Check />Save layout</button></footer>
    </section>
  </div>
}
