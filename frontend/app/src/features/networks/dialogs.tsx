import { useRef, useState } from "react"
import { FileUp, Link as LinkIcon, Loader2 } from "lucide-react"
import { toast } from "sonner"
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

  const submitFile = () => {
    const file = fileRef.current?.files?.[0]
    if (file) start({ file })
  }

  const submitUrl = () => {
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
          <TabsContent value="file" className="mt-4 flex flex-col gap-3">
            <Label htmlFor="nc-file">NetCDF file (.nc)</Label>
            <Input id="nc-file" type="file" accept=".nc" ref={fileRef} />
            <DialogFooter>
              <Button onClick={submitFile} disabled={busy}>
                {busy && <Loader2 className="size-4 animate-spin" />}
                Upload
              </Button>
            </DialogFooter>
          </TabsContent>
          <TabsContent value="url" className="mt-4 flex flex-col gap-3">
            <Label htmlFor="nc-url">URL to .nc file</Label>
            <Input
              id="nc-url"
              type="url"
              placeholder="https://example.org/network.nc"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
            <DialogFooter>
              <Button onClick={submitUrl} disabled={busy}>
                {busy && <Loader2 className="size-4 animate-spin" />}
                Import
              </Button>
            </DialogFooter>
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
        <div className="grid gap-1.5">
          <Label htmlFor="net-name">Name</Label>
          <Input id="net-name" value={name} onChange={(e) => setName(e.target.value)} placeholder={network.filename} />
        </div>
        <DialogFooter>
          <Button
            onClick={() =>
              update.mutate(
                { id: network.id, name: name || null },
                {
                  onSuccess: () => {
                    toast.success("Renamed")
                    onOpenChange(false)
                  },
                },
              )
            }
            disabled={update.isPending}
          >
            {update.isPending && <Loader2 className="size-4 animate-spin" />}
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
