import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

/** Empty text is unset, an unparsable one too. */
export function numberOrNull(text: string, parse: (s: string) => number): number | null {
  const trimmed = text.trim()
  if (trimmed === "") return null
  const n = parse(trimmed)
  return Number.isNaN(n) ? null : n
}
