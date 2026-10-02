/**
 * The import dialog's disk tab in local mode: tick any number of network files
 * in the filesystem picker, name each one, and register them in place, one
 * request after another so each lands in the sidebar as it converts. A file
 * that fails stays listed with its reason and can be retried on its own.
 * Without a `projectId`, the first submit creates a project named after the
 * first file and navigates to it, and a retry reuses that project.
 */
import { useEffect, useState, type ReactNode } from "react"
import { Check, Circle, Loader2, X } from "lucide-react"
import { useNavigate } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Progress, ProgressLabel, ProgressValue } from "@/components/ui/progress"
import { FileChooser } from "@/features/projects"
import { useCreateProject, useRegisterNetworks, type RegisterOutcome } from "@/lib/api/queries"
import { basename, fileStem } from "./file-stem"

type Staged = { path: string; name: string }

export function RegisterFromDisk({
  projectId,
  onClose,
  onPicking,
  cancel,
}: {
  projectId?: string
  /** Every file landed: the dialog can go. */
  onClose: () => void
  /** Fires on step change: the host sizes the dialog for the picker only. */
  onPicking?: (picking: boolean) => void
  /** The dialog's Cancel action, rendered in both steps' footers. */
  cancel: ReactNode
}) {
  // null is the picker step; a list is the naming step.
  const [staged, setStaged] = useState<Staged[] | null>(null)
  const picking = staged === null
  useEffect(() => onPicking?.(picking), [picking, onPicking])
  const [outcomes, setOutcomes] = useState<Map<string, RegisterOutcome>>(() => new Map())
  const register = useRegisterNetworks()
  const createProject = useCreateProject()
  const navigate = useNavigate()
  const [createdProjectId, setCreatedProjectId] = useState<string>()

  if (staged === null) {
    return (
      <FileChooser
        select="files"
        confirmLabel="Continue"
        onConfirm={(picks) => setStaged(picks.map((p) => ({ path: p.path, name: fileStem(p.path) })))}
        footerStart={cancel}
      />
    )
  }

  const pending = staged.filter((s) => !outcomes.get(s.path)?.ok)
  const failed = staged.filter((s) => outcomes.get(s.path)?.ok === false).length
  const settled = staged.filter((s) => outcomes.has(s.path)).length
  // The batch runs in list order, so the first pending file without an answer is the one converting.
  const running = register.isPending ? pending.find((s) => !outcomes.has(s.path))?.path : undefined
  const blank = pending.some((s) => !s.name.trim())

  const rename = (path: string, name: string) =>
    setStaged((prev) => prev && prev.map((s) => (s.path === path ? { ...s, name } : s)))
  const remove = (path: string) =>
    setStaged((prev) => {
      const next = (prev ?? []).filter((s) => s.path !== path)
      return next.length > 0 ? next : null
    })
  const back = () => {
    setStaged(null)
    setOutcomes(new Map())
  }

  const submit = () => {
    const files = pending.map((s) => ({ path: s.path, name: s.name.trim() }))
    // A retry sends the failed files again, so their old answers go first.
    setOutcomes((prev) => {
      const next = new Map(prev)
      for (const f of files) next.delete(f.path)
      return next
    })
    void (async () => {
      let target = projectId ?? createdProjectId
      if (!target) {
        try {
          const project = await createProject.mutateAsync({ name: files[0]?.name })
          target = project.id
          setCreatedProjectId(project.id)
          navigate(`/projects/${project.id}`)
        } catch {
          // The mutation's own onError already reported this. Nothing to register into.
          return
        }
      }
      register.mutate(
        {
          files,
          projectId: target,
          onProgress: (outcome) => setOutcomes((prev) => new Map(prev).set(outcome.path, outcome)),
        },
        // Everything not in this batch already landed, so this batch decides.
        { onSuccess: (all) => all.every((o) => o.ok) && onClose() },
      )
    })()
  }

  const label = failed > 0 && !register.isPending ? `Retry ${failed} failed` : importLabel(pending.length)

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-5">
      <div className="flex min-h-0 max-h-viewport-60 flex-col overflow-hidden rounded-lg border">
        <div className="min-h-0 overflow-y-auto">
          {staged.map((s) => {
            const outcome = outcomes.get(s.path)
            return (
              <div key={s.path} className="flex items-center gap-2 border-b px-3 py-2 last:border-b-0">
                <StatusGlyph outcome={outcome} running={running === s.path} />
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <Input
                    aria-label={`Name for ${basename(s.path)}`}
                    aria-invalid={!s.name.trim() || undefined}
                    value={s.name}
                    onChange={(e) => rename(s.path, e.target.value)}
                    disabled={register.isPending || outcome?.ok === true}
                  />
                  <span className="truncate font-mono text-2xs text-muted-foreground" title={s.path}>
                    {s.path}
                  </span>
                  {outcome && !outcome.ok && <span className="text-xs text-destructive">{outcome.error}</span>}
                </div>
                <IconButton
                  label={`Remove ${basename(s.path)}`}
                  size="icon-xs"
                  disabled={register.isPending}
                  onClick={() => remove(s.path)}
                >
                  <X className="size-3.5" />
                </IconButton>
              </div>
            )
          })}
        </div>
        {register.isPending && (
          <Progress value={(settled / staged.length) * 100} className="shrink-0 border-t px-3 py-2">
            <ProgressLabel className="text-xs">
              Importing {Math.min(settled + 1, staged.length)} of {staged.length}…
            </ProgressLabel>
            <ProgressValue className="text-xs" />
          </Progress>
        )}
      </div>
      <div className="flex shrink-0 flex-col-reverse gap-2 pt-1 md:flex-row md:items-center">
        <Button variant="outline" className="md:mr-auto" disabled={register.isPending} onClick={back}>
          Back
        </Button>
        {cancel}
        <Button
          className="min-w-24"
          disabled={register.isPending || pending.length === 0 || blank}
          onClick={submit}
        >
          {register.isPending && <Loader2 className="size-4 animate-spin" />}
          {label}
        </Button>
      </div>
    </div>
  )
}

const importLabel = (count: number) => `Import ${count} ${count === 1 ? "network" : "networks"}`

function StatusGlyph({ outcome, running }: { outcome: RegisterOutcome | undefined; running: boolean }) {
  if (outcome?.ok) return <Check aria-label="Imported" className="size-4 shrink-0 text-primary" />
  if (outcome) return <X aria-label="Failed" className="size-4 shrink-0 text-destructive" />
  if (running) return <Loader2 aria-label="Importing" className="size-4 shrink-0 animate-spin text-muted-foreground" />
  return <Circle aria-label="Waiting" className="size-4 shrink-0 text-muted-foreground" />
}
