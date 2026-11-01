import { createContext } from "react"

/** Set while a section body is rendering, so SectionBar can refuse to nest inside one. */
export const InsideTabPage = createContext(false)
