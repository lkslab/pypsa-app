// Expect: design/focus-pairing
// A bare outline-none leaves a keyboard user with no focus indicator.
export function FocusPairingFail() {
  return <button className="outline-none">open</button>
}
