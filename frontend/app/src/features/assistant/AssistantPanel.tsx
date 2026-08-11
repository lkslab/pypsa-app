import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { Bot, Send, Sparkles, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Textarea } from "@/components/ui/textarea"
import type { NetworkResponse } from "@/lib/api/client"
import { formatBytes } from "@/lib/format"
import { componentCounts } from "@/lib/registry/components"
import { cn } from "@/lib/utils"

interface Message {
  role: "user" | "assistant"
  text: string
  at: number
}

const COMMANDS = [
  { cmd: "/summarise", hint: "Summarise this network" },
  { cmd: "/capacity-mix", hint: "Describe the capacity mix by carrier" },
  { cmd: "/cost-breakdown", hint: "Break down system cost components" },
  { cmd: "/sanity-check", hint: "Check the network for common issues" },
]

const storageKey = (networkId: string) => `pypsa-assistant-${networkId}`

// ponytail: canned handlers over cached data — swap for a real LLM endpoint when one exists
function answer(command: string, network: NetworkResponse | undefined): string {
  if (!network) return "I don't have the network loaded yet — try again in a moment."
  const counts = componentCounts(network.components_count) ?? {}
  const carriers = (network.facets as { carriers?: Record<string, unknown> } | null)?.carriers ?? {}
  const dims = network.dimensions

  switch (command) {
    case "/summarise": {
      const parts = Object.entries(counts)
        .filter(([, n]) => n > 0)
        .map(([k, n]) => `${n} ${k}`)
        .join(", ")
      return [
        `**${network.name || network.filename}**`,
        ``,
        `Components: ${parts || "none"}.`,
        dims ? `Snapshots: ${dims.timesteps.count}${dims.timesteps.freq ? ` (${dims.timesteps.freq})` : ""}, periods: ${dims.periods.count}, scenarios: ${dims.scenarios.count}.` : "",
        `File: ${formatBytes(network.file_size)} (${network.filename}), owned by ${network.owner.username}, ${network.visibility}.`,
      ]
        .filter(Boolean)
        .join("\n")
    }
    case "/capacity-mix": {
      const names = Object.keys(carriers)
      if (!names.length)
        return "No carrier facets are available for this network. Open the Report view and add an *Installed Capacity* block grouped by carrier for the full picture."
      return [
        `This network defines ${names.length} bus carrier${names.length > 1 ? "s" : ""}: ${names.join(", ")}.`,
        ``,
        `For exact numbers, add an **Installed Capacity** bar chart to the report (grouped by carrier) — it uses the real statistics API.`,
      ].join("\n")
    }
    case "/cost-breakdown":
      return [
        `To break down costs, the useful statistics are:`,
        `- **capex** / **installed_capex** — investment costs`,
        `- **opex** — operational costs`,
        `- **system_cost** — total`,
        ``,
        `Add these as report blocks; I can't compute them inline yet.`,
      ].join("\n")
    case "/sanity-check": {
      const issues: string[] = []
      if (!counts.Bus) issues.push("- No buses found — the network topology is empty.")
      if (!counts.Generator && !counts.Store && !counts.StorageUnit)
        issues.push("- No supply components (generators/stores) found.")
      if (!counts.Load) issues.push("- No loads defined — nothing to serve.")
      if (network.file_missing) issues.push("- The underlying file is missing on the server!")
      if (!dims?.timesteps.count) issues.push("- No snapshots defined.")
      return issues.length
        ? `I checked the cached metadata:\n${issues.join("\n")}`
        : "Basic checks pass: buses, injectors, loads and snapshots are all present. For deeper validation run the network through PyPSA's consistency check."
    }
    default:
      return `I'm a mocked preview assistant. Try one of the commands: ${COMMANDS.map((c) => c.cmd).join(", ")}.`
  }
}

