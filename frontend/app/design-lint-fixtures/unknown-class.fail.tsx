// Expect: shadcn/no-unknown-classes
// A class Tailwind cannot generate never ships.
export function UnknownClass() {
  return <div className="rounded-huge">unknown</div>
}
