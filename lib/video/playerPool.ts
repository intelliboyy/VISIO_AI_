export interface PoolPriority {
  visible: boolean
  onCurrentPage: boolean
  focused: boolean
  hovered: boolean
  area: number
  order: number
}

type Listener = () => void

export class PlayerPool {
  private budget: number
  private entries = new Map<string, PoolPriority>()
  private liveIds = new Set<string>()
  private listeners = new Set<Listener>()

  constructor(budget = 16) {
    this.budget = Math.max(1, budget)
  }

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  getSnapshot = (): ReadonlySet<string> => this.liveIds

  setBudget(budget: number): void {
    this.budget = Math.max(1, Math.min(25, Math.floor(budget)))
    this.reconcile()
  }

  register(id: string, initial: PoolPriority): () => void {
    this.entries.set(id, initial)
    this.reconcile()
    return () => {
      this.entries.delete(id)
      this.reconcile()
    }
  }

  update(id: string, priority: PoolPriority): void {
    if (!this.entries.has(id)) return
    this.entries.set(id, priority)
    this.reconcile()
  }

  private reconcile(): void {
    const next = new Set([...this.entries.entries()]
      .filter(([, entry]) => entry.visible && entry.onCurrentPage)
      .sort(([, a], [, b]) => Number(b.focused) - Number(a.focused) || Number(b.hovered) - Number(a.hovered) || b.area - a.area || a.order - b.order)
      .slice(0, this.budget)
      .map(([id]) => id))
    if (next.size === this.liveIds.size && [...next].every((id) => this.liveIds.has(id))) return
    this.liveIds = next
    this.listeners.forEach((listener) => listener())
  }
}

export const playerPool = new PlayerPool(16)
