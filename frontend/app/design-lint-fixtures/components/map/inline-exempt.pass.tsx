// Expect: clean
// Inline styles are exempt under **/components/map/** for per-datum map styling.
export function InlineExempt({ x }: { x: number }) {
  return <div style={{ left: x }}>positioned</div>
}
