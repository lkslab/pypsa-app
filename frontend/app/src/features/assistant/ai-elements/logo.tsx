import { cn } from "@/lib/utils"

/**
 * The app logo (`public/favicon.svg`) inline, so the thinking roll can drive
 * its parts. `dots={false}` fades the three dots out.
 */
function Logo({ className, dots = true }: { className?: string; dots?: boolean }) {
  return (
    <svg
      viewBox="0 0 450 450"
      aria-hidden="true"
      data-slot="logo"
      className={cn("overflow-visible", className)}
    >
      <g data-slot="logo-bars" fill="#d10a49">
        <path d="M219.38,142.49l-111.54,189.62c-9.84-13.92-25.63-23.35-43.67-24.59l112.02-190.44c9.59,14.13,25.22,23.83,43.18,25.41h0Z" />
        <path d="M384.71,307.11c-13.19,1.17-26.04,6.79-36.14,16.89-2.66,2.66-5.01,5.51-7.04,8.51l-111.78-190.02c17.96-1.57,33.59-11.28,43.18-25.41l111.77,190.03h0Z" />
        <path d="M337.08,390.37H113.16c3.47-7.46,5.39-15.77,5.39-24.54s-2.11-17.83-5.87-25.56h224.38c-7.5,15.81-7.5,34.29,0,50.1h0Z" />
      </g>
      <g
        data-slot="logo-dots"
        className={cn("transition-opacity duration-200", dots ? "opacity-100" : "opacity-0")}
      >
        <circle cx="389.89" cy="365.33" r="50.1" fill="#2993b5" />
        <circle cx="224.57" cy="84.27" r="50.1" fill="#ffbf00" />
        <circle cx="60.11" cy="365.33" r="50.1" fill="#0a8754" />
      </g>
    </svg>
  )
}

export { Logo }
