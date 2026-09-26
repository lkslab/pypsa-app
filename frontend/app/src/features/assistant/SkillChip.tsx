/**
 * The session's active skill as a read-only chip in the composer toolbar,
 * beside the tile chip: "Study" once the interview is on, "Playground" once
 * a chat moved there (a chat opened from the playground tile already shows
 * that tile, so no second chip). A skill this build does not know renders
 * nothing.
 */
import { BookOpenCheck, SquareDashed, type LucideIcon } from "lucide-react"

const SKILLS: Record<string, { label: string; icon: LucideIcon }> = {
  study: { label: "Study", icon: BookOpenCheck },
  playground: { label: "Playground", icon: SquareDashed },
}

export function SkillChip({ skill }: { skill: string }) {
  const entry = SKILLS[skill]
  if (!entry) return null
  const Icon = entry.icon
  return (
    <span
      data-slot="skill-chip"
      className="inline-flex h-8 w-fit items-center gap-1.5 rounded-md border bg-card px-2 text-xs"
    >
      <Icon className="size-3.5 text-muted-foreground" aria-hidden="true" />
      <span className="whitespace-nowrap">{entry.label}</span>
    </span>
  )
}
