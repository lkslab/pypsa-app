/**
 * The project workdir as a lazily loaded tree. Each directory is one backend
 * listing, fetched by a query that mounts only while the directory is expanded,
 * so a live mount polls exactly what is on screen. Expansion is local state
 * held by the mounted tree, so two mounted trees never share it and neither
 * survives unmount. Every file offers a download, and a file not marked present
 * asks the door first, whose refusal shows as one line under its row.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Link } from "react-router"
import { ChevronRight, Download, FileText, Folder } from "lucide-react"
import { Collapsible, CollapsibleContent } from "@/components/ui/collapsible"
import { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Spinner } from "@/components/ui/spinner"
import { EmptyList, Row } from "@/components/list-rows"
import { Progress } from "@/components/ui/progress"
import { formatBytes, percentOf } from "@/lib/format"
import { cn } from "@/lib/utils"
import { useRefetchWorkdirDir, useWorkdirDir } from "@/lib/api/queries"
import type { WorkdirEntry } from "@/lib/api/types"
import {
  checkWorkdirDownload,
  startBrowserDownload,
  workdirDownloadHref,
  type DoorErrorBody,
} from "@/lib/api/workdir-download"
import { tabHref } from "@/workspace"

/** The chevron's box, shared by a file row's spacer so file and folder names line up. */
const CHEVRON_SLOT = "size-3 shrink-0"

/** Bytes on the hub over the total with a bar, in place of a filling file's size. */
function FillProgress({ done, total }: { done?: number | null; total?: number | null }) {
  const percent = total ? percentOf(done, total) : 0
  const bytes = `${formatBytes(done ?? 0)} / ${formatBytes(total ?? 0)}`
  return (
    <span
      className="flex shrink-0 items-center gap-1.5 text-2xs text-muted-foreground tabular-nums"
      title={bytes}
    >
      {/* A phone keeps room for the name with the percent alone. */}
      <span className="md:hidden">{percent}%</span>
      <span className="hidden md:inline">{bytes}</span>
      <Progress value={percent} className="w-12" aria-label="Fetch progress" />
    </span>
  )
}

/** The directory holding `path`, `""` for a root entry. */
const parentOf = (path: string) => path.split("/").slice(0, -1).join("/")

/** The door's answer to a download, shown under the row it was asked for. */
interface Answer {
  path: string
  kind: WorkdirEntry["kind"]
  body: DoorErrorBody
  /** The row itself has left the listing, so the answer names what it was about. */
  gone?: boolean
}

/** The door's answer in words, sized from the body and never from a setting. */
function answerText(answer: Answer, projectId: string) {
  const { body, kind } = answer
  switch (body.state) {
    case "filling":
      return `Fetching to the hub in the background (${formatBytes(body.size)}).`
    case "too_large":
      return kind === "dir"
        ? `Too large to bring to the hub (${formatBytes(body.size)}). Download its files one by one.`
        : `Too large to bring to the hub (${formatBytes(body.size)}).`
    case "live":
      return (
        <>
          A run is in progress.
          {body.run_id && (
            <>
              {" "}
              <Link to={tabHref({ kind: "run", runId: body.run_id, projectId })}>View run</Link>
            </>
          )}
        </>
      )
    case "missing":
      return answer.gone
        ? `${answer.path.split("/").at(-1)} is no longer available.`
        : "No longer available."
    case "remote":
      return "Not on the hub yet."
    // Not a door answer, such as an auth or network failure, so its own detail says more.
    default:
      return body.detail || "Download failed. Try again."
  }
}

const DOOR_STATES = ["filling", "too_large", "live", "remote"]

function RowAnswer({ answer, projectId }: { answer: Answer; projectId: string }) {
  const destructive = !DOOR_STATES.includes(answer.body.state)
  return (
    <Alert
      variant={destructive ? "destructive" : "default"}
      className="rounded-none border-0 bg-transparent px-5 py-1 text-panel"
    >
      <AlertDescription className="text-2xs">{answerText(answer, projectId)}</AlertDescription>
    </Alert>
  )
}

function FileRow({ file, projectId, tree }: { file: WorkdirEntry; projectId: string; tree: Tree }) {
  const href = workdirDownloadHref(projectId, file.path)
  const answer = tree.answer?.path === file.path ? tree.answer : null
  useForgetOnUnmount(tree, file.path)
  return (
    <>
      <Row
        icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
        label={<span className="font-mono text-xs">{file.name}</span>}
        title={file.path}
        leading={<span aria-hidden className={CHEVRON_SLOT} />}
        trailing={
          file.state === "filling" ? (
            <FillProgress done={file.bytes_done} total={file.bytes_total ?? file.size} />
          ) : (
            <span className="shrink-0 text-2xs text-muted-foreground">
              {formatBytes(file.size ?? 0)}
            </span>
          )
        }
        menu={{
          label: `Actions for ${file.name}`,
          content:
            file.state === "present" ? (
              // Already on the hub, so nothing goes in front of the browser's download.
              <DropdownMenuItem render={<a href={href} download />} onClick={tree.dismiss}>
                <Download className="size-4" />
                Download
              </DropdownMenuItem>
            ) : (
              <DropdownMenuItem onClick={() => tree.download(file)}>
                <Download className="size-4" />
                Download
              </DropdownMenuItem>
            ),
        }}
      />
      {answer && <RowAnswer answer={answer} projectId={projectId} />}
    </>
  )
}

