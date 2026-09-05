/**
 * Re-run an existing run. The list rows carry RunSummary, which omits the cache
 * spec, snakemake args and import paths — prefilling from it would quietly drop
 * settings and produce a different run than the one being repeated. So fetch the
 * full record first, then open the form.
 */
import { useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { fetchRun, showApiError } from "@/lib/api/queries"
import { showDialog } from "@/stores/dialogs"
import { runToForm } from "./run-form"

export function useRerun() {
  const qc = useQueryClient()
  const [pendingId, setPendingId] = useState<string | null>(null)

  const rerun = async (id: string) => {
    setPendingId(id)
    try {
      const run = await fetchRun(qc, id)
      showDialog({ kind: "newRun", initial: runToForm(run) })
    } catch (err) {
      showApiError(err)
    } finally {
      setPendingId(null)
    }
  }

  return { rerun, pendingId }
}
