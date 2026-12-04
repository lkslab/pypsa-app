/**
 * The source picker: a scrollable listbox over one channel's picker
 * vocabulary, shared by the channel chips and the More popover. Pure props
 * in, rendered DOM out - no query harness needed.
 */
import { Clock } from "lucide-react"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"
import { formatSourceRef, type PickerGroup, type SourceRef } from "./model"

function rowClassName(selected: boolean) {
  return cn(
    "flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent",
    selected && "bg-accent",
  )
}

export function SourcePicker(props: {
  groups: PickerGroup[]
  value: SourceRef | null
  onChange: (ref: SourceRef | null) => void
}) {
  const { groups, value, onChange } = props
  const valueKey = value ? formatSourceRef(value) : null

  return (
    <div role="listbox" className="max-h-72 overflow-y-auto">
      <button
        type="button"
        role="option"
        aria-selected={valueKey === null}
        onClick={() => onChange(null)}
        className={rowClassName(valueKey === null)}
      >
        None
      </button>
      {groups.map((group) => (
        <div key={group.label}>
          <div className="px-2 pt-2 pb-1 text-xs font-medium text-muted-foreground">
            {group.label}
          </div>
          {group.items.map((item) => {
            const key = formatSourceRef(item.ref)
            const selected = valueKey !== null && key === valueKey
            return (
              <button
                key={key}
                type="button"
                role="option"
                aria-selected={selected}
                onClick={() => onChange(item.ref)}
                className={rowClassName(selected)}
              >
                {item.description ? (
                  <Tooltip>
                    <TooltipTrigger render={<span />}>{item.label}</TooltipTrigger>
                    <TooltipContent>{item.description}</TooltipContent>
                  </Tooltip>
                ) : (
                  <span>{item.label}</span>
                )}
                {item.unit !== null && (
                  <span className="text-xs text-muted-foreground">{item.unit}</span>
                )}
                {item.timeVarying && (
                  <Clock className="size-3 text-muted-foreground" aria-label="time-varying" />
                )}
              </button>
            )
          })}
        </div>
      ))}
    </div>
  )
}
