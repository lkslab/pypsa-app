/** JupyterLab-style filesystem browser to pick a directory (project) or `.nc` file (network) to register. Local mode only. */
import { memo, useCallback, useEffect, useRef, useState, type ReactNode } from "react"
import { FileText, Folder, GitBranch, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Row } from "@/components/list-rows"
import { QueryBoundary } from "@/components/QueryBoundary"
import { useBrowseDirectory } from "@/lib/api/queries"
import { useFileChooserStore } from "./file-chooser"
import { PathBar } from "./PathBar"

type Listing = NonNullable<ReturnType<typeof useBrowseDirectory>["data"]>

/**
 * Reads one directory and hands the result up. Lives inside its own boundary
 * so a failed read leaves the path bar and up navigation usable.
 */
function DirectoryLoader({
  cwd,
  onData,
  onFetching,
}: {
  cwd: string | undefined
  onData: (data: Listing) => void
  onFetching: (fetching: boolean) => void
}) {
  const { data, isFetching } = useBrowseDirectory(cwd)
  useEffect(() => {
    onFetching(isFetching)
    return () => onFetching(false)
  }, [isFetching, onFetching])
  useEffect(() => {
    if (data) onData(data)
  }, [data, onData])
  return null
}

export type ChooserPick = { path: string; kind: "dir" | "file" }

/** How long a run of typed characters counts as one jump-to-name query. */
const TYPEAHEAD_MS = 700

