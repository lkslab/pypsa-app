// Expect: shadcn/no-restyle
// The Button contract denies typography overrides.
import { Button } from "@/components/ui/button"

export function ButtonTypography() {
  return <Button className="text-xs">restyled</Button>
}
