/**
 * The workspace Changes tab. Two lenses of the cumulative workflow change
 * against the ground-truth pin. Files (per-file unified diff) and Config (the
 * semantic view of which config knobs deviate from stock defaults for a chosen
 * config file). Opened from the workdir tree's diff action or the chat change
 * card, deduped to one tab per project by the store.
 */
import { ChevronRight, GitCompareArrows } from "lucide-react"
import { PatchDiff } from "@pierre/diffs/react"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { Combobox, type ComboboxOption } from "@/components/ui/combobox"
import { ErrorState } from "@/components/list-rows"
import { DetailSkeleton } from "@/components/skeletons"
import { LensToggle, type LensOption } from "@/components/shell/LensToggle"
import { cn } from "@/lib/utils"
import { diffOptions } from "@/lib/diff-theme"
import { humanize } from "@/lib/format"
import { ApiError } from "@/lib/api/client"
import type { DiffFileEntry } from "@/lib/api/client"
import {
  useProjectConfigDeviations,
  useProjectDiff,
  useProjectDiffPatch,
  useRuns,
  useWorkdirDir,
  type RunListParams,
} from "@/lib/api/queries"
import { ConfigDeviations } from "./ConfigDeviations"
import { useTabState } from "@/stores/tab-context"
import { useTabStore } from "@/stores/tabs"
import { useIsDark } from "@/stores/theme"

/** A muted foreground per change status, matching the +/- accents. */
const STATUS_COLOR: Record<DiffFileEntry["status"], string> = {
  added: "text-success",
  deleted: "text-destructive",
  modified: "text-warning",
  renamed: "text-info",
}

const STATUS_LABEL: Record<DiffFileEntry["status"], string> = {
  added: "A",
  deleted: "D",
  modified: "M",
  renamed: "R",
}

type ChangesLens = "files" | "config"

const CHANGES_LENSES: LensOption<ChangesLens>[] = [
  { id: "files", label: "Files" },
  { id: "config", label: "Config" },
]

// Enough recent runs to find the project's latest one and reuse its configfile.
const CONFIG_RUN_PARAMS: RunListParams = { limit: 100, sort_by: "created_at", sort_dir: "desc" }

/** The rename origin folds into the path so a renamed file reads as old → new. */
function filePath(file: DiffFileEntry) {
  return file.status === "renamed" && file.old_path ? `${file.old_path} → ${file.path}` : file.path
}

/** The expanded patch for one file, fetched lazily against the pinned tree pair. */
function FilePatch({
  projectId,
  path,
  from,
  to,
}: {
  projectId: string
  path: string
  from: string
  to: string
}) {
  const isDark = useIsDark()
  const { data, isLoading, error, refetch } = useProjectDiffPatch(projectId, path, from, to)

  // The skeleton's content block is flex-1, so it needs a height to fill.
  if (isLoading)
    return (
      <div className="h-64 border-t">
        <DetailSkeleton />
      </div>
    )
  if (error || data === undefined)
    return <ErrorState error={error ?? "no patch returned"} onRetry={() => void refetch()} />

  return (
    <div className="overflow-auto border-t text-xs">
      <PatchDiff patch={data} options={{ ...diffOptions(isDark), diffStyle: "split" }} />
    </div>
  )
}

