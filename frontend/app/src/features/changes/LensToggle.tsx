/**
 * A segmented control for switching between peer lenses of one entity (Map/Tables
 * for networks, Summary/Diff for changes). Stateless and controlled, it reads
 * as one choice and rides inside the IdentityBar's actions slot.
 */
import type { LucideIcon } from "lucide-react"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"

export interface LensOption<T extends string> {
  id: T
  label: string
  /** Omit for label-only lenses like a run's config (Deviations/Raw). Present for networks. */
  icon?: LucideIcon
}

export function LensToggle<T extends string>({
  options,
  value,
  onChange,
  className,
}: {
  options: LensOption<T>[]
  value: T
  onChange: (id: T) => void
  className?: string
}) {
  return (
    <ToggleGroup
      variant="outline"
      spacing={0}
      size="sm"
      value={[value]}
      // A segmented control always keeps one selection, so ignore a deselect.
      onValueChange={(v) => v[0] && onChange(v[0] as T)}
      className={className}
    >
      {options.map((option) => {
        const Icon = option.icon
        return (
          <ToggleGroupItem key={option.id} value={option.id} aria-label={option.label}>
            {Icon && <Icon className="size-3.5" />}
            {option.label}
          </ToggleGroupItem>
        )
      })}
    </ToggleGroup>
  )
}
