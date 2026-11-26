/**
 * The Trace tab's right pane, showing one span's metadata plus the raw
 * model-call attributes pydantic-ai's instrumentation attaches (system
 * instructions, input/output messages, tool definitions) - each straight from
 * `SpanDetail.attributes`, absent sections omitted.
 */
import type { ReactNode } from "react"
import type { SpanDetail } from "@/lib/api/client"
import { cn } from "@/lib/utils"

interface MessagePart {
  type?: string
  content?: unknown
}

interface ChatMessage {
  role?: string
  parts?: MessagePart[]
}

interface ToolDefinition {
  name?: string
  description?: string
  parameters?: unknown
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined
}

/** The text of a `gen_ai.system_instructions`-shaped part list, joined by line. */
function partsText(value: unknown): string {
  return asArray(value)
    .map((part) => {
      const p = part as MessagePart
      return typeof p.content === "string" ? p.content : JSON.stringify(p)
    })
    .join("\n")
}

function partKinds(parts: unknown): string {
  const kinds = asArray(parts).map((part) => (part as MessagePart).type ?? "?")
  return kinds.length > 0 ? kinds.join(", ") : "empty"
}

function MetaRow({ label, value }: { label: string; value: string | undefined }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="truncate font-mono">{value ?? "–"}</dd>
    </>
  )
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded-md border border-border">
      <div className="border-b border-border px-3 py-1.5 text-xs font-medium text-muted-foreground">{title}</div>
      <div className="p-2">{children}</div>
    </div>
  )
}

function Pre({ children }: { children: string }) {
  return (
    <pre className={cn("max-h-64 overflow-auto rounded bg-muted p-2 font-mono text-xs whitespace-pre-wrap")}>
      {children}
    </pre>
  )
}

export function SpanDetailPanel({ detail }: { detail: SpanDetail }) {
  const attributes = detail.attributes
  const instructions = attributes["gen_ai.system_instructions"]
  const inputMessages = asArray(attributes["gen_ai.input.messages"]) as ChatMessage[]
  const toolDefinitions = asArray(attributes["gen_ai.tool.definitions"]) as ToolDefinition[]
  const outputMessages = attributes["gen_ai.output.messages"]
  const provider = asString(attributes["gen_ai.provider.name"])
  const conversationId = asString(attributes["gen_ai.conversation.id"])
  const usage =
    detail.input_tokens !== null || detail.output_tokens !== null
      ? `${detail.input_tokens ?? "–"} in / ${detail.output_tokens ?? "–"} out`
      : undefined

  return (
    <div className="flex flex-col gap-3 p-3">
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <MetaRow label="Model" value={detail.model ?? undefined} />
        <MetaRow label="Provider" value={provider} />
        <MetaRow label="Conversation" value={conversationId} />
        <MetaRow label="Duration" value={`${detail.duration_ms.toFixed(1)} ms`} />
        <MetaRow label="Usage" value={usage} />
      </dl>

      {instructions !== undefined && (
        <Card title="System instructions">
          <Pre>{partsText(instructions)}</Pre>
        </Card>
      )}

      {inputMessages.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-xs font-medium text-muted-foreground">Input messages</p>
          {inputMessages.map((message, index) => (
            <Card key={index} title={`${message.role ?? "unknown"} · ${partKinds(message.parts)}`}>
              <Pre>{JSON.stringify(message, null, 2)}</Pre>
            </Card>
          ))}
        </div>
      )}

      {toolDefinitions.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-xs font-medium text-muted-foreground">Tool definitions</p>
          {toolDefinitions.map((tool, index) => (
            <Card key={index} title={tool.name ?? "unnamed tool"}>
              {tool.description && <p className="mb-1 text-xs text-muted-foreground">{tool.description}</p>}
              <Pre>{JSON.stringify(tool.parameters ?? {}, null, 2)}</Pre>
            </Card>
          ))}
        </div>
      )}

      {outputMessages !== undefined && (
        <Card title="Output">
          <Pre>{JSON.stringify(outputMessages, null, 2)}</Pre>
        </Card>
      )}
    </div>
  )
}
