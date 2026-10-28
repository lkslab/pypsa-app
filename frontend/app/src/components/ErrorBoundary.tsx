import { Component, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"

// What Chromium, Firefox and Safari throw when a lazy chunk's file is gone.
const STALE_CHUNK =
  /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed/

/**
 * A view whose code split off before the server's frontend was rebuilt: its
 * chunk's hashed name no longer exists. `React.lazy` keeps the rejected
 * import, so only a page reload picks up the new build. Checks a wrapping
 * error's `cause` too, since loaders that rethrow keep the browser's there.
 */
function isStaleBuild(error: Error): boolean {
  return STALE_CHUNK.test(error.message) || (error.cause instanceof Error && STALE_CHUNK.test(error.cause.message))
}

/**
 * Keeps the shell alive when a view throws. ECharts throws on data it
 * dislikes, and an unmounted React tree takes the tabs with it. The
 * exception text sits behind a disclosure since it's developer detail, not
 * something every user needs to see. A view whose code a rebuild removed
 * says so and offers a reload of the app instead, since retrying the view
 * cannot help. A changed `resetKey` clears a caught error, so a boundary
 * keyed by location retries on navigation.
 */
export class ErrorBoundary extends Component<
  { children: ReactNode; resetKey?: unknown },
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

    if (isStaleBuild(error)) {
      return (
        <div className="flex h-full flex-col items-start gap-3 p-6">
          <p className="text-sm">The app was updated since this page loaded.</p>
          <Button variant="outline" size="sm" onClick={() => window.location.reload()}>
            Reload app
          </Button>
        </div>
      )
    }

    return (
      <div className="flex h-full flex-col items-start gap-3 p-6">
        <p className="text-sm">This view ran into a problem.</p>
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
        <Button variant="outline" size="sm" onClick={() => this.setState({ error: null })}>
          Reload view
        </Button>
      </div>
    )
  }
}
