/**
 * The context view of an assistant session: what its agent was given and what
 * it did, derived from the tool calls in its messages, each opening read-only
 * in the editor. The instructions every turn is prompted with come first and
 * are always there; then every call in order, commands included; then the
 * knowledge documents (cards, policy answers), the workdir files and the
 * session's own artifacts, apart since they open through different routes,
 * each pointing back at the calls that touched it; then the tool
 * definitions the model is handed, and last the subagents it can dispatch,
 * each folded to its name until clicked open on its own instructions and tools. A call a subagent made sits
 * indented under the call that dispatched it, badged with the subagent's
 * name. The Project report has its own row once the project holds one or
 * a turn wrote to it, opening the report tab. Calls and files share one colour per tool family, next to the
 * tool's name. Every call unfolds to its arguments and the whole return the
 * model read, fetched on demand since the message list carries a preview
 * only: a dispatch's row is where the brief a subagent handed back can be
 * read in full. The list grows as turns complete; a turn in flight is not
 * yet in it. The Context tab is its home.
 */
import { useMemo, useState } from "react"
import {
  BookOpen,
  Bot,
  Check,
  ChevronRight,
  Copy,
  FileCode2,
  FilePen,
  FileText,
  NotebookText,
  ScrollText,
  Terminal,
  Wrench,
} from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { EmptyList, ErrorState, Row } from "@/components/list-rows"
import { Spinner } from "@/components/ui/spinner"
import { errorMessage } from "@/lib/api/client"
import {
  useAgentCall,
  useAgentMessages,
  useAgentSubagents,
  useAgentTools,
  openProjectReport,
  useProject,
} from "@/lib/api/queries"
import { copyToClipboard } from "@/lib/clipboard"
import { useOpenInProject } from "@/lib/open"
import { cn } from "@/lib/utils"
import type { TabDescriptor } from "@/stores/tabs"
import {
  INSTRUCTIONS_PATH,
  SUBAGENTS_PATH,
  TOOLS_PATH,
  isReportWrite,
  knowledgeTitle,
  resultText,
  sessionContext,
  subagentLabel,
  toolTone,
  type ContextCall,
  type ContextFile,
  type Tone,
} from "./context"

/** Static class strings per tone, so Tailwind can see them. */
const TONE_CHIP: Record<Tone, string> = {
  "chart-1": "bg-chart-1/15 text-chart-1",
  "chart-2": "bg-chart-2/15 text-chart-2",
  "chart-3": "bg-chart-3/15 text-chart-3",
  "chart-4": "bg-chart-4/15 text-chart-4",
  "chart-5": "bg-chart-5/15 text-chart-5",
}
const TONE_DOT: Record<Tone, string> = {
  "chart-1": "bg-chart-1",
  "chart-2": "bg-chart-2",
  "chart-3": "bg-chart-3",
  "chart-4": "bg-chart-4",
  "chart-5": "bg-chart-5",
}

/** `#3 get_topic_card`, in the tool's colour; the ordinal alone when the name is implied. */
function CallChip({
  ordinal,
  name,
  agent,
  withName = true,
}: {
  ordinal: number
  name: string
  agent?: string
  withName?: boolean
}) {
  return (
    <span
      className={cn("shrink-0 rounded-sm px-1 font-mono text-2xs tabular-nums", TONE_CHIP[toolTone(name)])}
      title={`call #${ordinal}: ${name}${agent ? ` (${agent})` : ""}`}
    >
      #{ordinal}
      {withName && ` ${name}`}
    </span>
  )
}

/** The subagent that made a call, in mono next to its chip. */
function AgentBadge({ agent }: { agent: string }) {
  const label = subagentLabel(agent)
  return (
    <span className="shrink-0 rounded-sm bg-muted px-1 font-mono text-2xs text-muted-foreground" title={`made by the ${label} subagent`}>
      {label}
    </span>
  )
}

/** The subagent a call dispatched, next to the call's chip. */
function DispatchBadge({ agent }: { agent: string }) {
  const label = subagentLabel(agent)
  return (
    <span
      className="flex shrink-0 items-center gap-1 rounded-sm bg-muted px-1 font-mono text-2xs text-muted-foreground"
      title={`dispatched the ${label} subagent`}
    >
      <Bot className="size-3" aria-hidden />
      dispatched {label}
    </span>
  )
}

