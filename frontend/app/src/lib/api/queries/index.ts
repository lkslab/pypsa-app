/**
 * The cached reads and writes of the domain — networks, components, reports,
 * runs, users. A component calls a hook and reads isPending; it never picks an
 * invalidation key or catches an ApiError itself. Mutations declare their own
 * invalidations, their success toast and `onError: showApiError`.
 *
 * Three kinds of call deliberately stay outside, because react-query's cache is
 * not what they need:
 *   - session bootstrap (stores/auth.ts) branches on auth_enabled, and 401 for
 *     an anonymous session in server mode, to decide the app's mode before any of
 *     this exists;
 *   - composite readers (features/reports/data.ts) fan out several requests
 *     and reshape them, then hand the result to a hook here or to their own
 *     useQuery, over its own raw-client transport (features/reports/stat-batcher.ts);
 *   - lib/api/tasks.ts is the polling transport the task-backed mutations above
 *     are built on.
 * Anything else that talks to the backend belongs under this directory.
 *
 * This directory, ../tasks.ts, and ../../open.ts import from stores/, the only
 * places under lib/ that do. This is deliberate, because a write's
 * consequences reach past the cache, so deleting a network closes the tab
 * pointing at it and a background task reports its progress. The rest of
 * lib/ is a leaf.
 *
 * One file per domain (auth, networks, projects, reports, runs, admin, agent,
 * settings), keys.ts for the cache-key factories every hook and mutation draws
 * from (plus the invalidations that pair an owner list with its admin mirror),
 * and shared.ts for the filter AST, the error toast, and the visibility
 * sentence. This barrel is the module's public surface: every caller imports
 * `@/lib/api/queries` rather than a file underneath it.
 */
export * from "./keys"
export * from "./shared"
export * from "./auth"
export * from "./networks"
export * from "./projects"
export * from "./reports"
export * from "./runs"
export * from "./admin"
export * from "./agent"
export * from "./settings"
