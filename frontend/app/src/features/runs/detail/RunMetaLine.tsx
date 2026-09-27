import { Calendar, FileText, GitBranch, MessageSquare, Server } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { DateTime } from "@/components/date-time"
import { isTerminalRun } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/client"
import { ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { DurationChip } from "./chips"

/**
 * The run's identity and metadata, once shown in the header bar that sat
 * above every section. Now that the frame has no header, this is Overview's
 * own top row: the same badges (exit code, kind, dirty tree), then the
 * workflow, sha, duration, created date, backend, configfile, the project
 * role and the dispatching-chat link.
 */
export function RunMetaLine({
  run,
  projectName,
}: {
  run: RunResponse
  projectName: string | undefined
}) {
  const { deploymentMode } = useAuth()
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const showPanel = useWorkspaceLayout((s) => s.show)
  const terminal = isTerminalRun(run.status)

  // Reopen the chat that dispatched this run on the session that owns it. The
  // tab already sits in the run's project, so there is nowhere to navigate.
  const openDispatchingChat = () => {
    if (!run.agent_session_id) return
    setActiveSession(run.project_id, run.agent_session_id)
    showPanel("chat")
  }

  return (
    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-muted-foreground">
      {typeof run.exit_code === "number" && run.exit_code !== 0 && (
        <Badge variant="destructive" className="shrink-0 whitespace-nowrap">
          exit {run.exit_code}
        </Badge>
      )}
      {run.kind === "baseline" && (
        <Badge variant="outline" className="shrink-0 whitespace-nowrap">
          Baseline
        </Badge>
      )}
      {run.kind === "bundle" && (
        <Badge variant="outline" className="shrink-0 whitespace-nowrap">
          Bundle
        </Badge>
      )}
      {run.git_dirty && (
        <Badge variant="warning" title="this run executed against a modified tree">
          edited inputs
        </Badge>
      )}
      <span className="truncate">{run.workflow}</span>
      <span>·</span>
      <span className="flex items-center gap-1">
        <GitBranch className="size-3.5" />
        {run.git_sha?.slice(0, 8) ?? "default"}
      </span>
      {run.started_at && (
        <>
          <span>·</span>
          <DurationChip startedAt={run.started_at} completedAt={run.completed_at} terminal={terminal} />
        </>
      )}
      <span>·</span>
      <span className="flex items-center gap-1">
        <Calendar className="size-3.5" />
        <DateTime value={run.created_at} variant="absolute" />
      </span>
      <span>·</span>
      <span className="flex items-center gap-1">
        <Server className="size-3.5" />
        {run.backend.name}
      </span>
      {run.configfile && (
        <>
          <span>·</span>
          <span className="flex items-center gap-1">
            <FileText className="size-3.5" />
            {run.configfile}
          </span>
        </>
      )}
      {/* The project decides the role, so there is nothing to set here. Local
          mode has no role concept at all. */}
      {deploymentMode !== "local" && projectName && (
        <>
          <span>·</span>
          <span>
            {ROLE_LABEL[run.effective_role]} via {projectName}
          </span>
        </>
      )}
      {run.agent_session_id && (
        <button
          type="button"
          onClick={openDispatchingChat}
          className="flex shrink-0 items-center gap-1 hover:text-foreground"
        >
          <MessageSquare className="size-3.5" />
          Dispatched from chat
        </button>
      )}
    </div>
  )
}
