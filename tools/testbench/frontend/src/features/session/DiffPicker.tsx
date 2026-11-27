/**
 * Picks a turn to diff the current turn's prompt against. A session Select
 * (current session first) narrows the turn Select, each turn labeled by its
 * index and the first line of its user text.
 */
import { useState } from "react"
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
import { useSessions, useTurns } from "@/lib/api/queries"
import type { Turn } from "@/lib/api/client"

interface DiffPickerProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  currentSessionId: string
  /** Called with the picked turn's `"{sessionId}/{messageId}"` ref. */
  onPick: (ref: string) => void
}

function turnLabel(turn: Turn, index: number): string {
  const preview = turn.user_text?.split("\n", 1)[0]?.trim()
  return preview ? `#${index + 1} ${preview}` : `#${index + 1}`
}

/** Deferred to a mounted child so the sessions/turns queries fire only while open. */
export function DiffPicker({ open, onOpenChange, currentSessionId, onPick }: DiffPickerProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Diff against</DialogTitle>
          <DialogDescription>Pick a turn to compare this turn's prompt against.</DialogDescription>
        </DialogHeader>
        {open && <DiffPickerForm currentSessionId={currentSessionId} onPick={onPick} />}
      </DialogContent>
    </Dialog>
  )
}

function DiffPickerForm({
  currentSessionId,
  onPick,
}: {
  currentSessionId: string
  onPick: (ref: string) => void
}) {
  const { data: sessions } = useSessions()
  const [sessionId, setSessionId] = useState(currentSessionId)
  const [messageId, setMessageId] = useState<string | null>(null)
  const { data: turns } = useTurns(sessionId)

  const others = (sessions ?? []).filter((s) => s.id !== currentSessionId)
  const current = (sessions ?? []).find((s) => s.id === currentSessionId)
  const sessionItems = [
    ...(current ? [current] : []),
    ...others,
  ].map((s) => ({ value: s.id, label: s.name ?? s.id }))

  const turnItems = (turns ?? []).map((turn, i) => ({ value: turn.message_id, label: turnLabel(turn, i) }))

  return (
    <>
      <div className="flex flex-col gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">Session</span>
          <Select
            value={sessionId}
            onValueChange={(v) => {
              if (!v) return
              setSessionId(v)
              setMessageId(null)
            }}
            items={sessionItems}
          >
            <SelectTrigger aria-label="Session" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {sessionItems.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">Turn</span>
          <Select value={messageId} onValueChange={setMessageId} items={turnItems}>
            <SelectTrigger aria-label="Turn" className="w-full">
              <SelectValue placeholder="Choose a turn" />
            </SelectTrigger>
            <SelectContent>
              {turnItems.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
        <Button
          className="min-w-24"
          disabled={!messageId}
          onClick={() => messageId && onPick(`${sessionId}/${messageId}`)}
        >
          Diff
        </Button>
      </DialogFooter>
    </>
  )
}
