import type { ReactNode } from "react"
import { Calendar, FileText, GitBranch, MessageSquare, Server } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { DateTime } from "@/components/date-time"
import { isTerminalRun } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/types"
import { ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { showChat } from "@/workspace"
import { useActiveSessions } from "@/features/assistant"
import { DurationChip } from "./chips"

/**
 * The run's identity and metadata, Overview's own top row. The badges (exit
 * code, kind, dirty tree), then the workflow, sha, duration, created date,
 * backend, configfile, the project role and the dispatching-chat link.
 */
export function RunMetaLine({
  run,
  projectName,
}: {
  run: RunResponse
  projectName: string | undefined
}) {
  const { authEnabled } = useAuth()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)
  const terminal = isTerminalRun(run.status)

  // Reopen the chat that dispatched this run on the session that owns it. The
  // tab already sits in the run's project, so there is nowhere to navigate.
  const openDispatchingChat = () => {
    if (!run.agent_session_id) return
    setActiveSession(run.project_id, run.agent_session_id)
    showChat()
  }

  return (
    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-muted-foreground">
      {run.cancelled_for_budget && (
        <span className="shrink-0 whitespace-nowrap text-destructive">
          Cancelled: budget exhausted
        </span>
      )}
      {typeof run.exit_code === "number" && run.exit_code !== 0 && (
        <Badge variant="destructive" className="shrink-0 whitespace-nowrap">
          exit {run.exit_code}
        </Badge>
      )}
      {run.study_id != null && (
        <Badge variant="outline" className="shrink-0 whitespace-nowrap">
          Bundle
        </Badge>
      )}
      {run.git_dirty && (
        <Badge variant="warning" title="this run executed against a modified tree">
          edited inputs
        </Badge>
      )}
      {run.published === false && (
        <Badge
          variant="warning"
          title="this run's changes are not in the project snapshot yet; the publish is pending"
        >
          outputs not yet published
        </Badge>
      )}
      {run.telemetry_missing && (
        <Badge
          variant="warning"
          title="the run reached its end without emitting any job events; the jobs view is empty for that reason"
        >
          no telemetry
        </Badge>
      )}
      <span className="truncate">{run.workflow}</span>
      <Dotted>
        <GitBranch className="size-3.5" />
        {run.git_sha?.slice(0, 8) ?? "default"}
      </Dotted>
      {run.started_at && (
        <Dotted>
          <DurationChip
            startedAt={run.started_at}
            completedAt={run.completed_at}
            terminal={terminal}
          />
        </Dotted>
      )}
      <Dotted>
        <Calendar className="size-3.5" />
        <DateTime value={run.created_at} variant="absolute" />
      </Dotted>
      <Dotted>
        <Server className="size-3.5" />
        {run.backend.name}
      </Dotted>
      {run.configfile && (
        <Dotted>
          <FileText className="size-3.5" />
          {run.configfile}
        </Dotted>
      )}
      {/* Without auth there are no roles. */}
      {authEnabled && projectName && (
        <Dotted>
          {ROLE_LABEL[run.effective_role]} via {projectName}
        </Dotted>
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

/** One metadata item with its leading separator, kept together so a wrap never strands a `·`. */
function Dotted({ children }: { children: ReactNode }) {
  return (
    <span className="flex items-center gap-1 whitespace-nowrap">
      <span className="mr-0.5">·</span>
      {children}
    </span>
  )
}
