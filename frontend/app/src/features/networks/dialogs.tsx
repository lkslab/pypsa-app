import { useState, type FormEvent } from "react"
import { FileUp, Link as LinkIcon, Loader2 } from "lucide-react"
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import type { NetworkResponse } from "@/lib/api/client"
import { useImportNetwork, useUpdateNetwork } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { revealTasks } from "@/stores/shell"

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

/**
 * `initialFile` preloads the file tab, which is what a drop onto the list
 * starts. `projectId` files the new network under that project; omitted (the
 * global Networks list), the server defaults to the caller's personal project.
 */
export function UploadNetworkDialog({
  open,
  onOpenChange,
  initialFile,
  projectId,
}: DialogProps & { initialFile?: File; projectId?: string }) {
  const { deploymentMode } = useAuth()
  const isLocal = deploymentMode === "local"
  const [url, setUrl] = useState("")
  const [file, setFile] = useState<File | null>(initialFile ?? null)
  const importNetwork = useImportNetwork()

  /**
   * An import runs for minutes, so the dialog gets out of the way at once and
   * the tasks tool carries the progress. The mutation's own callbacks report the
   * outcome, so nothing is lost by unmounting here.
   */
  const start = (source: { file: File } | { url: string }) => {
    revealTasks()
    importNetwork.mutate({ ...source, projectId })
    onOpenChange(false)
  }

  const submitFile = (e: FormEvent) => {
    e.preventDefault()
    if (file) start({ file })
  }

  const submitUrl = (e: FormEvent) => {
    e.preventDefault()
    if (url.trim()) start({ url: url.trim() })
  }

  const urlForm = (
    <form onSubmit={submitUrl} className="flex flex-col gap-3">
      <Field>
        <FieldLabel htmlFor="nc-url">URL to network file</FieldLabel>
        <Input
          id="nc-url"
          type="url"
          autoFocus
          placeholder="https://example.org/network.nc"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
        />
        {/* Local mode has no sharing to speak of. */}
        {!isLocal && <FieldDescription>Uploads are private until you share them.</FieldDescription>}
      </Field>
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>
          Cancel
        </DialogClose>
        <Button type="submit" className="min-w-24" disabled={!url.trim()}>
          Import
        </Button>
      </DialogFooter>
    </form>
  )

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Import network</DialogTitle>
          <DialogDescription>
            {isLocal
              ? "Import a network from a URL. For a file on this machine use Open from disk."
              : "Import a PyPSA network from a .nc, .h5 or .xlsx file, or a URL."}
          </DialogDescription>
        </DialogHeader>
        {isLocal ? (
          urlForm
        ) : (
          <Tabs defaultValue="file">
            <TabsList className="grid w-full grid-cols-2">
              <TabsTrigger value="file">
                <FileUp className="size-4" />
                Upload file
              </TabsTrigger>
              <TabsTrigger value="url">
                <LinkIcon className="size-4" />
                From URL
              </TabsTrigger>
            </TabsList>
            <TabsContent value="file" className="mt-4">
              <form onSubmit={submitFile} className="flex flex-col gap-3">
                <Field>
                  <FieldLabel>Network file (.nc, .h5, .xlsx)</FieldLabel>
                  <Dropzone accept=".nc,.h5,.xlsx" onFiles={(files) => setFile(files[0] ?? null)} />
                  {file && <FieldDescription>Selected {file.name}.</FieldDescription>}
                  <FieldDescription>Uploads are private until you share them.</FieldDescription>
                </Field>
                <DialogFooter>
                  <DialogClose render={<Button variant="outline" className="min-w-24" />}>
                    Cancel
                  </DialogClose>
                  {/* Enabled with nothing chosen, the click used to be a silent
                      no-op, which reads as a broken button. */}
                  <Button type="submit" className="min-w-24" disabled={!file}>
                    Import
                  </Button>
                </DialogFooter>
              </form>
            </TabsContent>
            <TabsContent value="url" className="mt-4">
              {urlForm}
            </TabsContent>
          </Tabs>
        )}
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
