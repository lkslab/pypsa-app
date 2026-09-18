/**
 * The project workdir as a lazily loaded tree. Each directory is one backend
 * listing, fetched by a query that mounts only while the directory is expanded,
 * so a live mount polls exactly what is on screen. Expansion is local state
 * held by the mounted tree, so two mounted trees never share it and neither
 * survives unmount. Every file offers a download, and a produced `.nc`
 * file offers to be promoted into a project-owned network. Mounted on a run
 * page it passes the run id along, so the network records where it came from.
 */
import { useEffect, useMemo, useState } from "react"
import {
  ChevronRight,
  Download,
  FileCode2,
  FileText,
  Folder,
  GitCompareArrows,
  MoreHorizontal,
  Sparkles,
} from "lucide-react"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { IconButton } from "@/components/icon-button"
import { Spinner } from "@/components/ui/spinner"
import { Empty as PanelEmpty, ErrorState, Row } from "@/components/list-rows"
import { formatBytes } from "@/lib/format"
import { cn } from "@/lib/utils"
import { useProjectWorkspace, usePromoteNetwork, useWorkdirDir } from "@/lib/api/queries"

interface WorkdirEntry {
  name: string
  path: string
  kind: "dir" | "file"
  size?: number | null
}

/** The per-file actions the tree threads down to its rows. */
interface TreeActions {
  promote: ReturnType<typeof usePromoteNetwork>
  /** Open the workflow diff at a file. The workdir is the checkout itself. */
  openDiff?: (path: string) => void
  /** Open a file read-only in the editor. */
  openFile?: (path: string) => void
  /** A viewer's promote call only 403s, so the action hides rather than firing it. */
  canPromote: boolean
}

/** Encode each segment but keep the slashes, so the path stays a real path. */
const downloadHref = (projectId: string, path: string) =>
  `/api/v1/projects/${projectId}/workdir/${path.split("/").map(encodeURIComponent).join("/")}`

function FileRow({
  file,
  projectId,
  runId,
  actions,
}: {
  file: WorkdirEntry
  projectId: string
  runId?: string
  actions: TreeActions
}) {
  const isNetwork = /\.(nc|h5|xlsx)$/i.test(file.path)
  const { promote, openDiff, openFile, canPromote } = actions
  return (
    <Row
      icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
      label={<span className="font-mono text-xs">{file.name}</span>}
      title={file.path}
      trailing={
        <div className="flex items-center gap-1">
          <span className="shrink-0 text-2xs text-muted-foreground">{formatBytes(file.size ?? 0)}</span>
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<IconButton label={`Actions for ${file.name}`} size="icon" className="size-6" />}
            >
              <MoreHorizontal className="size-3.5" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {openFile && (
                <DropdownMenuItem onClick={() => openFile(file.path)}>
                  <FileCode2 className="size-4" />
                  Open
                </DropdownMenuItem>
              )}
              {isNetwork && canPromote && (
                <DropdownMenuItem
                  disabled={promote.isPending}
                  onClick={() => promote.mutate({ path: file.path, ...(runId ? { run_id: runId } : {}) })}
                >
                  <Sparkles className="size-4" />
                  Promote to network
                </DropdownMenuItem>
              )}
              {openDiff && (
                <DropdownMenuItem onClick={() => openDiff(file.path)}>
                  <GitCompareArrows className="size-4" />
                  Open diff
                </DropdownMenuItem>
              )}
              <DropdownMenuItem render={<a href={downloadHref(projectId, file.path)} download />}>
                <Download className="size-4" />
                Download
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      }
    />
  )
}

/** The expansion state a tree holds locally, threaded down to every branch. */
interface Expansion {
  openPaths: string[]
  toggle: (path: string) => void
}

