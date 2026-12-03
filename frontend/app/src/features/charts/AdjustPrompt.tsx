/** The Adjust control of a chart: a popover with one input that hands a chat message to `onSend`. */
import { useEffect, useState } from "react"
import { SlidersHorizontal } from "lucide-react"
import { Button } from "@/components/ui/button"
import { IconButton } from "@/components/icon-button"
import { adjustMessage, type AdjustTarget } from "./adjust"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"

const EXAMPLES = [
  "only the winter weeks",
  "group by carrier",
  "show it as a stacked area",
  "leave out the batteries",
]
const ROTATE_MS = 3000

export function AdjustPrompt({
  title,
  target,
  onSend,
  variant = "button",
}: {
  title: string
  target: AdjustTarget
  /** Gets the finished chat message. */
  onSend: (message: string) => void
  variant?: "button" | "icon"
}) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState("")
  const [example, setExample] = useState(0)

  useEffect(() => {
    if (!open) return
    const timer = setInterval(() => setExample((i) => (i + 1) % EXAMPLES.length), ROTATE_MS)
    return () => clearInterval(timer)
  }, [open])

  const send = () => {
    const wanted = text.trim()
    if (!wanted) return
    onSend(adjustMessage(target, title, wanted))
    setText("")
    setOpen(false)
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      {variant === "icon" ? (
        <PopoverTrigger render={<IconButton label="Adjust in chat" type="button" />}>
          <SlidersHorizontal />
        </PopoverTrigger>
      ) : (
        <PopoverTrigger
          render={<Button type="button" variant="outline" size="sm" className="max-md:min-h-11" />}
        >
          <SlidersHorizontal />
          Adjust
        </PopoverTrigger>
      )}
      <PopoverContent align="end" className="w-72">
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            send()
          }}
        >
          <Input
            autoFocus
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={`e.g. ${EXAMPLES[example]}`}
            aria-label="What to change"
          />
          <Button type="submit" size="sm" disabled={!text.trim()}>
            Send
          </Button>
        </form>
      </PopoverContent>
    </Popover>
  )
}
