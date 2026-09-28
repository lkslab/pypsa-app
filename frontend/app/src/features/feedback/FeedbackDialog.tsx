/**
 * The "Send feedback" dialog, reached from the sidebar footer in every mode.
 * Assembles its own context (route, app version, deployment mode, browser,
 * and the active chat session, if any). Send posts to /api/v1/feedback and
 * only renders in server mode, the GitHub fallback works everywhere.
 */
import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { useLocation } from "react-router"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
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
  const send = useSendFeedback()

  const appVersion = version?.version ?? "unknown"
  const userAgent = navigator.userAgent
  const ctx: IssueContext = { route, appVersion, mode, userAgent, sessionId }
  const apiContext = {
    route,
    app_version: appVersion,
    mode,
    user_agent: userAgent,
    ...(sessionId ? { session_id: sessionId } : {}),
  }
  const valid = comment.trim().length > 0

  const reset = () => {
    setKind("bug")
    setComment("")
  }

  const close = () => {
    onOpenChange(false)
    reset()
  }

  const openIssue = () => {
    const { url, tooLong, body } = buildIssueLink(kind, comment, ctx)
    if (tooLong) void copyToClipboard(body, "Issue text copied, paste it into the form")
    window.open(url, "_blank", "noopener")
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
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

  // A no-break space before each separator keeps it on the segment it follows.
  const sessionLabel = sessionId ? `\u00a0· chat ${sessionId.slice(0, 8)}` : ""
  const contextLine = `Attached: ${route}\u00a0· v${appVersion}\u00a0· ${mode}\u00a0· ${browserName(userAgent)}${sessionLabel}`

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next)
        if (!next) reset()
      }}
    >
      <DialogContent className="md:max-w-lg">
        <DialogHeader>
          <DialogTitle>Send feedback</DialogTitle>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel>Type</FieldLabel>
            <ToggleGroup
              aria-label="Type"
              variant="outline"
              value={[kind]}
              onValueChange={(v) => {
                const next = v[0]
                if (next && isReportKind(next)) setKind(next)
              }}
              className="w-full"
            >
              {KINDS.map((k) => (
                <ToggleGroupItem key={k} value={k} className="flex-1">
                  {KIND_LABEL[k]}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          </Field>
          <Field>
            <FieldLabel htmlFor="feedback-comment">What happened, or what would help?</FieldLabel>
            <Textarea
              id="feedback-comment"
              autoFocus
              required
              maxLength={COMMENT_MAX}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
            />
          </Field>
          <p className="font-mono text-xs wrap-anywhere text-muted-foreground">{contextLine}</p>
          <DialogFooter className="flex-wrap">
            <Button type="button" variant="link" onClick={openIssue} disabled={!valid}>
              Open a GitHub issue instead
            </Button>
            <Button type="button" variant="outline" className="min-w-24" onClick={() => close()}>
              Cancel
            </Button>
            {mode === "server" && (
              <Button type="submit" className="min-w-24" disabled={!valid || send.isPending}>
                {send.isPending && <Loader2 className="size-4 animate-spin" />}
                Send
              </Button>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
