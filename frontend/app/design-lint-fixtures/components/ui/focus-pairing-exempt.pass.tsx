// Expect: clean
// The stock primitives draw their own halo, so ui/ is not policed.
export function FocusPairingExempt() {
  return <button className="outline-none">stock</button>
}
