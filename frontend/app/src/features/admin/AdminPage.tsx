import { ShieldOff } from "lucide-react"
import { Card } from "@/components/ui/card"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"
import { useNavigate, useParams } from "react-router"
import { FeedbackTab } from "@/features/feedback"
import { UsersTab } from "./tabs/UsersTab"
import { ProjectsTab } from "./tabs/ProjectsTab"
import { NetworksTab } from "./tabs/NetworksTab"
import { RunsTab } from "./tabs/RunsTab"
import { BackendsTab } from "./tabs/BackendsTab"
import { SessionsTab } from "./tabs/SessionsTab"
import { ModelsTab } from "./tabs/ModelsTab"

const RESOURCES = [
  "users",
  "projects",
  "networks",
  "runs",
  "backends",
  "sessions",
  "models",
  "feedback",
] as const
type Resource = (typeof RESOURCES)[number]

/** Display label for a resource, on its tab trigger and in the document title. */
const resourceLabel = (r: Resource): string => r[0].toUpperCase() + r.slice(1)

export default function AdminPage() {
  const { resource = "users" } = useParams()
  const navigate = useNavigate()
  const { canAdminister, mode } = useAuth()
  const active = (RESOURCES as readonly string[]).includes(resource) ? (resource as Resource) : "users"

  // Nothing to name for someone who is being turned away. The shell's Admin
  // baseline stands over the access-denied state.
  useDocumentTitle(canAdminister ? `Admin · ${resourceLabel(active)}` : undefined)

  if (mode === "loading") return null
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
            Every account, project, network, run, backend, assistant session, model and piece of
            feedback on this server.
          </p>
        </div>

        <div className="flex flex-col gap-3">
          <Tabs
            value={active}
            onValueChange={(r) => navigate(`/admin/${r}`)}
            className="w-full overflow-x-auto"
          >
            <TabsList className="shrink-0">
              {RESOURCES.map((r) => (
                <TabsTrigger key={r} value={r} className="shrink-0">
                  {resourceLabel(r)}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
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
          {active === "networks" && (
            <div className="px-3 py-2">
              <NetworksTab />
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
          {active === "feedback" && (
            <div className="px-3 py-2">
              <FeedbackTab />
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
