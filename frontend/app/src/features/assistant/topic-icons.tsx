import type { ReactNode, SVGProps } from "react"

export type TopicIcon = (props: SVGProps<SVGSVGElement>) => ReactNode

// Frame and axes use currentColor; the one subject accent takes a chart token.
export function Glyph({ children, ...props }: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      {children}
    </svg>
  )
}

export const GenericTopicIcon: TopicIcon = (p) => (
  <Glyph {...p}>
    <path d="M4 4v16h16" />
    <path d="M8 15l3-4 3 2 4-6" className="stroke-chart-2" />
  </Glyph>
)
