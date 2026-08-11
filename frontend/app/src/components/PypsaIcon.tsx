import { forwardRef } from "react"
import type { LucideIcon, LucideProps } from "lucide-react"

/**
 * The PyPSA mark, monochrome: a triangular ring with a node at each corner.
 * Drawn by hand rather than via createLucideIcon, which is stroke-only.
 */
export const PypsaIcon = forwardRef<SVGSVGElement, LucideProps>(
  ({ size = 24, strokeWidth: _strokeWidth, absoluteStrokeWidth: _abs, ...props }, ref) => (
    <svg
      ref={ref}
      xmlns="http://www.w3.org/2000/svg"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinejoin="round"
      {...props}
    >
      <path d="M12 5.25 4.08 18.75h15.84z" />
      <circle cx="12" cy="5.25" r="2.7" fill="currentColor" stroke="none" />
      <circle cx="4.08" cy="18.75" r="2.7" fill="currentColor" stroke="none" />
      <circle cx="19.92" cy="18.75" r="2.7" fill="currentColor" stroke="none" />
    </svg>
  ),
) as LucideIcon

PypsaIcon.displayName = "PypsaIcon"