// Memoized so typing in a host dialog's other inputs does not re-render every
// directory row (holds only for callers passing a stable onConfirm).
export const FileChooser = memo(function FileChooser({
  select,
  confirmLabel,
  onConfirm,
  busy,
  footerStart,
}: {
  /** "dir": only folders selectable, .nc rows greyed. "any": folders and .nc files. */
  select: "dir" | "any"
  /** Label of the confirm button, e.g. "Open", "Use this folder". */
  confirmLabel: string
  onConfirm: (pick: ChooserPick) => void
  /** Set while the caller's mutation runs, disables confirm and shows a spinner. */
  busy?: boolean
  /** Rendered before the confirm button, e.g. a dialog's Cancel action. */
  footerStart?: ReactNode
}) {
  const [cwd, setCwd] = useState<string | undefined>(() => useFileChooserStore.getState().lastDir)
  const [isFetching, setIsFetching] = useState(false)

  // Kept separate from the read so a navigation in flight keeps showing the old listing.
  const [shown, setShown] = useState<Listing | undefined>(undefined)
  const onData = useCallback((data: Listing) => {
    setShown(data)
    useFileChooserStore.getState().setLastDir(data.path)
  }, [])

  // A remembered or typed directory that is gone falls back to the default root.
  const resetToRoot = () => {
    useFileChooserStore.setState({ lastDir: undefined })
    setShown(undefined)
    setCwd(undefined)
  }

  const [highlight, setHighlight] = useState<ChooserPick | null>(null)
  useEffect(() => setHighlight(null), [cwd])

  const typeahead = useRef("")
  const typeaheadTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const rowRefs = useRef(new Map<string, HTMLElement>())
  const listRef = useRef<HTMLDivElement>(null)

  const entries = shown?.entries ?? []
  const selectable = (kind: "dir" | "file") => kind === "dir" || select === "any"
  const navigable = entries.filter((e) => selectable(e.kind))

  const navigate = (path: string) => setCwd(path)

  const highlightRow = (pick: ChooserPick) => {
    setHighlight(pick)
    rowRefs.current.get(pick.path)?.scrollIntoView({ block: "nearest" })
    // A mouse click focuses the row itself, so keyboard nav would go nowhere
    // once that row unmounts on navigation.
    listRef.current?.focus()
  }

  const moveHighlight = (step: 1 | -1) => {
    if (navigable.length === 0) return
    const at = highlight ? navigable.findIndex((e) => e.path === highlight.path) : -1
    const next = Math.min(Math.max(at + step, 0), navigable.length - 1)
    const target = navigable[next]
    highlightRow({ path: target.path, kind: target.kind })
  }

  const activate = (pick: ChooserPick) => {
    if (pick.kind === "dir") navigate(pick.path)
    else onConfirm(pick)
  }

  const onListKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault()
      moveHighlight(1)
    } else if (e.key === "ArrowUp") {
      e.preventDefault()
      moveHighlight(-1)
    } else if (e.key === "Backspace") {
      if (shown?.parent) navigate(shown.parent)
    } else if (e.key === "Enter") {
      if (highlight) activate(highlight)
    } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      typeahead.current += e.key
      const query = typeahead.current.toLowerCase()
      const match = navigable.find((entry) => entry.name.toLowerCase().startsWith(query))
      if (match) highlightRow({ path: match.path, kind: match.kind })
      clearTimeout(typeaheadTimer.current)
      typeaheadTimer.current = setTimeout(() => {
        typeahead.current = ""
      }, TYPEAHEAD_MS)
    }
  }

  // No highlight means confirm targets the open folder, valid since both select modes allow picking a directory.
  const dirIsAPick = select === "dir" || select === "any"
  const confirm = () => {
    if (highlight) onConfirm(highlight)
    else if (shown && dirIsAPick) onConfirm({ path: shown.path, kind: "dir" })
  }

  const footerPath = highlight?.path ?? shown?.path ?? ""

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-5">
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border">
        <PathBar path={shown?.path ?? cwd ?? ""} onNavigate={navigate} />
        <div className="h-px shrink-0 overflow-hidden bg-border">
          {isFetching && <div className="h-full w-full animate-pulse bg-primary" />}
        </div>
        <div
          ref={listRef}
          role="listbox"
          aria-label="Files"
          tabIndex={0}
          onKeyDown={onListKeyDown}
          className="min-h-0 flex-1 overflow-y-auto focus-visible:-outline-offset-2"
        >
          <QueryBoundary
            resetKey={cwd}
            onNotFound={() => {
              if (cwd !== undefined) resetToRoot()
            }}
            notFound={
              <p className="px-3 py-8 text-center text-xs text-muted-foreground">
                That folder no longer exists. Showing the default folder.
              </p>
            }
          >
            <DirectoryLoader cwd={cwd} onData={onData} onFetching={setIsFetching} />
          </QueryBoundary>
          {shown && entries.length === 0 && (
            <p className="px-3 py-8 text-center text-xs text-muted-foreground">
              Nothing to show here.
            </p>
          )}
          {entries.map((entry) => {
            const disabled = !selectable(entry.kind)
            const isHighlighted = highlight?.path === entry.path
            return (
              <div
                key={entry.path}
                ref={(el) => {
                  if (el) rowRefs.current.set(entry.path, el)
                  else rowRefs.current.delete(entry.path)
                }}
              >
                <Row
                  role="option"
                  ariaSelected={isHighlighted}
                  disabled={disabled}
                  icon={
                    entry.kind === "dir" ? (
                      <Folder className="size-4 text-muted-foreground" />
                    ) : (
                      <FileText className="size-4 text-muted-foreground" />
                    )
                  }
                  label={entry.name}
                  title={entry.path}
                  active={isHighlighted}
                  onClick={() => highlightRow({ path: entry.path, kind: entry.kind })}
                  onDoubleClick={() => activate({ path: entry.path, kind: entry.kind })}
                  trailing={
                    entry.is_git_repo ? (
                      <span className="flex items-center gap-1 text-xs text-muted-foreground">
                        <GitBranch className="size-3" />
                        repo
                      </span>
                    ) : undefined
                  }
                />
              </div>
            )
          })}
        </div>
      </div>
      <div className="flex shrink-0 flex-col-reverse gap-2 pt-1 md:flex-row md:items-center">
        <span
          className="min-w-0 truncate font-mono text-xs text-muted-foreground md:mr-auto"
          title={footerPath}
        >
          {footerPath}
        </span>
        {footerStart}
        <Button className="min-w-24" disabled={busy || (!highlight && !shown)} onClick={confirm}>
          {busy && <Loader2 className="size-4 animate-spin" />}
          {confirmLabel}
        </Button>
      </div>
    </div>
  )
})
