/**
 * The Adjust prompt of a board figure: a popover with one line of text that
 * becomes a chat message naming the figure, its network and its board entry,
 * so the agent redraws the same plot with changed parameters and replaces the
 * entry (lkslab/pypsa-app#495). The agent is the only way to change a figure.
 */
import { useId, useState } from "react"
import { SlidersHorizontal } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { adjustMessage } from "./board-text"

export function AdjustPrompt({
  title,
  network,
  entryId,
  onSubmit,
}: {
  title: string
  /** The network's display name, as the agent lists it. */
  network: string
  entryId: string
  onSubmit: (message: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState("")
  const inputId = useId()

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (next) setText("")
      }}
    >
      <PopoverTrigger render={<IconButton label="Adjust" hint="Ask the assistant for a changed version" />}>
        <SlidersHorizontal className="size-4" />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80">
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault()
            const change = text.trim()
            if (!change) return
            onSubmit(adjustMessage(title, network, entryId, change))
            setOpen(false)
          }}
        >
          <Field>
            <FieldLabel htmlFor={inputId}>Change this figure</FieldLabel>
            <Input
              id={inputId}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Only the winter weeks"
              autoFocus
            />
          </Field>
          <div className="flex justify-end">
            <Button type="submit" size="sm" disabled={!text.trim()}>
              Send
            </Button>
          </div>
        </form>
      </PopoverContent>
    </Popover>
  )
}
