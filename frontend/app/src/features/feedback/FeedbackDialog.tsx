/**
 * The "Send feedback" dialog, reached from the sidebar footer in every mode.
 * Assembles its own context (route, app version, deployment mode, browser,
 * and the active chat session, if any). Send posts to /api/v1/feedback in
 * server mode; local mode has no inbox, so its primary opens a GitHub issue.
 */
import { useState, type FormEvent } from "react"
import { ChevronDown, ExternalLink, Loader2 } from "lucide-react"
import { useLocation } from "react-router"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldLabel } from "@/components/ui/field"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { copyToClipboard } from "@/lib/clipboard"
import { buildIssueLink, type IssueContext, type ReportKind } from "@/lib/links"
import { useSendFeedback } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

const COMMENT_MAX = 4000

const KIND_LABEL: Record<ReportKind, string> = { bug: "Bug", idea: "Idea", other: "Other" }
const KIND_PROMPT: Record<ReportKind, string> = {
  bug: "What happened?",
  idea: "What would help?",
  other: "What is on your mind?",
}
const KINDS: ReportKind[] = ["bug", "idea", "other"]

function isReportKind(value: string): value is ReportKind {
  return (KINDS as readonly string[]).includes(value)
}

/**
 * First matching browser family, checked in an order that resolves the
 * overlap (Edge and Chrome user agents both carry `Safari`, Chrome's also
 * carries `Chrome`), or the raw string cut to 40 chars when nothing matches.
 */
function browserName(userAgent: string): string {
  const families: [RegExp, string][] = [
    [/Edg\//, "Edge"],
    [/Firefox\//, "Firefox"],
    [/Chrome\//, "Chrome"],
    [/Safari\//, "Safari"],
  ]
  for (const [pattern, name] of families) {
    if (pattern.test(userAgent)) return name
  }
  return userAgent.slice(0, 40)
}

export function FeedbackDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { pathname: route } = useLocation()
  const { deploymentMode: mode, version } = useAuth()
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  // Only attach the active chat session when the current route is actually
  // inside that project (`/projects/<id>` or `/projects/<id>/...`); otherwise
  // a report from e.g. /settings or /admin would carry a stale session_id.
  const sessionId = useWorkspaceLayout((s) =>
    activeProjectId != null &&
    (route === `/projects/${activeProjectId}` || route.startsWith(`/projects/${activeProjectId}/`))
      ? s.activeSessions[activeProjectId]
      : undefined,
  )
  const [kind, setKind] = useState<ReportKind>("bug")
  const [comment, setComment] = useState("")
  // Off strips where the report came from (page, browser, chat). Version and
  // mode always go along, the report is unreadable without them.
  const [diagnostics, setDiagnostics] = useState(true)
  const [preview, setPreview] = useState(false)
  const send = useSendFeedback()
  const server = mode === "server"

  const appVersion = version?.version ?? "unknown"
  const userAgent = diagnostics ? navigator.userAgent : ""
  const shownRoute = diagnostics ? route : ""
  const shownSession = diagnostics ? sessionId : undefined
  const ctx: IssueContext = { route: shownRoute, appVersion, mode, userAgent, sessionId: shownSession }
  const apiContext = {
    route: shownRoute,
    app_version: appVersion,
    mode,
    user_agent: userAgent,
    ...(shownSession ? { session_id: shownSession } : {}),
  }
  const valid = comment.trim().length > 0

  const reset = () => {
    setKind("bug")
    setComment("")
    setDiagnostics(true)
    setPreview(false)
  }

  const openIssue = () => {
    const { url, tooLong, body } = buildIssueLink(kind, comment, ctx)
    if (tooLong) void copyToClipboard(body, "Issue text copied, paste it into the form")
    window.open(url, "_blank", "noopener")
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    if (!server) {
      openIssue()
      onOpenChange(false)
      reset()
      return
    }
    send.mutate(
      { kind, comment: comment.trim(), context: apiContext },
      {
        onSuccess: () => {
          toast.success("Feedback sent")
          onOpenChange(false)
          reset()
        },
      },
    )
  }

  const previewLines = [
    `Version ${appVersion} · Mode ${mode}`,
    ...(diagnostics
      ? [
          `Route ${route}`,
          `Browser ${browserName(navigator.userAgent)}${sessionId ? ` · Chat ${sessionId.slice(0, 8)}` : ""}`,
        ]
      : []),
  ]

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next)
        if (!next) reset()
      }}
    >
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Send feedback</DialogTitle>
          {!server && (
            <DialogDescription>Opens a prefilled GitHub issue. Nothing is sent from this app.</DialogDescription>
          )}
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel>Type</FieldLabel>
            <ToggleGroup
              aria-label="Type"
              variant="segmented"
              value={[kind]}
              onValueChange={(v) => {
                const next = v[0]
                if (next && isReportKind(next)) setKind(next)
              }}
            >
              {KINDS.map((k) => (
                <ToggleGroupItem key={k} value={k}>
                  {KIND_LABEL[k]}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          </Field>
          <Field>
            <FieldLabel htmlFor="feedback-comment">{KIND_PROMPT[kind]}</FieldLabel>
            <Textarea
              id="feedback-comment"
              autoFocus
              required
              rows={4}
              maxLength={COMMENT_MAX}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
            />
          </Field>
          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between gap-4">
              <label className="flex items-center gap-2 text-sm">
                <Checkbox checked={diagnostics} onCheckedChange={setDiagnostics} />
                Include page and browser details
              </label>
              <Button
                type="button"
                variant="muted"
                size="xs"
                aria-expanded={preview}
                onClick={() => setPreview(!preview)}
              >
                {preview ? "Hide" : "Preview"}
                <ChevronDown data-icon="inline-end" className={preview ? "rotate-180" : undefined} />
              </Button>
            </div>
            {preview && (
              <pre className="rounded-md bg-muted px-3 py-2 font-mono text-xs wrap-anywhere whitespace-pre-wrap text-muted-foreground">
                {previewLines.join("\n")}
              </pre>
            )}
          </div>
          <DialogFooter>
            {server && (
              <Button type="button" variant="muted" className="md:mr-auto" onClick={openIssue} disabled={!valid}>
                <ExternalLink data-icon="inline-start" />
                GitHub issue instead
              </Button>
            )}
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
            <Button type="submit" className="min-w-24" disabled={!valid || send.isPending}>
              {send.isPending && <Loader2 className="size-4 animate-spin" />}
              {!server && <ExternalLink data-icon="inline-start" />}
              {server ? "Send feedback" : "Open GitHub issue"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