/** The state a tree holds locally, threaded down to every branch. */
interface Tree {
  openPaths: string[]
  toggle: (path: string) => void
  /** The one answer on screen, under the row whose path it carries. */
  answer: Answer | null
  /** Ask the door for an entry, then start the download or show its answer. */
  download: (entry: WorkdirEntry) => void
  dismiss: () => void
  /** Drop the answer under `path`, unless it reports that row missing. */
  forget: (path: string) => void
}

/** A row that leaves the screen takes its answer with it. */
function useForgetOnUnmount(tree: Tree, path: string) {
  const { forget } = tree
  useEffect(() => () => forget(path), [forget, path])
}

function DirBranch({
  dir,
  projectId,
  live,
  tree,
}: {
  dir: WorkdirEntry
  projectId: string
  live: boolean
  tree: Tree
}) {
  const open = tree.openPaths.includes(dir.path)
  const answer = tree.answer?.path === dir.path ? tree.answer : null
  useForgetOnUnmount(tree, dir.path)
  return (
    <Collapsible open={open}>
      <Row
        leading={
          <ChevronRight
            className={cn(
              CHEVRON_SLOT,
              "text-muted-foreground transition-transform",
              open && "rotate-90",
            )}
          />
        }
        icon={<Folder className="size-3.5 shrink-0 text-muted-foreground" />}
        label={<span className="font-mono text-xs">{dir.name}</span>}
        title={dir.path}
        onClick={() => tree.toggle(dir.path)}
        expanded={open}
        menu={{
          label: `Actions for ${dir.name}`,
          content: (
            <DropdownMenuItem onClick={() => tree.download(dir)}>
              <Download className="size-4" />
              Download folder
            </DropdownMenuItem>
          ),
        }}
      />
      {answer && <RowAnswer answer={answer} projectId={projectId} />}
      <CollapsibleContent className="pl-3">
        {/* Mounted only while open, so a closed directory's query never polls. */}
        {open && <DirNode projectId={projectId} path={dir.path} live={live} tree={tree} />}
      </CollapsibleContent>
    </Collapsible>
  )
}

function DirNode({
  projectId,
  path,
  live,
  tree,
}: {
  projectId: string
  path: string
  live: boolean
  tree: Tree
}) {
  const { data, isLoading } = useWorkdirDir(projectId, path, live)

  if (isLoading) return <Spinner className="py-2" />

  // A missing answer outlives its row once the refetched listing drops it.
  const { answer } = tree
  const gone =
    answer?.body.state === "missing" &&
    parentOf(answer.path) === path &&
    !data?.entries.some((e) => e.path === answer.path) ? (
      <RowAnswer answer={{ ...answer, gone: true }} projectId={projectId} />
    ) : null

  if (!data || data.entries.length === 0)
    return (
      <>
        <EmptyList>{path === "" ? "No files yet." : "Empty"}</EmptyList>
        {gone}
      </>
    )

  return (
    <>
      {data.entries.map((entry) =>
        entry.kind === "dir" ? (
          <DirBranch key={entry.path} dir={entry} projectId={projectId} live={live} tree={tree} />
        ) : (
          <FileRow key={entry.path} file={entry} projectId={projectId} tree={tree} />
        ),
      )}
      {gone}
    </>
  )
}

export function WorkdirTree({
  projectId,
  live = false,
}: {
  projectId: string | undefined
  live?: boolean
}) {
  const [openPaths, setOpenPaths] = useState<string[]>([])
  const [answer, setAnswer] = useState<Answer | null>(null)
  const refetchDir = useRefetchWorkdirDir(projectId)
  // Each download bumps this, so a slower earlier check never lands its answer.
  const latest = useRef(0)
  const forget = useCallback(
    (path: string) =>
      setAnswer((prev) => (prev?.path === path && prev.body.state !== "missing" ? null : prev)),
    [],
  )

  const tree = useMemo<Tree>(
    () => ({
      openPaths,
      answer,
      forget,
      toggle: (path) => {
        // Toggling a folder is the next action on its row and on every row inside it.
        if (answer && (answer.path === path || answer.path.startsWith(`${path}/`))) setAnswer(null)
        setOpenPaths((prev) =>
          prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path],
        )
      },
      dismiss: () => {
        latest.current++
        setAnswer(null)
      },
      download: async (entry) => {
        if (!projectId) return
        const ticket = ++latest.current
        setAnswer(null)
        const result = await checkWorkdirDownload(projectId, entry.path).catch(
          (): Awaited<ReturnType<typeof checkWorkdirDownload>> => ({
            ok: false,
            status: 0,
            body: { detail: "Download failed. Try again.", state: "error" },
          }),
        )
        if (ticket !== latest.current) return
        if (result.ok) {
          startBrowserDownload(workdirDownloadHref(projectId, entry.path))
          return
        }
        setAnswer({ path: entry.path, kind: entry.kind, body: result.body })
        if (result.body.state === "filling" || result.body.state === "missing")
          void refetchDir(parentOf(entry.path))
      },
    }),
    [openPaths, answer, projectId, refetchDir, forget],
  )

  if (!projectId) return <EmptyList>No files yet.</EmptyList>

  return (
    <div className="flex flex-col">
      <DirNode projectId={projectId} path="" live={live} tree={tree} />
    </div>
  )
}
