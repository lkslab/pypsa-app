import type { components } from "@/lib/api/schema"
import { cn } from "@/lib/utils"
import { topicIcon } from "./topic-icon"

/**
 * The hero's study-topic tiles, at most one picked, owned by the caller.
 */
export function TopicTiles({
  topics,
  picked,
  onPick,
}: {
  topics: components["schemas"]["TopicTile"][]
  picked: string | null
  onPick: (id: string | null) => void
}) {
  if (topics.length === 0) return null
  return (
    <div
      role="group"
      aria-label="Study topics"
      className="grid grid-cols-2 gap-1 rounded-lg bg-surface-low p-1 dark:bg-card md:grid-cols-3 lg:grid-cols-4"
    >
      {topics.map((t) => {
        const Icon = topicIcon(t.id)
        const isPicked = picked === t.id
        return (
          <button
            key={t.id}
            type="button"
            title={t.question}
            aria-pressed={isPicked}
            onClick={() => onPick(isPicked ? null : t.id)}
            className={cn(
              "group flex flex-col items-start gap-2 rounded-sm border p-3 text-left text-sm transition-colors max-md:min-h-11 focus-visible:-outline-offset-2",
              isPicked
                ? "border-ring bg-accent text-accent-foreground"
                : "border-transparent hover:bg-list-item-hover",
            )}
          >
            <Icon
              className={cn(
                "size-8 transition-colors group-hover:text-foreground",
                isPicked ? "text-foreground" : "text-muted-foreground",
              )}
            />
            <span className="font-medium">{t.title}</span>
          </button>
        )
      })}
    </div>
  )
}
