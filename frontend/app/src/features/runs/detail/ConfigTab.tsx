import { useMemo } from "react"
import { FileText } from "lucide-react"
import { File, FileDiff } from "@pierre/diffs/react"
import { parseDiffFromFile } from "@pierre/diffs"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { ErrorState } from "@/components/list-rows"
import { Spinner } from "@/components/ui/spinner"
import { Combobox, type ComboboxOption } from "@/components/ui/combobox"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Toolbar } from "@/components/shell/Toolbar"
import { diffOptions } from "@/lib/diff-theme"
import { useAuth } from "@/stores/auth"
import { useIsDark } from "@/stores/theme"
import { useSectionState } from "@/stores/tab-context"
import { ApiError } from "@/lib/api/client"
import { DetailSkeleton } from "@/components/skeletons"
import { useProjectRuns, useRunConfig, useRunConfigDeviations } from "@/lib/api/queries"
import { ConfigDeviations } from "@/features/changes"

const runLabel = (r: { workflow: string; id: string }) => `${r.workflow} · ${r.id.slice(0, 8)}`

type ConfigLens = "deviations" | "raw"

/**
 * The config file captured when the run was created. Two lenses. The knobs that
 * deviate from stock defaults (the default) and the raw snapshot. Also diffs
 * against another snapshotted run of the same project. A compare run overrides the
 * lens. Clearing it restores the lens.
 * Runs from before snapshots existed answer 404 and get an empty state instead.
 */
export function ConfigTab({ runId, projectId }: { runId: string; projectId: string }) {
  const { runsEnabled } = useAuth()
  const isDark = useIsDark()
  const [{ lens, compareId }, setConfigState] = useSectionState("config", {
    lens: "deviations" as ConfigLens,
    compareId: "",
  })

  const current = useRunConfig(runId)
  const deviations = useRunConfigDeviations(runId)
  const compared = useRunConfig(compareId || undefined)
  const { data: runs } = useProjectRuns(projectId, runsEnabled)

  const candidates = (runs?.data ?? []).filter(
    (r) => r.has_config_snapshot && r.id !== runId,
  )
  const currentSummary = runs?.data.find((r) => r.id === runId)
  const currentLabel = currentSummary ? runLabel(currentSummary) : `config · ${runId.slice(0, 8)}`
  const comparedSummary = candidates.find((r) => r.id === compareId)
  const comparedLabel = comparedSummary ? runLabel(comparedSummary) : compareId.slice(0, 8)

  // Filter the picker on the workflow title and the run's sha, not just the label.
  const compareOptions: ComboboxOption[] = candidates.map((r) => ({
    value: r.id,
    label: runLabel(r),
    keywords: [r.workflow, r.id, r.git_sha ?? ""],
  }))

  const options = diffOptions(isDark)

  // Diffing walks both configs, so recompute only when a side actually changes.
  const fileDiff = useMemo(() => {
    if (!compareId || current.data === undefined || compared.data === undefined) return null
    return parseDiffFromFile(
      { name: comparedLabel, contents: compared.data, lang: "yaml" },
      { name: currentLabel, contents: current.data, lang: "yaml" },
    )
  }, [compareId, current.data, compared.data, comparedLabel, currentLabel])

  if (current.isLoading) return <DetailSkeleton />

  if (current.error instanceof ApiError && current.error.status === 404)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <FileText />
          </EmptyMedia>
          <EmptyTitle>No config snapshot</EmptyTitle>
          <EmptyDescription>
            Runs created before snapshots were introduced don&apos;t have one.
          </EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  if (current.error || current.data === undefined)
    return (
      <div className="p-6">
        <ErrorState
          error={current.error ?? "no snapshot returned"}
          onRetry={() => void current.refetch()}
          className="rounded-lg border p-6"
        />
      </div>
    )

  // Any deviations failure (a 404 with nothing to compare, or a server error)
  // degrades the lens to absent so the raw snapshot is all there is, rather than
  // hanging the deviations view on a spinner it can never fill.
  const showLens = deviations.error == null
  const showDeviations = !compareId && showLens && lens === "deviations"

  return (
    <div className="flex h-full flex-col">
      {(showLens || candidates.length > 0) && (
        <Toolbar>
          {/* A compare run drives the view on its own, so the lens waits its turn. */}
          {showLens && !compareId && (
            <ToggleGroup
              variant="outline"
              size="sm"
              spacing={0}
              value={[lens]}
              // A segmented control always keeps one selection, so ignore a deselect.
              onValueChange={(v) => v[0] && setConfigState({ lens: v[0] as ConfigLens })}
              aria-label="Config view"
            >
              <ToggleGroupItem value="deviations">Deviations</ToggleGroupItem>
              <ToggleGroupItem value="raw">Raw</ToggleGroupItem>
            </ToggleGroup>
          )}
          {candidates.length > 0 && (
            <>
              <span className="text-muted-foreground">Compare</span>
              <Combobox
                options={compareOptions}
                value={compareId}
                onSelect={(v) => setConfigState({ compareId: v })}
                placeholder="Run to compare"
                emptyText="No matching runs."
                className="h-7 w-64 text-xs"
                aria-label="Compare with another run"
              />
              {compareId && (
                <Button
                  variant="ghost"
                  size="xs"
                  onClick={() => setConfigState({ compareId: "" })}
                >
                  Single file
                </Button>
              )}
            </>
          )}
        </Toolbar>
      )}
      <div className="min-h-0 flex-1 overflow-auto text-xs">
        {fileDiff ? (
          <FileDiff fileDiff={fileDiff} options={{ ...options, diffStyle: "split" }} />
        ) : compareId && compared.isLoading ? (
          <div className="p-6">
            <Spinner />
          </div>
        ) : showDeviations ? (
          deviations.data ? (
            <ConfigDeviations deviations={deviations.data.deviations} baseSha={deviations.data.base_sha} />
          ) : (
            <div className="p-6">
              <Spinner />
            </div>
          )
        ) : (
          <File file={{ name: "config.yaml", contents: current.data }} options={options} />
        )}
      </div>
    </div>
  )
}
