import {
  ChevronDown,
  FileCode2,
  FilePen,
  FileText,
  FolderGit2,
  type LucideIcon,
  Network,
  Terminal,
  Wrench,
  Zap,
} from "lucide-react"
import type { ReactNode } from "react"
import { Task, TaskItem } from "./task"
import { Badge } from "@/components/ui/badge"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Spinner } from "@/components/ui/spinner"
import { cn } from "@/lib/utils"

// One icon per tool, standing in for a state icon. Unknown tools fall back to
// the wrench, MCP tools (`mcp__server__name`) to the bolt.
const TOOL_ICON: Record<string, LucideIcon> = {
  list_networks: Network,
  save_report: FileText,
  edit_report: FileText,
  promote_network: FolderGit2,
  run_python: FileCode2,
  run_shell: Terminal,
  read_file: FileText,
  write_file: FilePen,
}

function toolIcon(name: string): LucideIcon {
  if (name in TOOL_ICON) return TOOL_ICON[name]
  if (name.startsWith("mcp__")) return Zap
  return Wrench
}

type ToolState = "running" | "done" | "incomplete"

/** One tool call as the chat needs to show it. */
interface ToolCallView {
  name: string
  args: unknown
  summary: string
  state: ToolState
  /** The subagent that made the call, when it was not the primary agent. */
  agent?: string
  /** Calls a subagent made under this one, one level deep. */
  children?: ToolCallView[]
}

interface ToolsUsedProps {
  calls: ToolCallView[]
  streaming: boolean
  className?: string
}

/** Tool calls of a turn as a Task step list, collapsed into one line. */
function ToolsUsed({ calls, streaming, className }: ToolsUsedProps) {
  if (calls.length === 0) return null

  const total = calls.reduce((n, c) => n + 1 + (c.children?.length ?? 0), 0)

  return (
    <Task
      title={`Tools used (${total})`}
      status={streaming ? "running" : "done"}
      className={className}
    >
      {calls.map((call, i) => (
        <TaskItem key={i}>
          <ToolEntry call={call} />
          {call.children && call.children.length > 0 && (
            <div data-slot="ai-tool-children" className="mt-0.5 ml-4 flex flex-col gap-0.5">
              {call.children.map((child, j) => (
                <ToolEntry key={j} call={child} />
              ))}
            </div>
          )}
        </TaskItem>
      ))}
    </Task>
  )
}

/** One bullet, icon plus label. Arguments and result are a click away. */
function ToolEntry({ call }: { call: ToolCallView }) {
  const Icon = toolIcon(call.name)

  const snippet = argsSnippet(call.args)

  return (
    <Collapsible data-slot="ai-tool-entry" className="w-full">
      <CollapsibleTrigger className="group/tool-entry flex w-full items-start gap-2 rounded-[0.375rem] px-1.5 py-0.5 text-left text-xs outline-none hover:bg-list-item-hover focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
        <span
          className={cn("mt-0.5 shrink-0", call.state === "incomplete" && "opacity-40")}
          data-state={call.state}
          aria-hidden
        >
          {call.state === "running" ? (
            <Spinner className="size-3.5 [&_svg]:size-3.5" />
          ) : (
            <Icon className="size-3.5 text-muted-foreground" />
          )}
        </span>
        <span className="min-w-0 break-all">
          {call.agent && (
            <Badge variant="secondary" className="mr-1.5 align-middle">
              {call.agent}
            </Badge>
          )}
          <span className="font-medium">{call.name}</span>
          {snippet && <span className="text-muted-foreground"> {snippet}</span>}
        </span>
        <ChevronDown className="ml-auto size-3.5 shrink-0 text-muted-foreground opacity-0 transition-[transform,opacity] group-hover/tool-entry:opacity-100 group-data-[panel-open]/tool-entry:rotate-180 group-data-[panel-open]/tool-entry:opacity-100" />
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-2 px-1.5 pt-1 pb-2 pl-8">
        <ToolInput input={call.args} />
        <ToolOutput output={call.summary} />
      </CollapsibleContent>
    </Collapsible>
  )
}

function ToolInput({ input, className }: { input: unknown; className?: string }) {
  return (
    <ToolSection label="Arguments" className={className} dataSlot="ai-tool-input">
      <pre className="overflow-x-auto rounded-[0.375rem] bg-surface-low p-2 font-mono text-[11px] leading-relaxed">
        {formatJson(input)}
      </pre>
    </ToolSection>
  )
}

function ToolOutput({ output, className }: { output?: string; className?: string }) {
  if (!output) return null

  return (
    <ToolSection label="Result" className={className} dataSlot="ai-tool-output">
      <p className="text-xs whitespace-pre-wrap text-muted-foreground">{output}</p>
    </ToolSection>
  )
}

interface ToolSectionProps {
  label: string
  dataSlot: string
  className?: string
  children: ReactNode
}

function ToolSection({ label, dataSlot, className, children }: ToolSectionProps) {
  return (
    <div data-slot={dataSlot} className={cn("flex flex-col gap-1", className)}>
      <span className="text-[10px] font-medium tracking-wide text-muted-foreground uppercase">
        {label}
      </span>
      {children}
    </div>
  )
}

const SNIPPET_MAX = 60

/** The first string in the arguments, standing in for the whole call. */
function argsSnippet(args: unknown): string {
  if (!args || typeof args !== "object") return ""

  for (const value of Object.values(args as Record<string, unknown>)) {
    if (typeof value === "string" && value.trim()) {
      const text = value.trim()
      return text.length > SNIPPET_MAX ? `${text.slice(0, SNIPPET_MAX)}…` : text
    }
  }
  return ""
}

/** Pretty-print anything, including the values JSON refuses to serialize. */
function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2) ?? String(value)
  } catch {
    return String(value)
  }
}

export { ToolsUsed }
export type { ToolCallView, ToolState }
