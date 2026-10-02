import { useState, type FormEvent } from "react";
import { FolderOpen, Link as LinkIcon, Loader2 } from "lucide-react";
import { useNavigate } from "react-router";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Dropzone } from "@/components/ui/dropzone";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  useCreateProject,
  useImportNetwork,
  useNetwork,
  useUpdateNetwork,
} from "@/lib/api/queries";
import { stemOf } from "@/lib/stem";
import { useAuth } from "@/stores/auth";
import { RegisterFromDisk } from "./RegisterFromDisk";

interface DialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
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
 *
 * Local mode has no upload: the machine's own files are read in place through
 * the register endpoint, so its first tab is a filesystem picker (any number of
 * files, named before they go), the URL form second. A dropped `File` carries
 * no path, so `initialFile` is ignored there.
 */
export function UploadNetworkDialog({
  open,
  onOpenChange,
  initialFile,
  projectId,
}: DialogProps & { initialFile?: File; projectId?: string }) {
  const { deploymentMode } = useAuth();
  const isLocal = deploymentMode === "local";
  const navigate = useNavigate();
  const [url, setUrl] = useState("");
  const [file, setFile] = useState<File | null>(initialFile ?? null);
  // Only the disk tab's picker step needs a tall dialog to browse in; the URL
  // form and the naming step size to their content.
  const [localTab, setLocalTab] = useState("disk");
  const [picking, setPicking] = useState(true);
  const importNetwork = useImportNetwork();
  const createProject = useCreateProject();

  /**
   * An import runs for minutes, so the dialog gets out of the way at once. The
   * mutation's own callbacks report the outcome, so nothing is lost by
   * unmounting here. Without a `projectId`, a project is created first (the
   * one await in an otherwise fire-and-forget flow) and navigated to, since
   * otherwise the reader would have no way back to what they just imported into.
   */
  const start = (source: { file: File } | { url: string }) => {
    void (async () => {
      let targetProjectId = projectId;
      if (!targetProjectId) {
        try {
          const project = await createProject.mutateAsync({
            name: pickedStem(source),
          });
          targetProjectId = project.id;
          navigate(`/projects/${project.id}`);
        } catch {
          // The mutation's own onError already reported this. Nothing to import into.
          return;
        }
      }
      importNetwork.mutate({ ...source, projectId: targetProjectId });
      onOpenChange(false);
    })();
  };

  // One form, two sources, and picking either clears the other. Local mode's
  // URL tab is its own form instead.
  const source = file ? { file } : url.trim() ? { url: url.trim() } : null;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (source) start(source);
  };

  const submitUrl = (e: FormEvent) => {
    e.preventDefault();
    if (url.trim()) start({ url: url.trim() });
  };

  const urlForm = (
    <form onSubmit={submitUrl} className="flex flex-col gap-4">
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
      </Field>
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
        <Button type="submit" className="min-w-24" disabled={!url.trim() || createProject.isPending}>
          {createProject.isPending && <Loader2 className="size-4 animate-spin" />}
          Import network
        </Button>
      </DialogFooter>
    </form>
  );

  const localTabs = (
    <Tabs value={localTab} onValueChange={setLocalTab} className="flex min-h-0 flex-1 flex-col">
      <TabsList className="grid w-full shrink-0 grid-cols-2">
        <TabsTrigger value="disk">
          <FolderOpen className="size-4" />
          From disk
        </TabsTrigger>
        <TabsTrigger value="url">
          <LinkIcon className="size-4" />
          From URL
        </TabsTrigger>
      </TabsList>
      <TabsContent
        value="disk"
        className="mt-4 flex min-h-0 flex-1 flex-col overflow-hidden"
      >
        {/* Registration is synchronous and offline, so unlike an import the
            tab waits for every file's answer before the dialog closes. */}
        <RegisterFromDisk
          projectId={projectId}
          onClose={() => onOpenChange(false)}
          onPicking={setPicking}
          cancel={
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
          }
        />
      </TabsContent>
      <TabsContent value="url" className="mt-4">
        {urlForm}
      </TabsContent>
    </Tabs>
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* The picker needs height to browse in; the other steps do not. */}
      <DialogContent
        size={isLocal ? "lg" : "md"}
        className={isLocal && localTab === "disk" && picking ? "flex h-viewport-80 flex-col" : undefined}
      >
        <DialogHeader>
          <DialogTitle>Import network</DialogTitle>
          {isLocal && (
            <DialogDescription>
              Import one or more .nc, .h5 or .xlsx files on this machine, read in place, or a
              network from a URL.
            </DialogDescription>
          )}
        </DialogHeader>
        {isLocal ? (
          localTabs
        ) : (
          <form onSubmit={submit} className="flex flex-col gap-4">
            <Field>
              <Dropzone
                accept=".nc, .h5, .xlsx"
                onFiles={(files) => {
                  setFile(files[0] ?? null);
                  setUrl("");
                }}
              />
              {file && <FieldDescription>Selected {file.name}.</FieldDescription>}
            </Field>
            <div className="flex items-center gap-3 text-xs text-muted-foreground">
              <Separator className="flex-1" />
              or
              <Separator className="flex-1" />
            </div>
            <Field>
              <FieldLabel htmlFor="nc-url">URL to network file</FieldLabel>
              <Input
                id="nc-url"
                type="url"
                placeholder="https://example.org/network.nc"
                value={url}
                onChange={(e) => {
                  setUrl(e.target.value);
                  if (e.target.value) setFile(null);
                }}
              />
            </Field>
            {/* Local mode has no sharing to speak of. */}
            <p className="text-xs text-muted-foreground">
              Imported networks are private until you share them.
            </p>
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
        )}
      </DialogContent>
    </Dialog>
  );
}

/**
 * Takes the id and current name rather than a whole network: the sidebar's
 * rows hold no more than that. The filename in the hint is read by id, so it
 * shows once the network is in the cache (at once for an open one).
 */
export function RenameNetworkDialog({
  id,
  name: initial,
  open,
  onOpenChange,
}: DialogProps & { id: string; name: string | null }) {
  const [name, setName] = useState(initial ?? "");
  const { data: network } = useNetwork(id);
  const update = useUpdateNetwork();

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Rename network</DialogTitle>
        </DialogHeader>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            // The mutation owns the toast, so renaming from anywhere says the same thing.
            update.mutate(
              { id, name: name || null },
              { onSuccess: () => onOpenChange(false) },
            );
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
              placeholder={network?.filename}
            />
            {network && (
              <FieldDescription>
                Leave blank to show the filename, {network.filename}.
              </FieldDescription>
            )}
          </Field>
          <DialogFooter>
            <DialogClose
              render={<Button variant="outline" className="min-w-24" />}
            >
              Cancel
            </DialogClose>
            <Button
              type="submit"
              className="min-w-24"
              disabled={update.isPending}
            >
              {update.isPending && <Loader2 className="size-4 animate-spin" />}
              Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
