import { ShieldOff } from "lucide-react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { PageSkeleton } from "@/components/skeletons"
import { Card } from "@/components/ui/card"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { SectionBar } from "@/workspace"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"
import { useEffect, useRef } from "react"
import { useNavigate, useParams } from "react-router"
import { FeedbackTab } from "@/features/feedback"
import { UsersTab } from "./tabs/UsersTab"
import { ProjectsTab } from "./tabs/ProjectsTab"
import { RunsTab } from "./tabs/RunsTab"
import { BackendsTab } from "./tabs/BackendsTab"
import { SessionsTab } from "./tabs/SessionsTab"
import { InstanceSettings } from "@/features/instance-settings"
import { ModelsTab } from "./tabs/ModelsTab"
import { UsageTab } from "./tabs/UsageTab"

const RESOURCES = [
  "users",
  "projects",
  "runs",
  "backends",
  "sessions",
  "models",
  "settings",
  "feedback",
  "usage",
] as const
type Resource = (typeof RESOURCES)[number]

/** Display label for a resource, on its tab trigger and in the document title. */
const resourceLabel = (r: Resource): string => r[0].toUpperCase() + r.slice(1)

export default function AdminPage() {
  const { resource = "users" } = useParams()
  const navigate = useNavigate()
  const { canAdminister, mode, instanceSettings } = useAuth()
  const resources = RESOURCES.filter((r) => r !== "settings" || instanceSettings === "admin_page")
  const active = (resources as readonly string[]).includes(resource)
    ? (resource as Resource)
    : "users"

  // Nothing to name for someone who is being turned away. The shell's Admin
  // baseline stands over the access-denied state.
  useDocumentTitle(canAdminister ? `Admin · ${resourceLabel(active)}` : undefined)

  // On a narrow screen the strip scrolls sideways; keep the active tab visible.
  const barRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const tab = barRef.current?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')
    tab?.scrollIntoView?.({ block: "nearest", inline: "nearest" })
  }, [active, mode, canAdminister])

  if (mode === "loading") return <PageSkeleton />
  if (!canAdminister)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <ShieldOff />
          </EmptyMedia>
          <EmptyTitle>Access denied</EmptyTitle>
          <EmptyDescription>You do not have access to administration.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-6xl flex-col gap-8 px-6 py-10">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Administration</h1>
          <p className="text-sm text-muted-foreground">
            Every account, project, run, backend, assistant session, model and piece of feedback on
            this server.
          </p>
        </div>

        <div className="flex flex-col gap-3">
          <div ref={barRef}>
            <SectionBar
              sections={resources.map((r) => ({ id: r, label: resourceLabel(r) }))}
              value={active}
              onChange={(r) => navigate(`/admin/${r}`)}
              label="Resources"
            />
          </div>
          <QueryBoundary resetKey={active}>
            {active === "users" && (
              <Card className="gap-0 py-0">
                <UsersTab />
              </Card>
            )}
            {active === "projects" && (
              <div className="px-3 py-2">
                <ProjectsTab />
              </div>
            )}
            {active === "runs" && (
              <div className="px-3 py-2">
                <RunsTab />
              </div>
            )}
            {active === "backends" && (
              <Card className="gap-0 py-0">
                <BackendsTab />
              </Card>
            )}
            {active === "sessions" && (
              <div className="px-3 py-2">
                <SessionsTab />
              </div>
            )}
            {active === "models" && (
              <div className="px-3 py-2">
                <ModelsTab />
              </div>
            )}
            {active === "settings" && <InstanceSettings />}
            {active === "feedback" && (
              <div className="px-3 py-2">
                <FeedbackTab />
              </div>
            )}
            {active === "usage" && <UsageTab />}
          </QueryBoundary>
        </div>
      </div>
    </div>
  )
}