export function AssistantPanel({ networkId }: { networkId: string }) {
  const qc = useQueryClient()
  const [messages, setMessages] = useState<Message[]>([])
  const [input, setInput] = useState("")
  const [thinking, setThinking] = useState(false)
  const bottomRef = useRef<HTMLDivElement>(null)
  const replyTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    try {
      const raw = localStorage.getItem(storageKey(networkId))
      setMessages(raw ? (JSON.parse(raw) as Message[]) : [])
    } catch {
      setMessages([])
    }
    setThinking(false)
    // A pending reply belongs to the network that asked for it — letting it land
    // after a switch would write that answer into the new network's history.
    return () => {
      if (replyTimer.current) clearTimeout(replyTimer.current)
      replyTimer.current = null
    }
  }, [networkId])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" })
  }, [messages, thinking])

  const save = (msgs: Message[]) => {
    setMessages(msgs)
    localStorage.setItem(storageKey(networkId), JSON.stringify(msgs.slice(-100)))
  }

  const send = (text: string) => {
    const trimmed = text.trim()
    if (!trimmed || thinking) return
    const next: Message[] = [...messages, { role: "user", text: trimmed, at: Date.now() }]
    save(next)
    setInput("")
    setThinking(true)
    replyTimer.current = setTimeout(() => {
      replyTimer.current = null
      const network = qc.getQueryData<NetworkResponse>(["network", networkId])
      const command = trimmed.startsWith("/") ? trimmed.split(/\s/)[0] : ""
      save([...next, { role: "assistant", text: answer(command, network), at: Date.now() }])
      setThinking(false)
    }, 600)
  }

  const showCommands = input.startsWith("/")
  const matching = COMMANDS.filter((c) => c.cmd.startsWith(input.trim().split(/\s/)[0] ?? ""))

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b bg-accent/40 px-3 py-1.5 text-xs text-muted-foreground">
        <Sparkles className="size-3.5" />
        Preview — responses are mocked.
        <Button
          variant="ghost"
          size="icon"
          className="ml-auto size-5"
          onClick={() => save([])}
          title="Clear conversation"
        >
          <Trash2 className="size-3" />
        </Button>
      </div>

      <ScrollArea className="min-h-0 flex-1">
        <div className="flex flex-col gap-3 p-3">
          {messages.length === 0 && (
            <div className="flex flex-col items-center gap-2 py-8 text-center text-sm text-muted-foreground">
              <Bot className="size-6" />
              <p>Ask about this network, or use a command:</p>
              <div className="flex flex-col gap-1">
                {COMMANDS.map((c) => (
                  <button
                    key={c.cmd}
                    className="rounded-md border bg-card px-2 py-1 text-xs hover:bg-list-item-hover"
                    onClick={() => send(c.cmd)}
                  >
                    <span className="font-mono">{c.cmd}</span> — {c.hint}
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m, i) => (
            <div
              key={i}
              className={cn(
                "max-w-[85%] whitespace-pre-wrap rounded-lg px-3 py-2 text-sm",
                m.role === "user"
                  ? "self-end bg-primary text-primary-foreground"
                  : "self-start border bg-card",
              )}
            >
              {m.text}
            </div>
          ))}
          {thinking && (
            <div className="self-start rounded-lg border bg-card px-3 py-2 text-sm text-muted-foreground">
              …
            </div>
          )}
          <div ref={bottomRef} />
        </div>
      </ScrollArea>

      {showCommands && matching.length > 0 && (
        <div className="border-t bg-popover px-2 py-1">
          {matching.map((c) => (
            <button
              key={c.cmd}
              className="flex w-full items-baseline gap-2 rounded px-2 py-1 text-left text-sm hover:bg-list-item-hover"
              onClick={() => send(c.cmd)}
            >
              <span className="font-mono text-xs">{c.cmd}</span>
              <span className="text-xs text-muted-foreground">{c.hint}</span>
            </button>
          ))}
        </div>
      )}

      <div className="flex items-end gap-2 border-t p-2">
        <Textarea
          rows={1}
          placeholder="Ask, or type / for commands…"
          className="max-h-28 min-h-9 resize-none"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault()
              send(input)
            }
          }}
        />
        <Button size="icon" className="size-9 shrink-0" onClick={() => send(input)} disabled={thinking}>
          <Send className="size-4" />
        </Button>
      </div>
    </div>
  )
}
