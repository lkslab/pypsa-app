/**
 * The dot that says a tab, a section or an explorer row holds figures not
 * looked at yet (lkslab/pypsa-app#495), with the status label a dot alone
 * would not carry. The unseen store decides where it shows.
 */
export function UnseenDot({ label }: { label: string }) {
  return (
    <>
      <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warning" />
      <span role="status" aria-label={label} className="sr-only" />
    </>
  )
}
