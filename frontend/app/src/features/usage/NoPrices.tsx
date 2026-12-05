/** The note shown in place of money figures when the instance has no prices set. */
export function NoPrices() {
  return (
    <p className="text-sm text-muted-foreground">
      No prices are set on this instance, so usage shows raw quantities only.
    </p>
  )
}
