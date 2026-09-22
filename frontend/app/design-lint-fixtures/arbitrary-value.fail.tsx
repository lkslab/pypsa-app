// Expect: shadcn/no-arbitrary-values
// An off-scale value must come from the scale.
export function ArbitraryValue() {
  return <div className="p-[13px]">arbitrary</div>
}
