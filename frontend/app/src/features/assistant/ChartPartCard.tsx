/**
 * A `plot` or `custom-figure` part in a chat turn: the same `PlotChart`/`FigureChart` the
 * report page renders, mounted read-only (no frame editing, nothing ever selected) at the
 * chat column's full width, like a session figure card, inside a `Card` the same way a
 * session figure or change card gets one. The directive is opaque to the reader here, the "Copy directive" action is
 * how a chart drawn in chat makes it into a report, by hand: pasted into the editor, it
 * parses the same as one the editor's own slash menu (its Chart item) would have inserted.
 */
import { useEffect, useRef, useState } from "react"
import { Check, Copy } from "lucide-react"
import { Card, CardContent, CardFooter } from "@/components/ui/card"
import { IconButton } from "@/components/icon-button"
import type { CustomFigurePart, PlotPart } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { FigureChart, PlotChart } from "@/features/reports"

export function ChartPartCard({ part }: { part: PlotPart | CustomFigurePart }) {
  const [copied, setCopied] = useState(false)
  const resetTimer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(resetTimer.current), [])

  const copyDirective = async () => {
    if (await copyToClipboard(part.directive, null)) {
      setCopied(true)
      clearTimeout(resetTimer.current)
      resetTimer.current = setTimeout(() => setCopied(false), 1500)
    }
  }

  return (
    <Card size="sm" className="w-full">
      <CardContent>
        {part.type === "plot" ? (
          <PlotChart
            kind={part.kind}
            networkId={part.network_id}
            // The registry's own directive attrs are always string-valued (the
            // same values a report's ::plot directive would parse them as), but
            // the schema types this generically since a bundle can carry any JSON.
            params={(part.params ?? {}) as Record<string, string>}
            frame={{}}
            width="full"
            stacked={false}
            selected={false}
            editable={false}
          />
        ) : (
          <FigureChart
            projectId={part.project_id}
            figureId={part.figure_id}
            frame={{}}
            width="full"
            stacked={false}
            selected={false}
            editable={false}
          />
        )}
      </CardContent>
      <CardFooter className="justify-end">
        <IconButton label={copied ? "Copied" : "Copy directive"} type="button" onClick={copyDirective}>
          {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
        </IconButton>
      </CardFooter>
    </Card>
  )
}
