/**
 * The five reasons a thumbs-down rating may carry, in the order they appear
 * as chips in the popover.
 */
import type { FeedbackTag } from "@/lib/api/client"

export const FEEDBACK_CHIPS: readonly { id: FeedbackTag; label: string }[] = [
  { id: "not_factual", label: "Not factual" },
  { id: "ignored_instructions", label: "Ignored instructions" },
  { id: "wrong_data", label: "Wrong data" },
  { id: "too_long", label: "Too long" },
  { id: "other", label: "Other" },
]
