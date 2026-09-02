/**
 * Filesystem browser to pick a directory (project) or network file (`.nc`,
 * `.h5`, `.xlsx`) to register. Local mode only. In "dir" mode, entering a
 * directory selects it. In "nc" mode, only clicking a file selects it.
 */
import { useEffect, useRef, useState } from "react"
import { ChevronUp, FileText, Folder, GitBranch, Loader2 } from "lucide-react"
import { ErrorState, Row } from "@/components/list-rows"
import { useBrowseDirectory } from "@/lib/api/queries"

export function DirectoryPicker({
  mode,
  value,
  onChange,
}: {
  mode: "dir" | "nc"
  /** The picked path, only for highlighting the active row. */
  value?: string
  onChange: (path: string) => void
}) {
  // Starts undefined, the backend picks the home directory as the default on first listing.
  const [cwd, setCwd] = useState<string | undefined>(undefined)
  const { data, isLoading, error, refetch } = useBrowseDirectory(
    cwd,
    mode === "nc" ? "nc" : undefined,
  )
  const shown = data?.path
  const parent = data?.parent

  /**
   * Guarded by the last path reported, not the effect's deps, since callers
   * typically pass an inline (unstable) onChange that would otherwise refire every render.
   */
  const reported = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (mode !== "dir" || !shown || reported.current === shown) return
    reported.current = shown
    onChange(shown)
  }, [mode, shown, onChange])

  const openDir = (path: string) => setCwd(path)

  return (
    <div className="flex flex-col gap-1">
      <div className="truncate px-1 font-mono text-xs text-muted-foreground" title={shown}>
        {shown ?? "…"}
      </div>
      <div className="h-56 overflow-y-auto rounded-md border">
        {error ? (
          <ErrorState error={error} onRetry={() => void refetch()} />
        ) : isLoading ? (
          <div className="flex justify-center py-8">
            <Loader2 className="size-4 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <>
            {parent && (
              <Row
                icon={<ChevronUp className="size-4 text-muted-foreground" />}
                label="Up one level"
                title={parent}
                onClick={() => openDir(parent)}
              />
            )}
            {data?.entries.map((entry) =>
              entry.kind === "dir" ? (
                <Row
                  key={entry.path}
                  icon={<Folder className="size-4 text-muted-foreground" />}
                  label={entry.name}
                  title={entry.path}
                  active={value === entry.path}
                  // A checkout is the thing worth registering, so it is called out.
                  trailing={
                    entry.is_git_repo ? (
                      <span className="flex items-center gap-1 text-xs text-muted-foreground">
                        <GitBranch className="size-3" />
                        repo
                      </span>
                    ) : undefined
                  }
                  onClick={() => openDir(entry.path)}
                />
              ) : (
                <Row
                  key={entry.path}
                  icon={<FileText className="size-4 text-muted-foreground" />}
                  label={entry.name}
                  title={entry.path}
                  active={value === entry.path}
                  onClick={() => onChange(entry.path)}
                />
              ),
            )}
            {data?.entries.length === 0 && (
              <p className="px-3 py-8 text-center text-xs text-muted-foreground">
                {mode === "nc" ? "No folders or network files here." : "No folders here."}
              </p>
            )}
          </>
        )}
      </div>
    </div>
  )
}
