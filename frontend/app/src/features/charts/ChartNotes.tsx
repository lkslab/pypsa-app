import { displayName, labelNote } from "@/lib/registry/carriers"

/** What a chart's payload says about itself (dropped series, caveats), muted under the canvas. */
export function ChartNotes({
  notes,
  label = displayName,
}: {
  notes: string[] | null | undefined
  label?: (id: string, dimension: string) => string
}) {
  if (!notes?.length) return null
  return (
    <ul className="mt-2 list-disc space-y-0.5 pl-4 text-xs text-muted-foreground">
      {notes.map((note, i) => (
        <li key={i}>{labelNote(note, label)}</li>
      ))}
    </ul>
  )
}