function ToneDot({ name }: { name: string }) {
  return <span aria-hidden className={cn("size-2 shrink-0 rounded-full", TONE_DOT[toolTone(name)])} />
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <div className="px-3 pt-3 pb-1 text-xs font-medium text-muted-foreground">{children}</div>
}

function accessLabel(file: ContextFile): string {
  const parts: string[] = []
  if (file.reads) parts.push(`read ×${file.reads}`)
  if (file.writes) parts.push(`written ×${file.writes}`)
  return parts.join(", ")
}

/** A knowledge row shows its query in plain text: `targets?year=2030`. */
function shownPath(file: ContextFile): string {
  return file.kind === "knowledge" && file.query ? `${file.path}?${decodeURIComponent(file.query)}` : file.path
}

function rowIcon(file: ContextFile) {
  if (file.kind === "knowledge") return <BookOpen className="size-3.5 shrink-0 text-muted-foreground" />
  if (file.writes) return <FilePen className="size-3.5 shrink-0 text-warning" />
  return <FileText className="size-3.5 shrink-0 text-muted-foreground" />
}

/** The tab a file or document opens as. */
function tabOf(file: ContextFile, sessionId: string): TabDescriptor {
  if (file.kind === "knowledge") {
    return { kind: "knowledge", sessionId, path: file.path, ...(file.query ? { query: file.query } : {}) }
  }
  return file.kind === "artifact" ? { kind: "file", path: file.path, sessionId } : { kind: "file", path: file.path }
}

function FileGroup({
  title,
  files,
  calls,
  onOpen,
}: {
  title: string
  files: ContextFile[]
  calls: ContextCall[]
  onOpen: (file: ContextFile) => void
}) {
  if (files.length === 0) return null
  return (
    <div className="flex flex-col">
      <SectionTitle>
        {title} ({files.length})
      </SectionTitle>
      {files.map((file) => (
        <Row
          key={`${file.kind}:${shownPath(file)}`}
          icon={rowIcon(file)}
          label={<span className="font-mono text-xs">{shownPath(file)}</span>}
          subtitle={accessLabel(file)}
          title={`Open ${shownPath(file)}`}
          onClick={() => onOpen(file)}
          trailing={
            <span className="flex flex-wrap justify-end gap-1">
              {file.calls.map((ordinal) => (
                <CallChip key={ordinal} ordinal={ordinal} name={calls[ordinal - 1]?.name ?? ""} withName={false} />
              ))}
            </span>
          }
        />
      ))}
    </div>
  )
}

/** A monospaced block of a call's arguments or return, scrolling past a screen's worth. */
function DetailBlock({ title, text, empty }: { title: string; text: string; empty: string }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    if (await copyToClipboard(text)) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
  }
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <div className="flex items-center justify-between">
        <span className="text-2xs font-medium text-muted-foreground">{title}</span>
        {text && (
          <IconButton
            label={copied ? "Copied" : `Copy ${title.toLowerCase()}`}
            type="button"
            variant="muted"
            size="icon-xs"
            onClick={copy}
          >
            {copied ? <Check className="size-3" /> : <Copy className="size-3" />}
          </IconButton>
        )}
      </div>
      {text ? (
        <pre className="max-h-80 overflow-auto rounded-sm bg-muted/50 p-2 font-mono text-2xs whitespace-pre-wrap break-words">
          {text}
        </pre>
      ) : (
        <span className="text-2xs text-muted-foreground italic">{empty}</span>
      )}
    </div>
  )
}

/** What a call was given and what it returned, fetched when its row unfolds. */
function CallDetail({ sessionId, call }: { sessionId: string; call: ContextCall }) {
  const detail = useAgentCall(sessionId, call.id)
  return (
    <div
      data-slot="call-detail"
      className={cn(
        "flex flex-col gap-2 border-l-2 border-border py-1.5 pr-3 pl-2",
        call.parentOrdinal ? "ml-11" : "ml-5",
      )}
    >
      <DetailBlock title="Arguments" text={Object.keys(call.args).length ? resultText(call.args) : ""} empty="No arguments" />
      {detail.isLoading ? (
        <div className="flex items-center gap-2 text-2xs text-muted-foreground">
          <Spinner className="size-3" /> Loading the result…
        </div>
      ) : detail.error ? (
        <span className="text-2xs text-destructive">{errorMessage(detail.error)}</span>
      ) : (
        <DetailBlock
          title="Result"
          text={detail.data?.result == null ? "" : resultText(detail.data.result)}
          empty="No result stored for this call."
        />
      )}
    </div>
  )
}

