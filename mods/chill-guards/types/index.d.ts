/** Context watermark levels already announced this session (survives hot reload). */
export type ChillGuardsWatermark = {
  /** Levels toasted: 50/60, and ≥70 bands toasted instead of blocked (fresh handover). */
  toasted: number[]
  /** ≥70 bands that already blocked a Stop. */
  blocked: number[]
}

declare module 'claude-code' {
  interface PluginState {
    'chill-guards': { watermark: ChillGuardsWatermark }
  }
}
