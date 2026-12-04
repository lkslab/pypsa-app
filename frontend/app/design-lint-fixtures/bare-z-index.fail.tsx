// Expect: design/banned-classes
// A bare z-N skips the named scale in DESIGN.md §1.
export function BareZIndex() {
  return <div className="relative z-10" />
}
