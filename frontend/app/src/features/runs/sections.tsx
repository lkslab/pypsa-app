/**
 * The run tab's sections, each a thin adapter from the
 * tab's entity (the run RunPage fetches and keeps polling while live) and the
 * tab's own state onto a section body's props.
 */
import { useEffect, useRef } from "react"
import { useQueryClient } from "@tanstack/react-query"
import type { RunResponse } from "@/lib/api/types"
import { boardKeys, isTerminalRun, useProject } from "@/lib/api/queries"
import { AddToReportMenu, requestChatMessage } from "@/features/assistant"
import { AdjustPrompt, BoardView } from "@/features/boards"
import { isInputPayload } from "@/features/charts"
import { AddToMap } from "@/features/layers"
import { runLabel } from "@/lib/run-label"
import { withCaption } from "@/lib/directive"
import { useScratch, useTabEntry, useTabField } from "@/workspace"
import { ConfigTab } from "./detail/ConfigTab"
import { JobsTab } from "./detail/JobsTab"
import { ExecutionTab } from "./detail/ExecutionTab"
import { OutputsTab } from "./detail/OutputsTab"
import { OverviewTab } from "./detail/OverviewTab"

export function OverviewSection({ entity: run }: { entity: RunResponse }) {
  // For the role line, which names the project the role comes from.
  const { data: project } = useProject(run.project_id)
  const { setFields } = useTabEntry()
  const [, setExecution] = useScratch("execution")
  return (
    <OverviewTab
      run={run}
      projectName={project?.name}
      onOpenSection={() => {
        // Open the console on the failed job's log, else on the whole console.
        setExecution(
          run.failed_job
            ? { panel: "job", job: String(run.failed_job.snakemake_job_id), row: "" }
            : { panel: "console", job: "", row: "" },
        )
        setFields({ section: "execution" })
      }}
      onShowJob={(snakemakeJobId) => setFields({ section: "jobs", job: String(snakemakeJobId) })}
    />
  )
}

export function JobsSection({ entity: run }: { entity: RunResponse }) {
  // The job a viewer asked to see, e.g. from the failure banner's "Show job".
  const [selectedJob, setSelectedJob] = useTabField("job")
  return <JobsTab run={run} selectedJob={selectedJob} onSelectJob={setSelectedJob} />
}

export function ExecutionSection({ entity: run }: { entity: RunResponse }) {
  const [state, setState] = useScratch("execution")
  return <ExecutionTab run={run} state={state} onChange={setState} />
}

export function OutputsSection({ entity: run }: { entity: RunResponse }) {
  return <OutputsTab projectId={run.project_id} runId={run.id} live={!isTerminalRun(run.status)} />
}

export function ConfigSection({ entity: run }: { entity: RunResponse }) {
  return <ConfigTab runId={run.id} projectId={run.project_id} />
}

const BOARD_POLL_MS = 5000

/** Polling stops at terminal, but the run's outputs land after that: one last board read. */
function useInvalidateBoardsOnTerminal(run: RunResponse) {
  const queryClient = useQueryClient()
  const terminal = isTerminalRun(run.status)
  const wasTerminal = useRef(terminal)
  useEffect(() => {
    if (terminal && !wasTerminal.current) {
      void queryClient.invalidateQueries({ queryKey: boardKeys.all(run.project_id) })
    }
    wasTerminal.current = terminal
  }, [terminal, queryClient, run.project_id])
  return terminal
}

function RunBoard({
  run,
  kind,
  boardLabel,
  refetchInterval,
}: {
  run: RunResponse
  kind: "run" | "compare"
  boardLabel: string
  refetchInterval?: number | false
}) {
  return (
    <BoardView
      projectId={run.project_id}
      kind={kind}
      scopeId={run.id}
      refetchInterval={refetchInterval}
      renderAdjust={(figure, board) => (
        <AdjustPrompt
          title={figure.title}
          boardName={`${board.name}${boardLabel}, run ${run.id}`}
          entryId={figure.entry_id}
          onSend={(message) => requestChatMessage(run.project_id, message)}
        />
      )}
      renderMapToggle={(figure, payload) =>
        isInputPayload(payload) && (
          <AddToMap
            projectId={run.project_id}
            payload={payload}
            title={figure.title}
            caption={`Run ${runLabel(run.configfile, run.workflow)} · Inputs`}
          />
        )
      }
      renderExtra={(figure, payload) => (
        <AddToReportMenu
          projectId={run.project_id}
          block={withCaption(payload.directive, figure.gist)}
        />
      )}
    />
  )
}

export function InputsSection({ entity: run }: { entity: RunResponse }) {
  const terminal = useInvalidateBoardsOnTerminal(run)
  return (
    <RunBoard
      run={run}
      kind="run"
      boardLabel=""
      refetchInterval={terminal ? false : BOARD_POLL_MS}
    />
  )
}

export function CompareSection({ entity: run }: { entity: RunResponse }) {
  useInvalidateBoardsOnTerminal(run)
  return <RunBoard run={run} kind="compare" boardLabel=" Compare" />
}
