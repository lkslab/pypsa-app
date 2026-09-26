// Expect: shadcn/no-restyle
// The Button contract denies shape overrides.
import { Button } from "@/components/ui/button"

export function ButtonShape() {
  return <Button className="rounded-full">restyled</Button>
}
