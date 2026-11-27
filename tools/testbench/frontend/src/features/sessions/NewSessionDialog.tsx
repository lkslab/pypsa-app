/**
 * The New session dialog, acting as the user starting a session by picking a
 * project, model and opener. The opener is never sent to `POST /api/sessions`
 * - it rides along as router state so the session page can seed the first
 * turn from it once the session exists.
 */
import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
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
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { ApiError } from "@/lib/api/client"
import { useCreateSession, useModels, usePersonas, useProjects, type SessionOpener } from "@/lib/api/queries"

interface NewSessionDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

const NO_PROJECT = "__no-project__"
const DEFAULT_MODEL = "__default-model__"
type OpenerTab = "persona" | "text"

/** Deferred to a mounted child so the app/model/persona queries fire only while the dialog is open. */
export function NewSessionDialog({ open, onOpenChange }: NewSessionDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>New session</DialogTitle>
          <DialogDescription>Start a session as the user, with an opener to kick it off.</DialogDescription>
        </DialogHeader>
        {open && <NewSessionForm onOpenChange={onOpenChange} />}
      </DialogContent>
    </Dialog>
  )
}

function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong."
}

function NewSessionForm({ onOpenChange }: { onOpenChange: (open: boolean) => void }) {
  const { data: projects, error: projectsError } = useProjects()
  const { data: models, error: modelsError } = useModels()
  const { data: personas, error: personasError } = usePersonas()
  const createSession = useCreateSession()
  // The first lookup error among the three, or `null` when every one that's
  // settled came back clean (a still-pending query reports no error).
  const lookupError = projectsError ?? modelsError ?? personasError

  const [projectId, setProjectId] = useState(NO_PROJECT)
  const [model, setModel] = useState(DEFAULT_MODEL)
  const [instructions, setInstructions] = useState("")
  const [tab, setTab] = useState<OpenerTab>("persona")
  const [personaKey, setPersonaKey] = useState<string | null>(null)
  const [text, setText] = useState("")

  const selectedPersona = personas?.find((p) => p.key === personaKey)
  const canSubmit = tab === "persona" ? personaKey !== null : text.trim().length > 0

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!canSubmit) return
    const opener: SessionOpener =
      tab === "persona" && personaKey !== null
        ? { kind: "persona", key: personaKey }
        : { kind: "text", text: text.trim() }
    createSession.mutate(
      {
        project_id: projectId === NO_PROJECT ? null : projectId,
        model: model === DEFAULT_MODEL ? null : model,
        instructions: instructions.trim() || null,
        opener,
      },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  const projectItems = [
    { value: NO_PROJECT, label: "No project" },
    ...(projects ?? []).map((p) => ({ value: p.id, label: p.name ?? p.id })),
  ]
  const modelItems = [
    { value: DEFAULT_MODEL, label: "App default" },
    ...(models?.models ?? []).map((m) => ({ value: m, label: m })),
  ]
  const personaItems = (personas ?? []).map((p) => ({ value: p.key, label: p.label }))

  return (
    <form onSubmit={submit} className="flex flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <span className="text-sm font-medium">Project</span>
        <Select value={projectId} onValueChange={(v) => v && setProjectId(v)} items={projectItems}>
          <SelectTrigger aria-label="Project" className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {projectItems.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1.5">
        <span className="text-sm font-medium">Model</span>
        <Select value={model} onValueChange={(v) => v && setModel(v)} items={modelItems}>
          <SelectTrigger aria-label="Model" className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {modelItems.map((item) => (
              <SelectItem key={item.value} value={item.value} className="font-mono">
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1.5">
        <label className="text-sm font-medium" htmlFor="new-session-instructions">
          Instructions (optional)
        </label>
        <Textarea
          id="new-session-instructions"
          rows={2}
          value={instructions}
          onChange={(e) => setInstructions(e.target.value)}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <span className="text-sm font-medium">Opener</span>
        <Tabs value={tab} onValueChange={(v) => v && setTab(v as OpenerTab)}>
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="persona">Persona</TabsTrigger>
            <TabsTrigger value="text">Type it</TabsTrigger>
          </TabsList>
          <TabsContent value="persona" className="mt-3 flex flex-col gap-2">
            <Select value={personaKey} onValueChange={setPersonaKey} items={personaItems}>
              <SelectTrigger aria-label="Persona" className="w-full">
                <SelectValue placeholder="Choose a persona" />
              </SelectTrigger>
              <SelectContent>
                {personaItems.map((item) => (
                  <SelectItem key={item.value} value={item.value}>
                    {item.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {selectedPersona && (
              <blockquote className="border-l-2 border-border pl-2 text-sm text-muted-foreground italic">
                “{selectedPersona.opener}”
              </blockquote>
            )}
          </TabsContent>
          <TabsContent value="text" className="mt-3">
            <Textarea
              rows={3}
              placeholder="What should the session open with?"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </TabsContent>
        </Tabs>
      </div>
      {lookupError && <p className="text-sm text-destructive">{errorMessage(lookupError)}</p>}
      {createSession.isError && <p className="text-sm text-destructive">{errorMessage(createSession.error)}</p>}
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
        <Button type="submit" className="min-w-24" disabled={!canSubmit || createSession.isPending}>
          {createSession.isPending && <Loader2 className="size-4 animate-spin" />}
          Start session
        </Button>
      </DialogFooter>
    </form>
  )
}
