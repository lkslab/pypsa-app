/**
 * The workspace file tab: one workdir file, or one assistant session artifact,
 * as read-only text with line numbers. Opened from the workdir tree's Open
 * action and the assistant's context view. Binary files are not fetched, they
 * offer the download instead, and text past the size cap is cut with a notice.
 */
import { Download } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { DetailSkeleton } from "@/components/skeletons"
import { useAgentArtifact, useWorkdirFileText, WORKDIR_FILE_TEXT_MAX } from "@/lib/api/queries"
import { formatBytes } from "@/lib/format"
import { encodePath, useTabStore } from "@/stores/tabs"
import { useTabEntry } from "@/stores/tab-context"

const BINARY =
  /\.(nc|h5|hdf5|xlsx|xls|parquet|feather|pkl|pickle|npy|npz|png|jpe?g|gif|pdf|zip|gz|tar|bz2|xz|7z|so|pyc)$/i

/** Past this many lines the gutter goes, a numbered grid that long is slower than reading. */
const NUMBERED_MAX = 20_000

function Text({ text }: { text: string }) {
  const lines = text.split("\n")
  if (lines.length > NUMBERED_MAX) {
    return <pre className="px-4 py-3 font-mono text-xs leading-5 whitespace-pre">{text}</pre>
  }
  return (
    <div className="grid grid-cols-[auto_1fr] px-2 py-3 font-mono text-xs leading-5">
      {lines.map((line, i) => (
        <div key={i} className="contents">
          <span className="pr-4 text-right text-muted-foreground/60 select-none tabular-nums">{i + 1}</span>
          <span className="whitespace-pre">{line}</span>
        </div>
      ))}
    </div>
  )
}

function WorkdirFile({ projectId, path }: { projectId: string; path: string }) {
  const { data, isLoading, error, refetch } = useWorkdirFileText(projectId, path)
  if (isLoading) return <DetailSkeleton />
  if (error) return <ErrorState error={error} onRetry={() => void refetch()} className="p-4" />
  if (!data) return null
  return (
    <>
      {data.truncated && (
        <div className="border-b border-border bg-muted/40 px-4 py-1.5 text-xs text-muted-foreground">
          Showing the first {formatBytes(WORKDIR_FILE_TEXT_MAX)}. Download the file for the rest.
        </div>
      )}
      <Text text={data.text} />
    </>
  )
}

function ArtifactFile({ sessionId, name }: { sessionId: string; name: string }) {
  const { data, isLoading, error, refetch } = useAgentArtifact(sessionId, name)
  if (isLoading) return <DetailSkeleton />
  if (error) return <ErrorState error={error} onRetry={() => void refetch()} className="p-4" />
  if (!data) return null
  return <Text text={data.content} />
}

export default function FileTab() {
  const { entry } = useTabEntry()
  const projectId = useTabStore((s) => s.activeProjectId)
  if (entry.desc.kind !== "file" || !projectId) return null
  const { path, sessionId } = entry.desc
  const downloadHref = `/api/v1/projects/${projectId}/workdir/${encodePath(path)}`

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-border px-3">
        <span className="min-w-0 flex-1 truncate font-mono text-xs" title={path}>
          {path}
        </span>
        {sessionId ? (
          <span className="shrink-0 text-2xs text-muted-foreground">session artifact</span>
        ) : (
          <Button size="xs" variant="ghost" render={<a href={downloadHref} download />}>
            <Download />
            Download
          </Button>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {sessionId ? (
          <ArtifactFile sessionId={sessionId} name={path} />
        ) : BINARY.test(path) ? (
          <div className="flex flex-col items-start gap-2 p-4 text-sm text-muted-foreground">
            This is a binary file, so there is no text to show.
            <Button size="sm" variant="outline" render={<a href={downloadHref} download />}>
              <Download />
              Download
            </Button>
          </div>
        ) : (
          <WorkdirFile projectId={projectId} path={path} />
        )}
      </div>
    </div>
  )
}
