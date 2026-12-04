import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import { tabHref } from "@/workspace"

/** The dashed box of a map with no layers; the button opens the project's latest run on its inputs. */
export function EmptyMap({ projectId, runId }: { projectId: string; runId: string | undefined }) {
  return (
    <div className="absolute inset-0 z-raised flex items-center justify-center p-4">
      <div className="flex max-w-sm flex-col items-center gap-3 rounded-lg border border-dashed border-border bg-popover p-6 text-center text-sm text-muted-foreground shadow-sm">
        <p>
          Add a figure with Add to map on its pill in chat, a run&apos;s Inputs board or a report
        </p>
        {runId && (
          <Button
            variant="outline"
            className="max-md:min-h-11"
            render={<Link to={tabHref({ kind: "run", runId, projectId }, { section: "inputs" })} />}
          >
            Open the latest run
          </Button>
        )}
      </div>
    </div>
  )
}
