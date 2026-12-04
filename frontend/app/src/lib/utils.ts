import { clsx, type ClassValue } from "clsx"
import { extendTailwindMerge } from "tailwind-merge"

export const Z_LEVELS = ["raised", "sticky", "pinned", "overlay"] as const

const twMerge = extendTailwindMerge({
  extend: { classGroups: { z: [{ z: [...Z_LEVELS] }] } },
})

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}
