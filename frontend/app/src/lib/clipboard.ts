import { toast } from "@/lib/api/queries"

/** Copies text to the clipboard, toasting the outcome, and reports success. */
export async function copyToClipboard(
  text: string,
  successMessage: string | null = "Copied to clipboard",
): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    if (successMessage !== null) toast.success(successMessage)
    return true
  } catch {
    toast.error("Could not copy to the clipboard")
    return false
  }
}

/** True when err is a DOMException from an aborted request. */
export function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError"
}
