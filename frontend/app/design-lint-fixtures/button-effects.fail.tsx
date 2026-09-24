// Expect: shadcn/no-restyle
// The Button contract denies effects overrides.
import { Button } from "@/components/ui/button"

export function ButtonEffects() {
  return <Button className="opacity-50">restyled</Button>
}
