/**
 * A surface pointing at a resource that is gone (deleted elsewhere, stale deep
 * link, access revoked). Without this the surface sits on its loading spinner
 * forever. The caller supplies the way out: pages link back to their list,
 * workspace tabs close themselves.
 */
import type { ReactNode } from "react"
import { Unplug } from "lucide-react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import { closeDeletedTab, type TabDescriptor } from "@/stores/tabs"

export function Unavailable({
  title,
  message,
  action,
}: {
  title: string
  message: string
  action: ReactNode
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <Unplug className="size-8 text-muted-foreground" />
      <div>
        <p className="font-medium">{title}</p>
        <p className="max-w-md text-sm text-muted-foreground">{message}</p>
      </div>
      {action}
    </div>
  )
}

/** The workspace-tab variant: the tab itself is the thing to get rid of. */
export function UnavailableTab({
  title,
  message,
  desc,
}: {
  title: string
  message: string
  desc: TabDescriptor
}) {
  return (
    <Unavailable
      title={title}
      message={message}
      action={
        <Button variant="outline" onClick={() => closeDeletedTab(desc)}>
          Close tab
        </Button>
      }
    />
  )
}

/** The page variant: the way out is back to the list the entity lived in. */
export function UnavailablePage({
  title,
  message,
  backTo,
  backLabel,
}: {
  title: string
  message: string
  backTo: string
  backLabel: string
}) {
  return (
    <Unavailable
      title={title}
      message={message}
      action={
        <Button variant="outline" render={<Link to={backTo} />}>
          {backLabel}
        </Button>
      }
    />
  )
}
