import { Component, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"

/**
 * Keeps the shell alive when a view throws. ECharts and Plotly both throw on
 * data they dislike, and an unmounted React tree takes the tabs with it. The
 * exception text is behind a disclosure rather than in the headline: it's
 * developer detail, not something every user needs to see.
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
      <div className="flex h-full flex-col gap-3 p-6">
        <p className="text-sm">This view could not be displayed.</p>
        <Collapsible>
          <CollapsibleTrigger render={<Button variant="ghost" size="sm" />}>
            Show details
          </CollapsibleTrigger>
          <CollapsibleContent>
            <pre className="font-mono text-xs whitespace-pre-wrap text-muted-foreground">
              {error.message}
            </pre>
          </CollapsibleContent>
        </Collapsible>
        <Button variant="outline" size="sm" onClick={() => this.setState({ error: null })}>
          Reload view
        </Button>
      </div>
    )
  }
}
