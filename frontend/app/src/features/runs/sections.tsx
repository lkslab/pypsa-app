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
import { BoardView } from "@/features/boards"
import { AdjustPrompt } from "@/features/charts"
import { MapActions } from "@/features/map"
import { runLabel } from "@/lib/run-label"
import { withCaption } from "@/lib/directive"
import { useScratch, useTabEntry, useTabField } from "@/workspace"
import { ConfigTab } from "./detail/ConfigTab"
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
        // Open the failed job's log in the sheet, else the whole console.
        if (run.failed_job) {
          setExecution({ sheet: "log", row: "" })
          setFields({ section: "execution", job: String(run.failed_job.snakemake_job_id) })
        } else {
          setExecution({ console: "open", sheet: "", row: "" })
          setFields({ section: "execution", job: "" })
        }
      }}
      onShowJob={(snakemakeJobId) => {
        setExecution({ sheet: "", row: "" })
        setFields({ section: "execution", job: String(snakemakeJobId) })
      }}
    />
  )
}

export function ExecutionSection({ entity: run }: { entity: RunResponse }) {
  const [job, setJob] = useTabField("job")
  const [state, setState] = useScratch("execution")
  return <ExecutionTab run={run} job={job} onJob={setJob} state={state} onChange={setState} />
}

export function OutputsSection({ entity: run }: { entity: RunResponse }) {
  const { setFields } = useTabEntry()
  const [, setExecution] = useScratch("execution")
  return (
    <OutputsTab
      projectId={run.project_id}
      runId={run.id}
      live={!isTerminalRun(run.status)}
      onOpenJob={(snakemakeJobId) => {
        setExecution({ sheet: "summary", row: "" })
        setFields({ section: "execution", job: String(snakemakeJobId) })
      }}
    />
  )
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
          target={{
            surface: "board",
            board: board.scope_kind,
            scopeId: board.scope_id,
            boardName: `${board.name}${boardLabel}, run ${run.id}`,
            entryId: figure.entry_id,
          }}
          onSend={(message) => requestChatMessage(run.project_id, message)}
        />
      )}
      renderMapActions={(figure, payload) => (
        <MapActions
          payload={payload}
          title={figure.title}
          add={{
            projectId: run.project_id,
            caption: `Run ${runLabel(run.configfile, run.workflow)} · Inputs`,
          }}
        />
      )}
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
