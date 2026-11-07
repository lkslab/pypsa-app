// Expect: design/banned-classes
// Uppercase labels are banned, DESIGN.md wants sentence case.
export function BannedClass() {
  return <div className="uppercase">label</div>
}
