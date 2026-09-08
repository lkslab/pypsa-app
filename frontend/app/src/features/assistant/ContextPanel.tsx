/**
 * The context view of the project assistant panel: every file the session's
 * agent has read or written, derived from the tool calls in its messages, each
 * opening read-only in the editor. Workdir files and the session's own
 * artifacts list apart, since they open through different routes. The list
 * grows as turns complete; a turn in flight is not yet in it.
 */
import { useMemo } from "react"
import { ArrowLeft, FileCode2, FilePen, FileText } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Empty as PanelEmpty, ErrorState, Row } from "@/components/list-rows"
import { Spinner } from "@/components/ui/spinner"
import { useAgentMessages } from "@/lib/api/queries"
import { useOpenInProject } from "@/lib/open"
import { sessionContext, type ContextFile } from "./context"

function accessLabel(file: ContextFile): string {
  const parts: string[] = []
  if (file.reads) parts.push(`read ×${file.reads}`)
  if (file.writes) parts.push(`written ×${file.writes}`)
  return parts.join(", ")
}

function FileGroup({
  title,
  files,
  onOpen,
}: {
  title: string
  files: ContextFile[]
  onOpen: (file: ContextFile) => void
}) {
  if (files.length === 0) return null
  return (
    <div className="flex flex-col">
      <div className="px-3 pt-3 pb-1 text-2xs font-medium tracking-wide text-muted-foreground uppercase">
        {title} ({files.length})
      </div>
      {files.map((file) => (
        <Row
          key={`${file.kind}:${file.path}`}
          icon={
            file.writes ? (
              <FilePen className="size-3.5 shrink-0 text-warning" />
            ) : (
              <FileText className="size-3.5 shrink-0 text-muted-foreground" />
            )
          }
          label={<span className="font-mono text-xs">{file.path}</span>}
          subtitle={accessLabel(file)}
          title={`Open ${file.path}`}
          onClick={() => onOpen(file)}
        />
      ))}
    </div>
  )
}

export function ContextPanel({
  sessionId,
  projectId,
  onBack,
}: {
  sessionId: string
  projectId: string
  onBack: () => void
}) {
  const { data: messages, isLoading, error, refetch } = useAgentMessages(sessionId)
  const open = useOpenInProject(projectId)
  const context = useMemo(() => sessionContext(messages ?? []), [messages])
  const workdir = context.files.filter((f) => f.kind === "workdir")
  const artifacts = context.files.filter((f) => f.kind === "artifact")

  const openFile = (file: ContextFile) =>
    open(file.kind === "artifact" ? { kind: "file", path: file.path, sessionId } : { kind: "file", path: file.path })

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-chrome-border px-2">
        <IconButton label="Back to chat" onClick={onBack}>
          <ArrowLeft className="size-4" />
        </IconButton>
        <span className="min-w-0 flex-1 truncate text-panel font-medium">Context</span>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : error ? (
          <ErrorState error={error} onRetry={() => void refetch()} className="p-3" />
        ) : context.files.length === 0 ? (
          <PanelEmpty>
            <FileCode2 className="mb-2 size-5" />
            No files read or written yet.
          </PanelEmpty>
        ) : (
          <>
            <FileGroup title="Project files" files={workdir} onOpen={openFile} />
            <FileGroup title="Session artifacts" files={artifacts} onOpen={openFile} />
          </>
        )}
        {context.opaqueCalls > 0 && (
          <p className="px-3 py-3 text-2xs text-muted-foreground">
            {context.opaqueCalls} shell, Python or snakemake {context.opaqueCalls === 1 ? "call" : "calls"} ran as well.
            Files those read are not listed.
          </p>
        )}
      </div>
    </div>
  )
}
