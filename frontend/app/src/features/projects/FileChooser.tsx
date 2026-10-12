/** JupyterLab-style filesystem browser to pick a directory (project) or network files to register. Local mode only. */
import { memo, useEffect, useRef, useState, type ReactNode } from "react"
import { FileText, Folder, GitBranch, Loader2, Square, SquareCheck } from "lucide-react"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { ErrorState, Row } from "@/components/list-rows"
import { useBrowseDirectory } from "@/lib/api/queries"
import { useFileChooserStore } from "@/stores/file-chooser"
import { PathBar } from "./PathBar"

export type ChooserPick = { path: string; kind: "dir" | "file" }

/** How long a run of typed characters counts as one jump-to-name query. */
const TYPEAHEAD_MS = 700

type ChooserBase = {
  /** Label of the confirm button, e.g. "Open", "Use this folder". */
  confirmLabel: string
  /** Set while the caller's mutation runs, disables confirm and shows a spinner. */
  busy?: boolean
  /** Rendered before the confirm button, e.g. a dialog's Cancel action. */
  footerStart?: ReactNode
}

/**
 * "dir": only folders are a pick, network file rows greyed, and confirming with
 * nothing highlighted picks the open folder. "file": only network files are a
 * pick, folders stay navigable but never a pick. "any": a folder or a network
 * file, and confirming with nothing highlighted picks the open folder.
 * "files": any number of network files, ticked one by one and kept across
 * folders, handed over together on confirm in the order they were ticked.
 */
export type FileChooserProps =
  | (ChooserBase & { select: "dir" | "file" | "any"; onConfirm: (pick: ChooserPick) => void })
  | (ChooserBase & { select: "files"; onConfirm: (picks: ChooserPick[]) => void })

// Memoized so typing in a host dialog's other inputs does not re-render every
// directory row (holds only for callers passing a stable onConfirm).
export const FileChooser = memo(function FileChooser(props: FileChooserProps) {
  const { select, confirmLabel, busy, footerStart } = props
  const many = select === "files"
  const [cwd, setCwd] = useState<string | undefined>(() => useFileChooserStore.getState().lastDir)
  const { data, isFetching, error, refetch } = useBrowseDirectory(cwd)

  // Kept separate from `data` so a failed navigation can show the old listing
  // underneath its error instead of blanking out.
  const [shown, setShown] = useState<typeof data>(undefined)
  useEffect(() => {
    if (!data) return
    setShown(data)
    useFileChooserStore.getState().setLastDir(data.path)
  }, [data])

  const [highlight, setHighlight] = useState<ChooserPick | null>(null)
  useEffect(() => setHighlight(null), [cwd])

  // The ticked files of "files" mode, in tick order. Deliberately not reset on
  // navigation: a set spread over several folders is ticked folder by folder.
  const [chosen, setChosen] = useState<Set<string>>(() => new Set())
  const toggleChosen = (path: string) =>
    setChosen((prev) => {
      const next = new Set(prev)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })

  const typeahead = useRef("")
  const typeaheadTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const rowRefs = useRef(new Map<string, HTMLElement>())
  const listRef = useRef<HTMLDivElement>(null)

  const entries = shown?.entries ?? []
  // Folders are always navigable, so they are never greyed; files only count outside dir mode.
  const selectable = (kind: "dir" | "file") => kind === "dir" || select !== "dir"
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

  // A file's activation (double click, Enter) is the pick in single mode and a
  // tick in "files" mode, where confirm alone hands the set over.
  const activate = (pick: ChooserPick) => {
    if (pick.kind === "dir") navigate(pick.path)
    else if (props.select === "files") toggleChosen(pick.path)
    else props.onConfirm(pick)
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
    } else if (e.key === " " && many) {
      // Space ticks in "files" mode; elsewhere it stays a typeahead character.
      e.preventDefault()
      if (highlight?.kind === "file") toggleChosen(highlight.path)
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

  // A folder is a pick in dir and any mode, where no highlight means the open folder itself.
  const dirIsAPick = select === "dir" || select === "any"
  const canConfirm = many
    ? chosen.size > 0
    : highlight
      ? highlight.kind === "file" || dirIsAPick
      : dirIsAPick && !!shown
  const confirm = () => {
    if (!canConfirm) return
    if (props.select === "files") props.onConfirm([...chosen].map((path) => ({ path, kind: "file" as const })))
    else if (highlight) props.onConfirm(highlight)
    else if (shown) props.onConfirm({ path: shown.path, kind: "dir" })
  }

  const footerPath = highlight?.path ?? shown?.path ?? ""
  // The chosen count is prose, not a path, so it leaves the mono styling behind.
  const showCount = many && chosen.size > 0
  const footerText = showCount ? `${chosen.size} ${chosen.size === 1 ? "file" : "files"} chosen` : footerPath

  const fileIcon = (path: string) => {
    if (!many) return <FileText className="size-4 text-muted-foreground" />
    return chosen.has(path) ? (
      <SquareCheck className="size-4 text-primary" />
    ) : (
      <Square className="size-4 text-muted-foreground" />
    )
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-5">
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border">
        <PathBar path={shown?.path ?? cwd ?? ""} onNavigate={navigate} />
        <div className="h-px shrink-0 overflow-hidden bg-border">
          {isFetching && <div className="h-full w-full animate-pulse bg-primary" />}
        </div>
        {error && <ErrorState error={error} onRetry={() => void refetch()} className="shrink-0" />}
        <div
          ref={listRef}
          role="listbox"
          aria-label="Files"
          aria-multiselectable={many || undefined}
          tabIndex={0}
          onKeyDown={onListKeyDown}
          className="min-h-0 flex-1 overflow-y-auto outline-none"
        >
          {shown && entries.length === 0 && !error && (
            <p className="px-3 py-8 text-center text-xs text-muted-foreground">Nothing to show here.</p>
          )}
          {entries.map((entry) => {
            const disabled = !selectable(entry.kind)
            const isHighlighted = highlight?.path === entry.path
            const pick: ChooserPick = { path: entry.path, kind: entry.kind }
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
                  // In a multiselectable listbox "selected" means ticked; the
                  // highlight is then only the keyboard cursor.
                  ariaSelected={many ? chosen.has(entry.path) : isHighlighted}
                  disabled={disabled}
                  icon={
                    entry.kind === "dir" ? <Folder className="size-4 text-muted-foreground" /> : fileIcon(entry.path)
                  }
                  label={entry.name}
                  title={entry.path}
                  active={isHighlighted}
                  onClick={() => {
                    highlightRow(pick)
                    if (many && entry.kind === "file") toggleChosen(entry.path)
                  }}
                  onDoubleClick={() => activate(pick)}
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
          className={cn("min-w-0 truncate text-xs text-muted-foreground md:mr-auto", !showCount && "font-mono")}
          title={footerText}
        >
          {footerText}
        </span>
        {footerStart}
        <Button className="min-w-24" disabled={busy || !canConfirm} onClick={confirm}>
          {busy && <Loader2 className="size-4 animate-spin" />}
          {confirmLabel}
        </Button>
      </div>
    </div>
  )
})
