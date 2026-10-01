import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { useNavigate } from "react-router"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Dropzone } from "@/components/ui/dropzone"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import type { NetworkResponse } from "@/lib/api/client"
import { useCreateProject, useImportNetwork, useUpdateNetwork } from "@/lib/api/queries"
import { stemOf } from "@/lib/stem"
import { useAuth } from "@/stores/auth"

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

/** A file or URL's stem, the last path segment stemmed the same way the
 *  backend names a single-file registration's project. `undefined` when
 *  nothing survives (e.g. a URL reduced to nothing but slashes, or one with
 *  an empty path). Parsed with `URL` rather than a hand-rolled split, so a
 *  query string, fragment, or a bare host never falls back into naming the
 *  project. */
function pickedStem(source: { file: File } | { url: string }): string | undefined {
  const raw =
    "file" in source
      ? source.file.name
      : (() => {
          try {
            const segment = new URL(source.url).pathname.replace(/\/+$/, "").split("/").pop()
            return segment ? decodeURIComponent(segment) : undefined
          } catch {
            // Not a parseable absolute URL (e.g. reduced to nothing but
            // slashes). No stem to name the project after.
            return undefined
          }
        })()
  return raw ? stemOf(raw) : undefined
}

/**
 * `initialFile` preloads the dropzone's pick, which is what a drop onto the list starts.
 * `projectId` files the new network under that project when opened inside a
 * workspace. Without one, the dialog creates a project of its own, named
 * after the picked file or URL's stem, and imports into that instead.
 */
export function UploadNetworkDialog({
  open,
  onOpenChange,
  initialFile,
  projectId,
}: DialogProps & { initialFile?: File; projectId?: string }) {
  const { deploymentMode } = useAuth()
  const isLocal = deploymentMode === "local"
  const navigate = useNavigate()
  const [url, setUrl] = useState("")
  const [file, setFile] = useState<File | null>(initialFile ?? null)
  const importNetwork = useImportNetwork()
  const createProject = useCreateProject()

  /**
   * An import runs for minutes, so the dialog gets out of the way at once. The
   * mutation's own callbacks report the outcome, so nothing is lost by
   * unmounting here. Without a `projectId`, a project is created first (the
   * one await in an otherwise fire-and-forget flow) and navigated to, since
   * otherwise the reader would have no way back to what they just imported into.
   */
  const start = (source: { file: File } | { url: string }) => {
    void (async () => {
      let targetProjectId = projectId
      if (!targetProjectId) {
        try {
          const project = await createProject.mutateAsync({ name: pickedStem(source) })
          targetProjectId = project.id
          navigate(`/projects/${project.id}`)
        } catch {
          // The mutation's own onError already reported this. Nothing to import into.
          return
        }
      }
      importNetwork.mutate({ ...source, projectId: targetProjectId })
      onOpenChange(false)
    })()
  }

  // One form, two sources: picking a file clears the URL and typing a URL drops the file.
  const source = file ? { file } : url.trim() ? { url: url.trim() } : null
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (source) start(source)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Import network</DialogTitle>
          {isLocal && (
            <DialogDescription>
              Import a network from a URL. For a file on this machine use Open from disk.
            </DialogDescription>
          )}
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          {!isLocal && (
            <>
              <Field>
                <Dropzone
                  accept=".nc,.h5,.xlsx"
                  onFiles={(files) => {
                    setFile(files[0] ?? null)
                    setUrl("")
                  }}
                />
                {file && <FieldDescription>Selected {file.name}.</FieldDescription>}
              </Field>
              <div className="flex items-center gap-3 text-xs text-muted-foreground">
                <Separator className="flex-1" />
                or
                <Separator className="flex-1" />
              </div>
            </>
          )}
          <Field>
            <FieldLabel htmlFor="nc-url">URL to network file</FieldLabel>
            <Input
              id="nc-url"
              type="url"
              autoFocus={isLocal}
              placeholder="https://example.org/network.nc"
              value={url}
              onChange={(e) => {
                setUrl(e.target.value)
                if (e.target.value) setFile(null)
              }}
            />
          </Field>
          {/* Local mode has no sharing to speak of. */}
          {!isLocal && (
            <p className="text-xs text-muted-foreground">Imported networks are private until you share them.</p>
          )}
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
            {/* Enabled with nothing chosen, the click used to be a silent
                no-op, which reads as a broken button. */}
            <Button type="submit" className="min-w-24" disabled={!source || createProject.isPending}>
              {createProject.isPending && <Loader2 className="size-4 animate-spin" />}
              Import network
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function RenameNetworkDialog({
  network,
  open,
  onOpenChange,
}: DialogProps & { network: NetworkResponse }) {
  const [name, setName] = useState(network.name ?? "")
  const update = useUpdateNetwork()

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Rename network</DialogTitle>
        </DialogHeader>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            // The mutation owns the toast, so renaming from anywhere says the same thing.
            update.mutate(
              { id: network.id, name: name || null },
              { onSuccess: () => onOpenChange(false) },
            )
          }}
          className="flex flex-col gap-4"
        >
          <Field>
            <FieldLabel htmlFor="net-name">Name</FieldLabel>
            <Input
              id="net-name"
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={network.filename}
            />
            <FieldDescription>Leave blank to show the filename, {network.filename}.</FieldDescription>
          </Field>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={update.isPending}>
              {update.isPending && <Loader2 className="size-4 animate-spin" />}
              Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
