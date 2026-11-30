/**
 * The Session page, with header chrome, the turn timeline and the tab strip
 * (Trace | Prompt | Chat | Artifacts | Runs & figures). Owns which turn and
 * which span are selected - both are plain state here, not query-cache
 * derived, since they're view selection rather than server data.
 */
import { useState } from "react"
import { Link, useLocation, useParams } from "react-router"
import { Badge } from "@/components/ui/badge"
import { Header } from "@/components/shell/Header"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useArtifacts, useSession, useTurns, type SessionOpener } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { ArtifactsTab } from "./ArtifactsTab"
import { ChatTab } from "./ChatTab"
import { Composer } from "./Composer"
import { PromptTab } from "./PromptTab"
import { RunsTab } from "./RunsTab"
import { Timeline } from "./Timeline"
import { TraceTab } from "./TraceTab"
import { useLiveSpans, type LiveStatus } from "./useLiveSpans"

const LIVE_LABEL: Record<LiveStatus, string> = {
  connecting: "connecting",
  live: "live",
  closed: "disconnected",
}

const LIVE_DOT_CLASSNAME: Record<LiveStatus, string> = {
  connecting: "bg-muted-foreground/40",
  live: "bg-success",
  closed: "bg-destructive",
}

function LiveChip({ status }: { status: LiveStatus }) {
  return (
    <Badge variant="outline" className="gap-1.5">
      <span className={cn("size-1.5 rounded-full", LIVE_DOT_CLASSNAME[status])} />
      {LIVE_LABEL[status]}
    </Badge>
  )
}

export function SessionPage() {
  const { sessionId } = useParams<{ sessionId: string }>()
  const id = sessionId ?? ""
  const location = useLocation()
  const opener = (location.state as { opener?: SessionOpener } | null)?.opener

  const { data: session } = useSession(id)
  const { data: turns } = useTurns(id)
  const { data: artifacts } = useArtifacts(id)
  const liveStatus = useLiveSpans(id)

  const [selectedTurnId, setSelectedTurnId] = useState<string | undefined>(undefined)
  const [selectedSpanId, setSelectedSpanId] = useState<string | undefined>(undefined)
  const [tab, setTab] = useState("trace")

  const selectedTurn =
    (selectedTurnId && turns?.find((turn) => turn.message_id === selectedTurnId)) || turns?.at(-1)

  // Clamps the span selection to the effective turn: a click already resets it
  // via `selectTurn`, but the fallback-to-last-turn default also moves when a
  // live update appends a new turn. Adjusting state during render (React's
  // documented pattern, already used for `useLiveSpans`' own subscription
  // reset) catches that case too - otherwise the detail pane could keep
  // showing a span from a turn no longer visible.
  const [spanResetKey, setSpanResetKey] = useState(selectedTurn?.message_id)
  if (selectedTurn?.message_id !== spanResetKey) {
    setSpanResetKey(selectedTurn?.message_id)
    setSelectedSpanId(undefined)
  }

  const selectTurn = (messageId: string) => {
    setSelectedTurnId(messageId)
    setSelectedSpanId(undefined)
  }

  return (
    <div className="flex h-full flex-col">
      <Header
        breadcrumb={
          <>
            <Link to="/" className="text-muted-foreground hover:text-foreground">
              Sessions
            </Link>
            <span className="text-muted-foreground">›</span>
            <span className="min-w-0 truncate font-mono">{session?.name ?? id}</span>
          </>
        }
      >
        <LiveChip status={liveStatus} />
        {session?.model && (
          <Badge variant="outline" className="font-mono">
            {session.model}
          </Badge>
        )}
        {session?.batch && <Badge variant="secondary">{session.batch}</Badge>}
      </Header>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-x-hidden md:flex-row">
        <Timeline
          turns={turns ?? []}
          selectedMessageId={selectedTurn?.message_id}
          onSelect={selectTurn}
          snapshots={artifacts?.snapshots}
        />
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <Tabs value={tab} onValueChange={(v) => v && setTab(v)} className="flex min-h-0 min-w-0 flex-1 flex-col">
            <TabsList variant="line" className="w-full shrink-0 justify-start overflow-x-auto rounded-none border-b border-border px-2">
              <TabsTrigger value="trace">Trace</TabsTrigger>
              <TabsTrigger value="prompt">Prompt</TabsTrigger>
              <TabsTrigger value="chat">Chat</TabsTrigger>
              <TabsTrigger value="artifacts">Artifacts</TabsTrigger>
              <TabsTrigger value="runs">Runs & figures</TabsTrigger>
            </TabsList>
            <TabsContent value="trace" className="min-h-0 flex-1">
              <TraceTab
                sessionId={id}
                messageId={selectedTurn?.message_id}
                selectedSpanId={selectedSpanId}
                onSelectSpan={setSelectedSpanId}
              />
            </TabsContent>
            <TabsContent value="prompt" className="min-h-0 flex-1">
              <PromptTab sessionId={id} messageId={selectedTurn?.message_id} />
            </TabsContent>
            <TabsContent value="chat" className="min-h-0 flex-1">
              <ChatTab sessionId={id} />
            </TabsContent>
            <TabsContent value="artifacts" className="min-h-0 flex-1">
              <ArtifactsTab sessionId={id} />
            </TabsContent>
            <TabsContent value="runs" className="min-h-0 flex-1">
              <RunsTab sessionId={id} onSelectTurn={selectTurn} />
            </TabsContent>
          </Tabs>
          <Composer sessionId={id} opener={opener} selectedTurn={selectedTurn} />
        </div>
      </div>
    </div>
  )
}
