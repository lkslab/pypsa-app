"use client"

import { Combobox as ComboboxPrimitive } from "@base-ui/react/combobox"
import { CheckIcon, ChevronsUpDown, SearchIcon } from "lucide-react"

import { commandScore } from "@/lib/command-score"
import { cn } from "@/lib/utils"
import { buttonVariants } from "@/components/ui/button-variants"
import { InputGroup, InputGroupAddon } from "@/components/ui/input-group"

export interface ComboboxOption {
  value: string
  label: string
  keywords?: string[]
}

interface ComboboxProps {
  options: ComboboxOption[]
  value: string | null
  onSelect: (value: string) => void | Promise<void>
  placeholder?: string
  emptyText?: string
  className?: string
  disabled?: boolean
  "aria-label"?: string
  /**
   * Reports the raw text as it's typed, for a caller driving `options` from a
   * server search (e.g. a remote member lookup) rather than a fixed list.
   */
  onQueryChange?: (query: string) => void
  /**
   * Overrides the default label/keyword fuzzy filter. Pass `() => true` when
   * `options` already reflects the query (server-side search), so the result
   * isn't narrowed a second time on the client.
   */
  filter?: (option: ComboboxOption, query: string) => boolean
}

/**
 * Single-select picker for option lists too long to scan in a plain Select.
 * A search box fuzzy-filters on label plus keywords, and choosing an option
 * reports its value and closes the popup.
 */
export function Combobox({
  options,
  value,
  onSelect,
  placeholder = "Select…",
  emptyText = "No results.",
  className,
  disabled,
  "aria-label": ariaLabel,
  onQueryChange,
  filter,
}: ComboboxProps) {
  const selected = options.find((o) => o.value === value) ?? null

  return (
    <ComboboxPrimitive.Root
      items={options}
      value={selected}
      disabled={disabled}
      onValueChange={(option) => {
        if (option) void onSelect(option.value)
      }}
      onInputValueChange={onQueryChange}
      isItemEqualToValue={(a, b) => a.value === b.value}
      filter={
        filter ??
        ((option, query) =>
          commandScore(option.label, query, [option.value, ...(option.keywords ?? [])]) > 0)
      }
      autoHighlight
    >
      <ComboboxPrimitive.Trigger
        render={
          <button
            type="button"
            aria-label={ariaLabel}
            className={cn(
              buttonVariants({ variant: "outline" }),
              "justify-between font-normal",
              className,
            )}
          >
            <span className="truncate">{selected?.label ?? placeholder}</span>
            <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
          </button>
        }
      />
      <ComboboxPrimitive.Portal>
        <ComboboxPrimitive.Positioner align="start" sideOffset={4} className="isolate z-50">
          <ComboboxPrimitive.Popup className="z-50 flex w-(--anchor-width) origin-(--transform-origin) flex-col rounded-lg bg-popover p-1 text-sm text-popover-foreground shadow-md ring-1 ring-foreground/10 outline-hidden duration-100 data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95 data-closed:animate-out data-closed:fade-out-0 data-closed:zoom-out-95">
            <div className="p-1 pb-0">
              <InputGroup className="h-8! rounded-lg! border-input/30 bg-input/30 shadow-none! *:data-[slot=input-group-addon]:pl-2!">
                <ComboboxPrimitive.Input
                  placeholder="Search…"
                  className="w-full text-sm outline-hidden"
                />
                <InputGroupAddon>
                  <SearchIcon className="size-4 shrink-0 opacity-50" />
                </InputGroupAddon>
              </InputGroup>
            </div>
            <ComboboxPrimitive.Empty className="py-6 text-center text-sm empty:p-0">
              {emptyText}
            </ComboboxPrimitive.Empty>
            <ComboboxPrimitive.List className="no-scrollbar max-h-72 scroll-py-1 overflow-x-hidden overflow-y-auto p-1 outline-none">
              {(option: ComboboxOption) => (
                <ComboboxPrimitive.Item
                  key={option.value}
                  value={option}
                  className="relative flex cursor-default items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-hidden select-none data-[highlighted]:bg-muted data-[highlighted]:text-foreground"
                >
                  <span className="truncate">{option.label}</span>
                  <ComboboxPrimitive.ItemIndicator className="ml-auto">
                    <CheckIcon className="size-4" />
                  </ComboboxPrimitive.ItemIndicator>
                </ComboboxPrimitive.Item>
              )}
            </ComboboxPrimitive.List>
          </ComboboxPrimitive.Popup>
        </ComboboxPrimitive.Positioner>
      </ComboboxPrimitive.Portal>
    </ComboboxPrimitive.Root>
  )
}
