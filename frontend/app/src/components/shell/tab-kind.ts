import { createContext, type ComponentType } from "react"

/** Set while a section body is rendering, so SectionBar can refuse to nest inside one. */
export const InsideTabPage = createContext(false)

/** One section a tab kind offers, a bar label plus the component that fills the pane while it's active. */
export interface SectionDef<E> {
  id: string
  label: string
  component: ComponentType<{ entity: E }>
}

/** Declares a workspace tab kind's (network, run, report) sections to `TabPage`. */
export interface TabKindDescriptor<E> {
  sections: readonly SectionDef<E>[]
  /** Called once per mount with the first entity, the result locked for the tab's life. */
  defaultSection: (entity: E) => string
}
