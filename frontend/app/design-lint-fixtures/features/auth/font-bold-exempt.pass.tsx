// Expect: clean
// font-bold is exempt under **/features/auth/** for the auth page titles.
export function FontBoldExempt() {
  return <h1 className="font-bold">Sign in</h1>
}
