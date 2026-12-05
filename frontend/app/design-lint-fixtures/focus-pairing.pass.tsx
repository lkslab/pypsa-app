// Expect: clean
// A suppressed outline is fine when the same string replaces it, or with a reasoned disable.
export function FocusPairingPass() {
  return (
    <>
      <button className="outline-none focus-visible:ring-2 focus-visible:ring-ring">ring</button>
      <button className="outline-none focus-visible:outline-solid focus-visible:outline-2">
        outline
      </button>
      <button
        // eslint-disable-next-line design/focus-pairing -- focus stays in the editor
        className="outline-hidden"
      >
        exempt
      </button>
    </>
  )
}
