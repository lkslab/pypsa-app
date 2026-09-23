// Expect: shadcn/no-inline-styles
// Outside the exempted sites, styling stays in classes and the theme.
export function InlinePoliced() {
  return <div style={{ padding: 8 }}>policed</div>
}