/** One call, unfolding to its detail on its chevron, or on the row itself when it opens nothing. */
function CallRow({
  call,
  sessionId,
  onOpen,
}: {
  call: ContextCall
  sessionId: string
  onOpen: (file: ContextFile) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const toggle = () => setExpanded((v) => !v)
  return (
    <>
      <Row
        className={call.parentOrdinal ? "pl-6" : undefined}
        icon={<Terminal className="size-3.5 shrink-0 text-muted-foreground" />}
        label={
          <span className="flex min-w-0 items-center gap-1.5">
            <CallChip ordinal={call.ordinal} name={call.name} agent={call.agent} />
            {call.agent && <AgentBadge agent={call.agent} />}
            {call.dispatches && <DispatchBadge agent={call.dispatches} />}
            <span className="truncate font-mono text-xs">{call.summary}</span>
          </span>
        }
        subtitle={call.result || undefined}
        title={call.target ? `Open ${shownPath(call.target)}` : `${call.name}: ${call.summary}`}
        onClick={call.target ? () => onOpen(call.target!) : toggle}
        trailing={
          <button
            type="button"
            aria-expanded={expanded}
            aria-label={expanded ? `Hide call #${call.ordinal}` : `Show call #${call.ordinal}`}
            title={expanded ? "Hide the arguments and result" : "Show the arguments and result"}
            className="flex size-5 items-center justify-center rounded-sm text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            onClick={(e) => {
              e.stopPropagation()
              toggle()
            }}
            onKeyDown={(e) => e.stopPropagation()}
          >
            <ChevronRight className={cn("size-3 transition-transform", expanded && "rotate-90")} />
          </button>
        }
      />
      {expanded && <CallDetail sessionId={sessionId} call={call} />}
    </>
  )
}

