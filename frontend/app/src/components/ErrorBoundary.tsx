import { Component, type ReactNode } from "react"
import { Button } from "@/components/ui/button"

/**
 * Keeps the shell alive when a view throws — MapLibre, ECharts and Plotly all
 * throw on data they dislike, and an unmounted React tree takes the tabs with it.
 */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children

    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
        <p className="text-sm text-muted-foreground">
          This view failed to render: <span className="text-destructive">{error.message}</span>
        </p>
        <Button variant="outline" size="sm" onClick={() => this.setState({ error: null })}>
          Reload view
        </Button>
      </div>
    )
  }
}
