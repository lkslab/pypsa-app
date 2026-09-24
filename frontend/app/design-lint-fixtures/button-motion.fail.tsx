// Expect: shadcn/no-restyle
// The Button contract denies motion overrides.
import { Button } from "@/components/ui/button"

export function ButtonMotion() {
  return <Button className="transition-none">restyled</Button>
}
