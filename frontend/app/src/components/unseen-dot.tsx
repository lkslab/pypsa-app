/** A small warning disc marking something new off screen, with a screen-reader label. */
export function UnseenDot({ label }: { label: string }) {
  return (
    <>
      <span role="status" className="sr-only">
        {label}
      </span>
      <span aria-hidden className="inline-block size-1.5 shrink-0 rounded-full bg-warning" />
    </>
  )
}
