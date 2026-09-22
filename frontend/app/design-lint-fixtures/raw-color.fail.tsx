// Expect: shadcn/no-raw-colors
// A raw palette colour must come from a theme token.
export function RawColor() {
  return <div className="bg-pink-500">raw</div>
}
