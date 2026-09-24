// Expect: shadcn/no-restyle
// The Button contract denies typography overrides; size="xs" carries compact text.
import { Button } from "@/components/ui/button"

export function ButtonTypography() {
  return <Button className="text-xs">restyled</Button>
}
