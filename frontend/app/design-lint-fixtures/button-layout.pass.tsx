// Expect: clean
// Layout, spacing, shape and font-size overrides stay ergonomic on the Button.
import { Button } from "@/components/ui/button"

export function ButtonLayout() {
  return <Button className="mt-4 w-full p-2 rounded-full text-xs">ok</Button>
}
