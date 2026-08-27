"use client"

import { useState } from "react"
import { ChevronsUpDown } from "lucide-react"

import { cn } from "@/lib/utils"
import { buttonVariants } from "@/components/ui/button"
import {
  Command,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"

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
  "aria-label"?: string
}

/**
 * Single-select picker for option lists too long to scan in a plain Select.
 * A search box filters on label plus keywords, and choosing an option reports
 * its value and closes the popup.
 */
export function Combobox({
  options,
  value,
  onSelect,
  placeholder = "Select…",
  emptyText = "No results.",
  className,
  "aria-label": ariaLabel,
}: ComboboxProps) {
  const [open, setOpen] = useState(false)
  const selected = options.find((o) => o.value === value)

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <button
            type="button"
            role="combobox"
            aria-expanded={open}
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
      <PopoverContent className="w-(--anchor-width) p-0" align="start">
        <Command>
          <CommandInput placeholder="Search…" />
          <CommandList>
            <CommandEmpty>{emptyText}</CommandEmpty>
            {options.map((option) => (
              <CommandItem
                key={option.value}
                value={option.value}
                keywords={[option.label, ...(option.keywords ?? [])]}
                data-checked={option.value === value ? "true" : undefined}
                // cmdk lowercases the onSelect argument, so read the value from the closure.
                onSelect={() => {
                  void onSelect(option.value)
                  setOpen(false)
                }}
              >
                <span className="truncate">{option.label}</span>
              </CommandItem>
            ))}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  )
}
