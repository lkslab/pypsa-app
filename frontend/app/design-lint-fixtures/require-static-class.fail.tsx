// Expect: shadcn/require-static-classes
// A dynamically built className on a design-system component cannot be checked.
import { Card } from "@/components/ui/card"

export function RequireStaticClass({ tone }: { tone: string }) {
  return <Card className={`p-4 ${tone}`}>dynamic</Card>
}
