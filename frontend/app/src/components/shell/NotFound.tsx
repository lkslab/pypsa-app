import { Link, useLocation } from "react-router"
import { FileQuestion } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { useDocumentTitle } from "@/lib/document-title"
import { cn } from "@/lib/utils"

/**
 * A stale or mistyped link should say so rather than silently landing somewhere
 * else. Used both as the router's catch-all page and for a tab whose content no
 * longer resolves, which differ only in button variant and background.
 */
export function NotFound({
  variant = "outline",
  className,
}: {
  variant?: "outline" | "link"
  className?: string
}) {
  const { pathname } = useLocation()
  useDocumentTitle("Not found")
  return (
    <Empty className={cn("h-full border-0", className)}>
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <FileQuestion />
        </EmptyMedia>
        <EmptyTitle>Page not found</EmptyTitle>
        <EmptyDescription>
          Nothing matches <code className="font-mono">{pathname}</code>.
        </EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <Button variant={variant} render={<Link to="/networks" />}>
          Go to networks
        </Button>
      </EmptyContent>
    </Empty>
  )
}
