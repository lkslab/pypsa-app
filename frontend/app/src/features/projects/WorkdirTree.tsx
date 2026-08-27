/**
 * The project workdir as a browsable tree. The backend returns a flat listing of
 * workdir-relative paths, which this nests into collapsible directories client
 * side. Every file offers a download, and a produced `.nc` file offers to be
 * promoted into a project-owned network. Mounted on a run page it passes the
 * run id along, so the network records where it came from.
 */
import { useMemo, useState } from "react"
import { ChevronRight, Download, FileText, Folder, GitCompareArrows, Loader2, Sparkles } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { ErrorState, Row } from "@/components/list-rows"
import { formatBytes } from "@/lib/format"
import { cn } from "@/lib/utils"
import { useProjectWorkdir, usePromoteNetwork } from "@/lib/api/queries"

interface FileEntry {
  path: string
  size: number
}

interface TreeNode {
  name: string
  /** Directories keyed by name, so a repeated path merges instead of duplicating. */
  dirs: Map<string, TreeNode>
  files: FileEntry[]
}

const emptyNode = (name: string): TreeNode => ({ name, dirs: new Map(), files: [] })

/** The per-file actions the tree threads down to its rows. */
interface TreeActions {
  promote: ReturnType<typeof usePromoteNetwork>
  /** Open the workflow diff at a file, offered only under `workflow/`. */
  openDiff?: (path: string) => void
}

/** Files the workflow diff speaks for live under `workflow/`. */
const isWorkflowFile = (path: string) => path.startsWith("workflow/")

/** Fold the flat listing into a nested tree, splitting each path on "/". */
function buildTree(files: FileEntry[]): TreeNode {
  const root = emptyNode("")
  for (const file of files) {
    const parts = file.path.split("/")
    parts.pop() // the basename, kept whole on the file's path
    let node = root
    for (const part of parts) {
      let child = node.dirs.get(part)
      if (!child) {
        child = emptyNode(part)
        node.dirs.set(part, child)
      }
      node = child
    }
    node.files.push(file)
  }
  return root
}

const basename = (path: string) => path.split("/").pop() ?? path

/** Encode each segment but keep the slashes, so the path stays a real path. */
const downloadHref = (projectId: string, path: string) =>
  `/api/v1/projects/${projectId}/workdir/${path.split("/").map(encodeURIComponent).join("/")}`

function FileRow({
  file,
  projectId,
  runId,
  actions,
}: {
  file: FileEntry
  projectId: string
  runId?: string
  actions: TreeActions
}) {
  const isNetwork = file.path.endsWith(".nc")
  const { promote, openDiff } = actions
  return (
    <Row
      icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
      label={<span className="font-mono text-xs">{basename(file.path)}</span>}
      title={file.path}
      trailing={
        <div className="flex items-center gap-1">
          <span className="shrink-0 text-[11px] text-muted-foreground">{formatBytes(file.size)}</span>
          {isNetwork && (
            <Button
              variant="outline"
              size="sm"
              className="h-6 text-xs"
              disabled={promote.isPending}
              onClick={() => promote.mutate({ path: file.path, ...(runId ? { run_id: runId } : {}) })}
            >
              <Sparkles className="size-3" />
              Promote
            </Button>
          )}
          {openDiff && isWorkflowFile(file.path) && (
            <Button
              variant="ghost"
              size="icon"
              className="size-6"
              aria-label={`Diff ${basename(file.path)}`}
              onClick={() => openDiff(file.path)}
            >
              <GitCompareArrows className="size-3.5" />
            </Button>
          )}
          <Button
            variant="ghost"
            size="icon"
            className="size-6"
            aria-label={`Download ${basename(file.path)}`}
            render={<a href={downloadHref(projectId, file.path)} download />}
          >
            <Download className="size-3.5" />
          </Button>
        </div>
      }
    />
  )
}

function DirBranch({
  dir,
  projectId,
  runId,
  actions,
}: {
  dir: TreeNode
  projectId: string
  runId?: string
  actions: TreeActions
}) {
  const [open, setOpen] = useState(true)
  return (
    <Collapsible open={open} onOpenChange={setOpen}>
      <CollapsibleTrigger className="flex h-[22px] w-full items-center gap-1.5 px-5 text-[13px] hover:bg-list-item-hover">
        <ChevronRight className={cn("size-3 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
        <Folder className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate">{dir.name}</span>
      </CollapsibleTrigger>
      <CollapsibleContent className="pl-3">
        <DirNode node={dir} projectId={projectId} runId={runId} actions={actions} />
      </CollapsibleContent>
    </Collapsible>
  )
}

function DirNode({
  node,
  projectId,
  runId,
  actions,
}: {
  node: TreeNode
  projectId: string
  runId?: string
  actions: TreeActions
}) {
  const dirs = [...node.dirs.values()].sort((a, b) => a.name.localeCompare(b.name))
  const files = [...node.files].sort((a, b) => basename(a.path).localeCompare(basename(b.path)))
  return (
    <>
      {dirs.map((dir) => (
        <DirBranch key={dir.name} dir={dir} projectId={projectId} runId={runId} actions={actions} />
      ))}
      {files.map((file) => (
        <FileRow key={file.path} file={file} projectId={projectId} runId={runId} actions={actions} />
      ))}
    </>
  )
}

export function WorkdirTree({
  projectId,
  live = false,
  runId,
  openDiff,
}: {
  projectId: string | undefined
  live?: boolean
  runId?: string
  /** When set, workflow files offer to open the diff. Wired from the workspace. */
  openDiff?: (path: string) => void
}) {
  const { data, isLoading, error, refetch } = useProjectWorkdir(projectId, live)
  const promote = usePromoteNetwork(projectId ?? "")

  const tree = useMemo(() => buildTree(data?.files ?? []), [data?.files])
  const actions = useMemo<TreeActions>(() => ({ promote, openDiff }), [promote, openDiff])

  if (isLoading) return <Loader2 className="size-5 animate-spin text-muted-foreground" />
  if (error) return <ErrorState error={error} onRetry={() => refetch()} />
  if (!projectId || !data?.files || data.files.length === 0)
    return <div className="px-5 py-2 text-[13px] text-muted-foreground">No files yet.</div>

  return (
    <div className="flex flex-col">
      <DirNode node={tree} projectId={projectId} runId={runId} actions={actions} />
    </div>
  )
}
