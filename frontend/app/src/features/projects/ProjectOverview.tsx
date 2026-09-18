/**
 * The bare project route: what a project holds and the controls to grow it,
 * one screen above the workspace tabs. Reuses the sidebar's row vocabulary
 * (`Row`, `Empty`) for Networks/Runs/Reports rather than a table, since these
 * are the same three lists `SidebarExplorer` renders, just wider.
 */
import type { ReactNode } from "react"
import { FileText, MessageSquare, Play, Upload } from "lucide-react"
import { toast } from "sonner"
import { Empty, ErrorState, Row } from "@/components/list-rows"
import { ListShell } from "@/components/list-page"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RunStatusDot } from "@/components/run-status"
import { DetailSkeleton } from "@/components/skeletons"
import { Button } from "@/components/ui/button"
import { requestNewChat } from "@/features/assistant"
import { useProject, useProjectContents, useProjectDiff } from "@/lib/api/queries"
import { useOpenInProject } from "@/lib/open"
import { runLabel } from "@/lib/run-label"
import { canEdit, ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import { openTab, tabKey, useVisibleTabKeys, type TabDescriptor } from "@/stores/tabs"

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <h2 className="px-1 text-xs font-medium text-muted-foreground">{title}</h2>
      <div className="flex flex-col">{children}</div>
    </div>
  )
}

export default function ProjectOverview({ projectId }: { projectId: string }) {
  const {
    data: project,
    isLoading: projectLoading,
    error: projectError,
    refetch: refetchProject,
  } = useProject(projectId)
  const {
    data: contents,
    isLoading: contentsLoading,
    error: contentsError,
    refetch: refetchContents,
  } = useProjectContents(projectId)
  const diff = useProjectDiff(projectId)
  const open = useOpenInProject(projectId)
  const visible = useVisibleTabKeys()
  const { deploymentMode } = useAuth()

  if (projectError || contentsError) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState
          error={projectError ?? contentsError}
          onRetry={() => {
            void refetchProject()
            void refetchContents()
          }}
          className="rounded-lg border p-6"
        />
      </div>
    )
  }

  if (projectLoading || contentsLoading || !project) return <DetailSkeleton />

  const editable = canEdit(project.effective_role)
  const networks = contents?.networks ?? []
  const runs = contents?.runs ?? []
  const reports = contents?.reports ?? []
  const fileCount = diff.data?.files.length ?? 0

  return (
    <ListShell
      title={project.name}
      description={project.description ?? undefined}
      actions={
        editable && (
          <>
            <Button variant="outline" onClick={() => showDialog({ kind: "uploadNetwork", projectId })}>
              <Upload className="size-4" />
              Import network
            </Button>
            <Button variant="outline" onClick={() => requestNewChat(projectId)}>
              <MessageSquare className="size-4" />
              Start chat
            </Button>
            <Button
              onClick={() => toast("Not implemented yet. Ask the assistant to launch a run.")}
            >
              <Play className="size-4" />
              Launch run
            </Button>
          </>
        )
      }
    >
      <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-sm">
        <dt className="text-muted-foreground">Workflow</dt>
        <dd>
          {project.workflow_url ?? <span className="text-muted-foreground">Not pinned</span>}
        </dd>
        {project.workflow_ref && (
          <>
            <dt className="text-muted-foreground">Pinned ref</dt>
            <dd>
              {project.workflow_ref}
              {project.workflow_sha && (
                <span className="ml-2 text-muted-foreground">{project.workflow_sha.slice(0, 8)}</span>
              )}
            </dd>
          </>
        )}
        {diff.data && (
          <>
            <dt className="text-muted-foreground">Changes</dt>
            <dd className="flex items-center gap-2">
              <span>
                {fileCount} file{fileCount === 1 ? "" : "s"} changed
              </span>
              <Button variant="ghost" size="sm" onClick={() => openTab({ kind: "changes" })}>
                Open changes
              </Button>
            </dd>
          </>
        )}
        {deploymentMode !== "local" && (
          <>
            <dt className="text-muted-foreground">Role</dt>
            <dd>{ROLE_LABEL[project.effective_role]}</dd>
          </>
        )}
      </dl>

      <div className="flex flex-col gap-6">
        <Section title="Networks">
          {networks.length === 0 ? (
            <Empty>No networks yet</Empty>
          ) : (
            networks.map((n) => {
              const desc: TabDescriptor = { kind: "network", networkId: n.id }
              const key = tabKey(desc)
              const label = n.name ?? n.id
              return (
                <Row
                  key={key}
                  active={visible.has(key)}
                  onClick={() => open(desc)}
                  icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
                  label={label}
                  title={label}
                />
              )
            })
          )}
        </Section>

        <Section title="Runs">
          {runs.length === 0 ? (
            <Empty>No runs yet</Empty>
          ) : (
            runs.map((run) => {
              const desc: TabDescriptor = { kind: "run", runId: run.id }
              const key = tabKey(desc)
              const label = runLabel(run.configfile, run.workflow)
              return (
                <Row
                  key={key}
                  active={visible.has(key)}
                  onClick={() => open(desc)}
                  icon={<RunStatusDot status={run.status} />}
                  label={label}
                  title={label}
                />
              )
            })
          )}
        </Section>

        <Section title="Reports">
          {reports.length === 0 ? (
            <Empty>No reports yet</Empty>
          ) : (
            reports.map((r) => {
              const desc: TabDescriptor = { kind: "report", reportId: r.id }
              const key = tabKey(desc)
              return (
                <Row
                  key={key}
                  active={visible.has(key)}
                  onClick={() => open(desc)}
                  icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
                  label={r.name}
                  title={r.name}
                />
              )
            })
          )}
        </Section>
      </div>
    </ListShell>
  )
}
