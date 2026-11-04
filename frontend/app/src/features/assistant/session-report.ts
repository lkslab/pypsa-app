import { createContext } from "react"

/** The report bound to the chat session on screen, or null. Provided by `ChatPane`. */
export const SessionReportContext = createContext<string | null>(null)
