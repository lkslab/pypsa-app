import { useCallback } from "react"
import { useNavigate } from "react-router"
import { openTab, projectLocation, useTabStore, type TabDescriptor } from "@/stores/tabs"

/**
 * Open an artifact as a workspace tab from anywhere in the app. openTab lands
 * it in the focused group; navigating to the store's projection reveals the
 * workspace. Inside the workspace UrlSync makes the same navigation a no-op.
 */
export function useOpenInWorkspace() {
  const navigate = useNavigate()
  return useCallback(
    (desc: TabDescriptor) => {
      openTab(desc)
      navigate(projectLocation(useTabStore.getState()))
    },
    [navigate],
  )
}
