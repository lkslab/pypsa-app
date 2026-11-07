// Expect: clean
// text-lg is exempt under **/features/reports/** for report documents.
export function TextSizeExempt() {
  return <p className="text-lg">Report body</p>
}
