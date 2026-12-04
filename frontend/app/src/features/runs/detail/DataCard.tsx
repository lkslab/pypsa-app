/** One file of a run: figure slot, kind icon, name, size, directory and gist. */
import {
  Download,
  File as FileIcon,
  FileText,
  Globe,
  Image,
  Map as MapIcon,
  Network,
  Table2,
  type LucideIcon,
} from "lucide-react"
import { useState } from "react"
import { Link } from "react-router"
import { FillProgress } from "@/components/fill-progress"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { useRefetchWorkdirDir } from "@/lib/api/queries"
import { checkWorkdirDownload, workdirDownloadHref } from "@/lib/api/workdir-download"
import { formatBytes } from "@/lib/format"
import { RowAnswer, type Answer } from "@/features/projects"
import { tabHref } from "@/workspace"
import { baseName, dirName, type DataFile, type FileKind } from "./data-card-model"

const KIND_ICON: Record<FileKind, LucideIcon> = {
  network: Network,
  grid: Globe,
  geometry: MapIcon,
  table: Table2,
  figure: Image,
  log: FileText,
  other: FileIcon,
}

function Slot({
  file,
  onFetch,
  fetching,
}: {
  file: DataFile
  onFetch: () => void
  fetching: boolean
}) {
  let body = null
  switch (file.state) {
    case "fetching":
      body = (
        <span className="flex items-center gap-2">
          <Spinner className="size-3.5" />
          <FillProgress done={file.bytesDone} total={file.bytesTotal} />
        </span>
      )
      break
    case "remote":
      body = (
        <span className="flex flex-col items-center gap-1.5">
          <span>on remote · {formatBytes(file.size)}</span>
          <Button
            size="sm"
            variant="outline"
            className="relative z-raised h-7"
            disabled={fetching}
            onClick={onFetch}
          >
            Fetch
          </Button>
        </span>
      )
      break
    case "not_produced":
      body = <span>not produced</span>
      break
    case "pending":
      body = (
        <span className="flex items-center gap-2">
          <Spinner className="size-3.5" />
          pending
        </span>
      )
      break
    case "missing":
      body = <span>missing</span>
      break
  }
  return (
    <div className="flex aspect-2/1 items-center justify-center rounded-t-md bg-muted/40 text-2xs text-muted-foreground">
      {body}
    </div>
  )
}

export function DataCard({
  file,
  runId,
  projectId,
  onOpenProducer,
}: {
  file: DataFile
  runId: string
  projectId: string
  onOpenProducer?: (job: number) => void
}) {
  const refetchDir = useRefetchWorkdirDir(projectId)
  const [fetching, setFetching] = useState(false)
  const [answer, setAnswer] = useState<Answer | null>(null)
  // The door's answer belongs to the state it was given for.
  const [answeredFor, setAnsweredFor] = useState(file.state)
  if (answeredFor !== file.state) {
    setAnsweredFor(file.state)
    setAnswer(null)
  }
  const Icon = KIND_ICON[file.kind]
  const name = baseName(file.path)
  const ready = file.state === "ready"

  const fetchFile = async () => {
    setFetching(true)
    setAnswer(null)
    try {
      const result = await checkWorkdirDownload(projectId, file.path)
      if (!result.ok) setAnswer({ path: file.path, kind: "file", body: result.body })
    } catch {
      setAnswer({
        path: file.path,
        kind: "file",
        body: { detail: "Fetch failed. Try again.", state: "error" },
      })
    } finally {
      setFetching(false)
      void refetchDir(dirName(file.path))
    }
  }

  const title = <span className="block truncate font-mono text-xs font-medium">{name}</span>

  return (
    <div
      data-run-id={runId}
      data-testid="data-card"
      className="group/card relative isolate flex flex-col overflow-hidden rounded-md border bg-card"
    >
      {!ready && <Slot file={file} onFetch={() => void fetchFile()} fetching={fetching} />}
      {ready && <div className="aspect-2/1 rounded-t-md bg-muted/40" />}
      {answer && <RowAnswer answer={answer} projectId={projectId} />}
      <div className="flex flex-col gap-1 p-2.5">
        <div className="flex items-center gap-2">
          <Icon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          {ready && file.kind === "network" ? (
            <Link
              to={tabHref({ kind: "network", path: file.path, projectId })}
              className="min-w-0 after:absolute after:inset-0"
              title={file.path}
            >
              {title}
            </Link>
          ) : (
            <span className="min-w-0" title={file.path}>
              {title}
            </span>
          )}
          <span className="ml-auto shrink-0 text-2xs text-muted-foreground">
            {file.size !== null ? formatBytes(file.size) : ""}
          </span>
        </div>
        <div className="flex items-center gap-2 text-2xs text-muted-foreground">
          <span className="truncate" title={dirName(file.path)}>
            {dirName(file.path) || "."}
          </span>
          <span className="ml-auto shrink-0">{file.gist}</span>
        </div>
        {onOpenProducer && file.producer !== null && (
          <Badge
            variant="outline"
            render={<button type="button" />}
            className="relative z-raised w-fit cursor-pointer"
            onClick={() => onOpenProducer(file.producer!)}
          >
            job {file.producer}
          </Badge>
        )}
      </div>
      {ready && (
        <div className="absolute top-1.5 right-1.5 z-raised flex gap-1 opacity-0 transition-opacity group-focus-within/card:opacity-100 group-hover/card:opacity-100">
          <Button
            size="sm"
            variant="secondary"
            className="h-7"
            render={<a href={workdirDownloadHref(projectId, file.path)} download />}
          >
            <Download className="size-3.5" />
            Download
          </Button>
        </div>
      )}
    </div>
  )
}