/** The per-file unified diff of the workflow tree against the ground-truth pin. */
function FilesLens({ projectId }: { projectId: string }) {
  const { data, isLoading, error, refetch } = useProjectDiff(projectId)
  const [state, setState] = useTabState("changes-files", { expanded: null as string | null })

  if (isLoading)
    return (
      <div className="p-6">
        <Spinner />
      </div>
    )

  if (error instanceof ApiError && error.status === 404)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <GitCompareArrows />
          </EmptyMedia>
          <EmptyTitle>No workspace yet</EmptyTitle>
          <EmptyDescription>This project has no workspace yet.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  if (error || data === undefined)
    return (
      <div className="p-6">
        <ErrorState
          error={error ?? "no diff returned"}
          onRetry={() => void refetch()}
          className="rounded-lg border p-6"
        />
      </div>
    )

  if (data.files.length === 0)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <GitCompareArrows />
          </EmptyMedia>
          <EmptyTitle>No changes</EmptyTitle>
          <EmptyDescription>No changes since ground truth.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  const fileCount = data.files.length
  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-xs text-muted-foreground">
        <GitCompareArrows className="size-3.5" />
        <span className="font-mono">{data.base_sha.slice(0, 8)}</span>
        <span>
          {fileCount} {fileCount === 1 ? "file changed" : "files changed"}
        </span>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {data.files.map((file) => {
          const expanded = state.expanded === file.path
          return (
            <div key={file.path} className="border-b last:border-b-0">
              <button
                type="button"
                aria-expanded={expanded}
                onClick={() => setState({ expanded: expanded ? null : file.path })}
                className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs hover:bg-list-item-hover"
              >
                <ChevronRight
                  className={cn("size-3 shrink-0 text-muted-foreground transition-transform", expanded && "rotate-90")}
                />
                <span
                  role="img"
                  aria-label={humanize(file.status)}
                  title={humanize(file.status)}
                  className={cn("w-3 shrink-0 text-center font-mono font-medium", STATUS_COLOR[file.status])}
                >
                  {STATUS_LABEL[file.status]}
                </span>
                <span className="truncate font-mono">{filePath(file)}</span>
                <span className="ml-auto flex shrink-0 items-center gap-2 tabular-nums">
                  {file.additions != null && <span className="text-success">+{file.additions}</span>}
                  {file.deletions != null && <span className="text-destructive">-{file.deletions}</span>}
                </span>
              </button>
              {expanded && (
                <FilePatch projectId={projectId} path={file.path} from={data.from_tree} to={data.to_tree} />
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

const YAML = /\.ya?ml$/i

/** The yaml files among the listed entries, checkout-relative. */
function configCandidates(entries: { name: string; path: string; kind: string }[]): string[] {
  return entries
    .filter((e) => e.kind === "file" && YAML.test(e.name))
    .map((e) => e.path)
    .sort()
}

/**
 * The semantic config diff against stock defaults for one chosen config file,
 * over the project's live tree. The picker lists the yaml files at the checkout
 * root and under config/, the conventional spots, and defaults to the project's
 * most recent run's configfile.
 */
function ConfigLens({ projectId }: { projectId: string }) {
  const { data: root } = useWorkdirDir(projectId, "")
  const hasConfigDir = root?.entries.some((e) => e.kind === "dir" && e.name === "config") ?? false
  const { data: configDir } = useWorkdirDir(hasConfigDir ? projectId : undefined, "config")
  const { data: runs } = useRuns(CONFIG_RUN_PARAMS)
  const [state, setState] = useTabState("changes-config", { configfile: null as string | null })

  const candidates = configCandidates([...(root?.entries ?? []), ...(configDir?.entries ?? [])])
  const latestConfigfile = runs?.data.find(
    (r) => r.project_id === projectId && r.configfile,
  )?.configfile
  const configfile = state.configfile ?? latestConfigfile ?? candidates[0] ?? null

  const options: ComboboxOption[] = candidates.map((c) => ({ value: c, label: c }))
  // The chosen file can sit deeper than the scanned spots, so keep it pickable
  // rather than a value absent from its own picker.
  if (configfile && !candidates.includes(configfile)) options.unshift({ value: configfile, label: configfile })
  const deviations = useProjectConfigDeviations(projectId, configfile ?? undefined)

  const body = () => {
    if (!configfile)
      return (
        <Empty className="h-full border-0">
          <EmptyHeader>
            <EmptyTitle>No config file in the workflow tree to compare.</EmptyTitle>
          </EmptyHeader>
        </Empty>
      )
    if (deviations.isLoading)
      return (
        <div className="p-6">
          <Spinner />
        </div>
      )
    if (deviations.error instanceof ApiError && deviations.error.status === 404)
      return (
        <Empty className="h-full border-0">
          <EmptyHeader>
            <EmptyTitle>No defaults to compare against for this config file.</EmptyTitle>
          </EmptyHeader>
        </Empty>
      )
    if (deviations.error || deviations.data === undefined)
      return (
        <div className="p-6">
          <ErrorState
            error={deviations.error ?? "none returned"}
            onRetry={() => void deviations.refetch()}
            className="rounded-lg border p-6"
          />
        </div>
      )
    return (
      <ConfigDeviations deviations={deviations.data.deviations} baseSha={deviations.data.base_sha} />
    )
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-xs">
        <span className="text-muted-foreground">Config file</span>
        <Combobox
          options={options}
          value={configfile}
          onSelect={(v) => setState({ configfile: v })}
          placeholder="config/config.yaml"
          emptyText="No config files."
          className="h-7 w-72 text-xs"
          aria-label="Config file to compare"
        />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">{body()}</div>
    </div>
  )
}

export default function ChangesTab() {
  const projectId = useTabStore((s) => s.activeProjectId)
  const [state, setState] = useTabState("changes", { lens: "files" as ChangesLens })

  if (!projectId) return null

  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5">
        <LensToggle
          options={CHANGES_LENSES}
          value={state.lens}
          onChange={(lens) => setState({ lens })}
          className="h-7"
        />
      </div>
      <div className="min-h-0 flex-1">
        {state.lens === "files" ? (
          <FilesLens projectId={projectId} />
        ) : (
          <ConfigLens projectId={projectId} />
        )}
      </div>
    </div>
  )
}