function DirBranch({
  dir,
  projectId,
  live,
  runId,
  actions,
  expansion,
}: {
  dir: WorkdirEntry
  projectId: string
  live: boolean
  runId?: string
  actions: TreeActions
  expansion: Expansion
}) {
  const open = expansion.openPaths.includes(dir.path)
  return (
    <Collapsible open={open} onOpenChange={() => expansion.toggle(dir.path)}>
      <CollapsibleTrigger className="flex h-6 w-full items-center gap-1.5 px-5 text-panel hover:bg-list-item-hover">
        <ChevronRight className={cn("size-3 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
        <Folder className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate">{dir.name}</span>
      </CollapsibleTrigger>
      <CollapsibleContent className="pl-3">
        {/* Mounted only while open, so a closed directory's query never polls. */}
        {open && (
          <DirNode projectId={projectId} path={dir.path} live={live} runId={runId} actions={actions} expansion={expansion} />
        )}
      </CollapsibleContent>
    </Collapsible>
  )
}

function DirNode({
  projectId,
  path,
  live,
  runId,
  actions,
  expansion,
}: {
  projectId: string
  path: string
  live: boolean
  runId?: string
  actions: TreeActions
  expansion: Expansion
}) {
  const { data, isLoading, error, refetch } = useWorkdirDir(projectId, path, live)

  if (isLoading) return <Spinner className="py-2" />
  if (error) return <ErrorState error={error} onRetry={() => refetch()} />
  if (!data || data.entries.length === 0)
    return path === "" ? (
      <WorkspaceEmpty projectId={projectId} onReady={() => void refetch()} />
    ) : (
      <PanelEmpty>Empty</PanelEmpty>
    )

  return (
    <>
      {data.entries.map((entry) =>
        entry.kind === "dir" ? (
          <DirBranch
            key={entry.path}
            dir={entry}
            projectId={projectId}
            live={live}
            runId={runId}
            actions={actions}
            expansion={expansion}
          />
        ) : (
          <FileRow key={entry.path} file={entry} projectId={projectId} runId={runId} actions={actions} />
        ),
      )}
    </>
  )
}

/**
 * The root's empty state, worded from the workspace status: a clone still in
 * flight or one that failed is not "no files yet". The status query polls while
 * pending, and the listing is refetched once the clone lands.
 */
function WorkspaceEmpty({ projectId, onReady }: { projectId: string; onReady: () => void }) {
  const { data } = useProjectWorkspace(projectId)
  const status = data?.status
  useEffect(() => {
    if (status === "ready") onReady()
  }, [status, onReady])

  if (status === "pending")
    return (
      <PanelEmpty>
        <span className="inline-flex items-center gap-2">
          <Spinner className="size-3" />
          Cloning the workflow…
        </span>
      </PanelEmpty>
    )
  if (status === "failed")
    return (
      <div className="px-5 py-2 text-panel text-destructive" role="alert">
        Workflow clone failed{data?.error ? `: ${data.error}` : "."}
      </div>
    )
  return <PanelEmpty>No files yet.</PanelEmpty>
}

export function WorkdirTree({
  projectId,
  live = false,
  runId,
  openDiff,
  openFile,
  canPromote = true,
}: {
  projectId: string | undefined
  live?: boolean
  runId?: string
  /** When set, workflow files offer to open the diff. Wired from the workspace. */
  openDiff?: (path: string) => void
  /** When set, files offer to open in a read-only editor tab. Wired from the workspace. */
  openFile?: (path: string) => void
  /** Defaults to shown, since only the two mount points that can see a viewer's project pass false. */
  canPromote?: boolean
}) {
  const promote = usePromoteNetwork(projectId ?? "")
  const actions = useMemo<TreeActions>(
    () => ({ promote, openDiff, openFile, canPromote }),
    [promote, openDiff, openFile, canPromote],
  )
  const [openPaths, setOpenPaths] = useState<string[]>([])
  const expansion = useMemo<Expansion>(
    () => ({
      openPaths,
      toggle: (path) =>
        setOpenPaths((prev) => (prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path])),
    }),
    [openPaths],
  )

  if (!projectId) return <PanelEmpty>No files yet.</PanelEmpty>

  return (
    <div className="flex flex-col">
      <DirNode projectId={projectId} path="" live={live} runId={runId} actions={actions} expansion={expansion} />
    </div>
  )
}
