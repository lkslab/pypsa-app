import { Component, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"

/**
 * Keeps the shell alive when a view throws. ECharts throws on data it
 * dislikes, and an unmounted React tree takes the tabs with it. The
 * exception text sits behind a disclosure since it's developer detail, not
 * something every user needs to see. A changed `resetKey` clears a caught
 * error, so a boundary keyed by location retries on navigation.
 */
export class ErrorBoundary extends Component<
  {
    children: ReactNode
    resetKey?: unknown
    /** Replaces the default disclosure; `reset` clears the caught error. */
    fallback?: (error: Error, reset: () => void) => ReactNode
  },
  { error: Error | null; resetKey?: unknown }
> {
  state: { error: Error | null; resetKey?: unknown } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  static getDerivedStateFromProps(
    props: { resetKey?: unknown },
    state: { error: Error | null; resetKey?: unknown },
  ) {
    if (props.resetKey !== state.resetKey) return { error: null, resetKey: props.resetKey }
    return null
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children

    const reset = () => this.setState({ error: null })
    return this.props.fallback ? (
      this.props.fallback(error, reset)
    ) : (
      <ErrorDisclosure error={error} reset={reset} />
    )
  }
}

/** The default fallback: a plain line, the exception text behind a disclosure, a reload. */
export function ErrorDisclosure({ error, reset }: { error: Error; reset: () => void }) {
  return (
    <div className="flex h-full flex-col items-start gap-3 p-6">
      <p className="text-sm">This view could not be displayed.</p>
      <Collapsible>
        <CollapsibleTrigger render={<Button variant="ghost" size="sm" className="-ml-3" />}>
          Show details
        </CollapsibleTrigger>
        <CollapsibleContent>
          <pre className="font-mono text-xs whitespace-pre-wrap text-muted-foreground">
            {error.message}
          </pre>
        </CollapsibleContent>
      </Collapsible>
      <Button variant="outline" size="sm" onClick={reset}>
        Reload view
      </Button>
    </div>
  )
}