/** A subagent, folded to its name; unfolded, its instructions and tools, each opening its document. */
function SubagentRow({
  subagent,
  sessionId,
  onOpen,
}: {
  subagent: NonNullable<ReturnType<typeof useAgentSubagents>["data"]>[number]
  sessionId: string
  onOpen: (tab: TabDescriptor) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const label = subagentLabel(subagent.name)
  const base = `${SUBAGENTS_PATH}/${subagent.name}`
  return (
    <div className="flex flex-col">
      <Row
        icon={<Bot className="size-3.5 shrink-0 text-muted-foreground" />}
        label={
          <span className="flex min-w-0 items-baseline gap-1.5">
            <span className="text-xs">{label}</span>
            <span className="font-mono text-2xs text-muted-foreground">{subagent.name}</span>
          </span>
        }
        subtitle={`${subagent.tools.length} tool${subagent.tools.length === 1 ? "" : "s"}`}
        title={expanded ? `Hide the ${label} tools` : `Show the ${label} tools`}
        ariaExpanded={expanded}
        onClick={() => setExpanded((v) => !v)}
        trailing={
          <ChevronRight
            aria-hidden
            className={cn("size-3 text-muted-foreground transition-transform", expanded && "rotate-90")}
          />
        }
      />
      {expanded && (
        <>
          <Row
            className="pl-6"
            icon={<ScrollText className="size-3.5 shrink-0 text-muted-foreground" />}
            label={<span className="text-xs">Instructions</span>}
            subtitle="sent on every dispatch"
            title={`Open the ${label} instructions`}
            onClick={() => onOpen({ kind: "knowledge", sessionId, path: `${base}/${INSTRUCTIONS_PATH}` })}
          />
          {subagent.tools.map((tool) => (
            <Row
              key={tool.name}
              className="pl-6"
              icon={<ToneDot name={tool.name} />}
              label={<span className="font-mono text-xs">{tool.name}</span>}
              subtitle={tool.description.split(/(?<=\.)\s/)[0]}
              title={`Open the ${label} ${tool.name} definition`}
              onClick={() => onOpen({ kind: "knowledge", sessionId, path: `${base}/${TOOLS_PATH}/${tool.name}` })}
            />
          ))}
        </>
      )}
    </div>
  )
}

export function ContextPanel({ sessionId, projectId }: { sessionId: string; projectId: string }) {
  const { data: messages, isLoading, error, refetch } = useAgentMessages(sessionId)
  const tools = useAgentTools(sessionId)
  const subagents = useAgentSubagents(sessionId)
  const { data: project } = useProject(projectId)
  // The project's one report (lkslab/pypsa-app#495); a session binds none.
  const reportId = project?.report_id ?? null
  const open = useOpenInProject(projectId)
  const context = useMemo(() => sessionContext(messages ?? []), [messages])
  const reportWrites = context.calls.filter((call) => isReportWrite(call.name))
  const knowledge = context.files.filter((f) => f.kind === "knowledge")
  const workdir = context.files.filter((f) => f.kind === "workdir")
  const artifacts = context.files.filter((f) => f.kind === "artifact")

  const openFile = (file: ContextFile) => open(tabOf(file, sessionId))

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto">
        {isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : error ? (
          <ErrorState error={error} onRetry={() => void refetch()} className="p-3" />
        ) : (
          <>
            <div className="flex flex-col">
              <SectionTitle>Instructions</SectionTitle>
              <Row
                icon={<ScrollText className="size-3.5 shrink-0 text-muted-foreground" />}
                label={<span className="text-xs">{knowledgeTitle(INSTRUCTIONS_PATH)}</span>}
                subtitle="sent on every turn"
                title="Open the instructions"
                onClick={() => open({ kind: "knowledge", sessionId, path: INSTRUCTIONS_PATH })}
              />
            </div>
            {(reportId || reportWrites.length > 0) && (
              <div className="flex flex-col">
                <SectionTitle>Project report</SectionTitle>
                <Row
                  icon={<NotebookText className="size-3.5 shrink-0 text-muted-foreground" />}
                  label={<span className="text-xs">Project report</span>}
                  subtitle={`${reportWrites.length} update${reportWrites.length === 1 ? "" : "s"}`}
                  title="Open the project report"
                  onClick={() => (reportId ? open({ kind: "report", reportId }) : void openProjectReport(projectId))}
                  trailing={
                    <span className="flex flex-wrap justify-end gap-1">
                      {reportWrites.map((call) => (
                        <CallChip key={call.ordinal} ordinal={call.ordinal} name={call.name} withName={false} />
                      ))}
                    </span>
                  }
                />
              </div>
            )}
            {context.calls.length === 0 ? (
              <EmptyList>
                <FileCode2 className="mb-2 size-5" />
                No tool calls yet.
              </EmptyList>
            ) : (
              <>
                <div className="flex flex-col">
                  <SectionTitle>Calls ({context.calls.length})</SectionTitle>
                  {context.calls.map((call) => (
                    <CallRow key={call.ordinal} call={call} sessionId={sessionId} onOpen={openFile} />
                  ))}
                </div>
                <FileGroup title="Knowledge" files={knowledge} calls={context.calls} onOpen={openFile} />
                <FileGroup title="Project files" files={workdir} calls={context.calls} onOpen={openFile} />
                <FileGroup title="Session artifacts" files={artifacts} calls={context.calls} onOpen={openFile} />
              </>
            )}
            <div className="flex flex-col">
              <SectionTitle>Tools the model sees{tools.data ? ` (${tools.data.length})` : ""}</SectionTitle>
              {tools.data?.map((tool) => (
                <Row
                  key={tool.name}
                  icon={<ToneDot name={tool.name} />}
                  label={<span className="font-mono text-xs">{tool.name}</span>}
                  subtitle={tool.description.split(/(?<=\.)\s/)[0]}
                  title={`Open the ${tool.name} definition`}
                  onClick={() => open({ kind: "knowledge", sessionId, path: `${TOOLS_PATH}/${tool.name}` })}
                />
              ))}
              {tools.error && (
                <p className="px-3 py-2 text-2xs text-muted-foreground">
                  <Wrench className="mr-1 inline size-3" />
                  The tool definitions could not be loaded.
                </p>
              )}
            </div>
            {subagents.data && subagents.data.length > 0 && (
              <div className="flex flex-col">
                <SectionTitle>Subagents ({subagents.data.length})</SectionTitle>
                {subagents.data.map((subagent) => (
                  <SubagentRow key={subagent.name} subagent={subagent} onOpen={open} sessionId={sessionId} />
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  )
}
