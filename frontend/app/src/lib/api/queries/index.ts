/**
 * The cached reads and writes of the domain — networks, components, reports,
 * runs, users. A component calls a hook and reads isPending; it never picks an
 * invalidation key or catches an ApiError itself. Mutations declare their own
 * invalidations, their success toast and `onError: showApiError`.
 *
 * Nothing that talks to the backend lives outside lib/api/: `fetch(`,
 * `new EventSource(` and `useMutation(` appear only under it, and the client, the
 * stream and the query client stay internal. oxlint and layers.test.ts enforce
 * this, and that only the listed files opt a read out of the error boundary.
 * Components import `toast` from here too, never from sonner.
 *
 * Deletes reset the detail query and never touch the workspace. The rest of lib/ is a leaf.
 *
 * The rule: every read is a `queryOptions()` factory plus a `use<Thing>` hook
 * that wraps it, and keys colocate per domain, each file exporting its
 * `<domain>Keys` (one root literal per domain, no root shared between files).
 * Mutations name the keys they stale through those factories, never a literal.
 * The only bypasses are the ones the lint rules permit; keys.test.ts
 * checks the key side structurally.
 *
 * One file per domain (auth, networks, projects, reports, runs, admin, agent,
 * feedback, settings, charts, boards, models, me), and shared.ts for the filter AST and the error
 * toast. This barrel is the module's public surface: every caller imports
 * `@/lib/api/queries` rather than a file underneath it.
 */
export * from "./shared"
export * from "./auth"
export * from "./networks"
export * from "./models"
export * from "./projects"
export * from "./reports"
export * from "./runs"
export * from "./admin"
export * from "./me"
export * from "./agent"
export * from "./feedback"
export * from "./settings"
export * from "./charts"
export * from "./boards"
