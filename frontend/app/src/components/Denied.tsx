import { type ReactNode } from "react"

/**
 * A tab whose content the server will not serve. Tab content never navigates —
 * the store owns what shows where (see stores/tabs.ts) — so a denied surface
 * explains itself in place rather than redirecting the whole workbench.
 */
export function Denied({ children }: { children: ReactNode }) {
  return (
    <div className="flex h-full items-center justify-center p-8 text-center text-sm text-muted-foreground">
      {children}
    </div>
  )
}
