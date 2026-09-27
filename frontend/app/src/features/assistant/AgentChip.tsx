/**
 * The session's active agent as a read-only chip in the composer toolbar,
 * beside the tile chip: "Study" once the interview is on, "Playground" once
 * a chat moved there (a chat opened from the playground tile already shows
 * that tile, so no second chip). Bob, the default, and an agent this build
 * does not know render nothing.
 */
import { BookOpenCheck, SquareDashed, type LucideIcon } from "lucide-react"

const AGENTS: Record<string, { label: string; icon: LucideIcon }> = {
  study: { label: "Study", icon: BookOpenCheck },
  playground: { label: "Playground", icon: SquareDashed },
}

export function AgentChip({ agent }: { agent: string }) {
  const entry = AGENTS[agent]
  if (!entry) return null
  const Icon = entry.icon
  return (
    <span
      data-slot="agent-chip"
      className="inline-flex h-8 w-fit items-center gap-1.5 rounded-md border bg-card px-2 text-xs"
    >
      <Icon className="size-3.5 text-muted-foreground" aria-hidden="true" />
      <span className="whitespace-nowrap">{entry.label}</span>
    </span>
  )
}
