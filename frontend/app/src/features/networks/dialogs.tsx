import { useRef, useState, type FormEvent } from "react"
import { FileUp, Link as LinkIcon, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { type NetworkResponse } from "@/lib/api/client"
import { useImportNetwork, useUpdateNetwork } from "@/lib/api/queries"
import { revealTool } from "@/stores/docks"

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function UploadNetworkDialog({ open, onOpenChange }: DialogProps) {
  const fileRef = useRef<HTMLInputElement>(null)
  const [url, setUrl] = useState("")
  const [hasFile, setHasFile] = useState(false)
  const importNetwork = useImportNetwork()
  const busy = importNetwork.isPending

  /** Progress shows up in the tasks tool, so put it in front of the user first. */
  const start = (source: { file: File } | { url: string }, done?: () => void) => {
    revealTool("tasks")
    importNetwork.mutate(source, {
      onSuccess: () => {
        done?.()
        onOpenChange(false)
      },
    })
  }

  const submitFile = (e: FormEvent) => {
    e.preventDefault()
    const file = fileRef.current?.files?.[0]
    if (file) start({ file })
  }

  const submitUrl = (e: FormEvent) => {
    e.preventDefault()
    if (url.trim()) start({ url: url.trim() }, () => setUrl(""))
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add network</DialogTitle>
          <DialogDescription>Import a PyPSA network from a NetCDF file or a URL.</DialogDescription>
        </DialogHeader>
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
              <Label htmlFor="nc-file">NetCDF file (.nc)</Label>
              <Input
                id="nc-file"
                type="file"
                accept=".nc"
                ref={fileRef}
                onChange={(e) => setHasFile(!!e.target.files?.length)}
              />
              <p className="text-xs text-muted-foreground">
                Uploads are private until you share them.
              </p>
              <DialogFooter>
                {/* Enabled with nothing chosen, the click used to be a silent
                    no-op, which reads as a broken button. */}
                <Button type="submit" disabled={busy || !hasFile}>
                  {busy && <Loader2 className="size-4 animate-spin" />}
                  Import
                </Button>
              </DialogFooter>
            </form>
          </TabsContent>
          <TabsContent value="url" className="mt-4">
            <form onSubmit={submitUrl} className="flex flex-col gap-3">
              <Label htmlFor="nc-url">URL to .nc file</Label>
              <Input
                id="nc-url"
                type="url"
                placeholder="https://example.org/network.nc"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
              />
              <p className="text-xs text-muted-foreground">
                Uploads are private until you share them.
              </p>
              <DialogFooter>
                <Button type="submit" disabled={busy || !url.trim()}>
                  {busy && <Loader2 className="size-4 animate-spin" />}
                  Import
                </Button>
              </DialogFooter>
            </form>
          </TabsContent>
        </Tabs>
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
          <div className="grid gap-1.5">
            <Label htmlFor="net-name">Name</Label>
            <Input
              id="net-name"
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={network.filename}
            />
            <p className="text-xs text-muted-foreground">
              Leave blank to show the filename, {network.filename}.
            </p>
          </div>
          <DialogFooter>
            <Button type="submit" disabled={update.isPending}>
              {update.isPending && <Loader2 className="size-4 animate-spin" />}
              Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
