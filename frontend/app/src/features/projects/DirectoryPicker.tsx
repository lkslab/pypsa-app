/**
 * A browser for the filesystem the app runs on, used to pick a directory to
 * register as a project or a `.nc` file to adopt as a network. Local mode only:
 * in server mode these paths belong to a container nobody is sitting in front of.
 *
 * In "dir" mode the directory on screen *is* the selection, so stepping into one
 * picks it — that is what makes a single control both the browser and the chooser,
 * and it is why the home directory the first listing lands on is reported too.
 * In "nc" mode directories are only the way to the files, and a file is picked by
 * clicking it.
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
  /** The picked path, for the highlight. The picker does not need it to work. */
  value?: string
  onChange: (path: string) => void
}) {
  // Left undefined until the first listing answers: the home directory is the
  // backend's default and the frontend has no way to name it.
  const [cwd, setCwd] = useState<string | undefined>(undefined)
  const { data, isLoading, error, refetch } = useBrowseDirectory(
    cwd,
    mode === "nc" ? "nc" : undefined,
  )
  const shown = data?.path
  const parent = data?.parent

  /**
   * The contract is one report per directory shown, so it is guarded by the last
   * path reported rather than by the effect's deps. An unstable `onChange` — an
   * inline arrow, which is the normal way to pass one — would otherwise re-fire
   * this on every render and overwrite whatever the caller did with the value.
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
                {mode === "nc" ? "No folders or .nc files here." : "No folders here."}
              </p>
            )}
          </>
        )}
      </div>
    </div>
  )
}
