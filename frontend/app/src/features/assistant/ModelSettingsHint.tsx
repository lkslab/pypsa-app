import { Link } from "react-router"
import { modelsPath } from "@/lib/model-names"
import { useAuth } from "@/stores/auth"

/**
 * Links to the model settings for a user who may change them, else tells them
 * to ask an admin. Mirrors the model picker footer's admin check.
 */
export function ModelSettingsHint({ link, ask, className }: { link: string; ask: string; className?: string }) {
  const { canAdminister, deploymentMode } = useAuth()
  if (canAdminister || deploymentMode === "local") {
    return (
      <Link to={modelsPath(deploymentMode)} className={className ?? "underline underline-offset-2"}>
        {link}
      </Link>
    )
  }
  return <span className={className}>{ask}</span>
}
