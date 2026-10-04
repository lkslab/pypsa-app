import { Link } from "react-router"
import { cn } from "@/lib/utils"
import { modelsPath } from "@/lib/model-names"
import { useAuth } from "@/stores/auth"

/**
 * Links to the model settings for a user who may change them, else tells them
 * to ask an admin. `className` is layout only: the link carries its own underline.
 */
export function ModelSettingsHint({ link, ask, className }: { link: string; ask: string; className?: string }) {
  const { canConfigureModels, deploymentMode } = useAuth()
  if (canConfigureModels) {
    return (
      <Link to={modelsPath(deploymentMode)} className={cn("underline underline-offset-2", className)}>
        {link}
      </Link>
    )
  }
  return <span className={className}>{ask}</span>
}
