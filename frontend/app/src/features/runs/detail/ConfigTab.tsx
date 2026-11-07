import { useMemo } from "react"
import { FileText } from "lucide-react"
import { File, FileDiff } from "@pierre/diffs/react"
import { parseDiffFromFile } from "@pierre/diffs"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Combobox, type ComboboxOption } from "@/components/ui/combobox"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Toolbar } from "@/workspace"
import { diffOptions } from "@/lib/diff-theme"
import { useAuth } from "@/stores/auth"
import { useIsDark } from "@/lib/theme"
import { useScratch } from "@/workspace"
import type { ConfigLens } from "../scratch"
import { DetailSkeleton } from "@/components/skeletons"
import { useProjectRuns, useRunConfig, useRunConfigDeviations } from "@/lib/api/queries"
import { ConfigDeviations } from "./ConfigDeviations"

const runLabel = (r: { workflow: string; id: string }) => `${r.workflow} · ${r.id.slice(0, 8)}`

/**
 * The config file captured when the run was created. Two lenses. The knobs that
 * deviate from stock defaults (the default) and the raw snapshot. Also diffs
 * against another snapshotted run of the same project. A compare run overrides the
 * lens. Clearing it restores the lens.
 * Runs from before snapshots existed answer 404 and get an empty state instead.
 */
export function ConfigTab({ runId, projectId }: { runId: string; projectId: string }) {
  return (
    <QueryBoundary
      resetKey={runId}
      notFound={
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
      }
    >
      <ConfigBody runId={runId} projectId={projectId} />
    </QueryBoundary>
  )
}

function ConfigBody({ runId, projectId }: { runId: string; projectId: string }) {
  const { runsEnabled } = useAuth()
  const isDark = useIsDark()
  const [{ lens, compareId }, setConfigState] = useScratch("config")

  const current = useRunConfig(runId)
  const deviations = useRunConfigDeviations(runId)
  const { data: runs } = useProjectRuns(projectId, { enabled: runsEnabled })

  const candidates = (runs?.data ?? []).filter((r) => r.has_config_snapshot && r.id !== runId)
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

  if (current.data === undefined) return <DetailSkeleton />

  // No deviations (a 404 answers null) leaves the raw snapshot as all there is.
  const showLens = deviations.data != null
  const showDeviations = !compareId && lens === "deviations" && (showLens || deviations.isPending)

  return (
    <div className="flex h-full flex-col">
      {(showLens || candidates.length > 0 || compareId) && (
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
            </>
          )}
          {/* Outside the candidates check: a compared run that 404s is never among them. */}
          {compareId && (
            <Button variant="ghost" size="xs" onClick={() => setConfigState({ compareId: "" })}>
              Single file
            </Button>
          )}
        </Toolbar>
      )}
      <div className="min-h-0 flex-1 overflow-auto text-xs">
        {compareId ? (
          // Its own boundary, so a failed compared run leaves the toolbar to clear or repick.
          <QueryBoundary
            resetKey={compareId}
            notFound={
              <Empty className="h-full border-0">
                <EmptyHeader>
                  <EmptyTitle>Compared run has no config snapshot</EmptyTitle>
                  <EmptyDescription>
                    Pick another run, or return to the single file.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            }
          >
            <ComparedDiff
              compareId={compareId}
              current={current.data}
              comparedLabel={comparedLabel}
              currentLabel={currentLabel}
              options={options}
            />
          </QueryBoundary>
        ) : showDeviations ? (
          deviations.data ? (
            <ConfigDeviations
              deviations={deviations.data.deviations}
              baseSha={deviations.data.base_sha}
            />
          ) : (
            <DetailSkeleton />
          )
        ) : (
          <File file={{ name: "config.yaml", contents: current.data }} options={options} />
        )}
      </div>
    </div>
  )
}

function ComparedDiff({
  compareId,
  current,
  comparedLabel,
  currentLabel,
  options,
}: {
  compareId: string
  current: string
  comparedLabel: string
  currentLabel: string
  options: ReturnType<typeof diffOptions>
}) {
  const compared = useRunConfig(compareId)
  // Diffing walks both configs, so recompute only when a side actually changes.
  const fileDiff = useMemo(() => {
    if (compared.data === undefined) return null
    return parseDiffFromFile(
      { name: comparedLabel, contents: compared.data, lang: "yaml" },
      { name: currentLabel, contents: current, lang: "yaml" },
    )
  }, [compared.data, current, comparedLabel, currentLabel])

  if (!fileDiff) return <DetailSkeleton />
  return <FileDiff fileDiff={fileDiff} options={{ ...options, diffStyle: "split" }} />
}
