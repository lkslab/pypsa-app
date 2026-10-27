/**
 * The two-tone study-type icons of #355's landing canvas: a 24-unit stroke
 * glyph whose frame takes the text colour (so it greys at rest and darkens on
 * hover with its tile) and whose subject takes the brand hues, through the
 * chart tokens so both themes get their own step: green `chart-1`, blue
 * `chart-2`, yellow `chart-3`, red `chart-4`. A bolt is yellow wherever it means
 * electricity; green marks the clean subject.
 */
import type { ReactNode, SVGProps } from "react"

export type StudyTypeIcon = (props: SVGProps<SVGSVGElement>) => ReactNode

const G = "stroke-chart-1"
const B = "stroke-chart-2"
const Y = "stroke-chart-3"
const R = "stroke-chart-4"

function Glyph({ children, ...props }: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      {children}
    </svg>
  )
}

/** Axis in grey, two stacked bars: yellow under green, blue under green. */
export const CapacityExpansionIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M3 3v16a2 2 0 0 0 2 2h16" />
    <rect x="7" y="13" width="4" height="4" rx="0.5" className="fill-chart-3" stroke="none" />
    <rect x="7" y="8" width="4" height="5" rx="0.5" className="fill-chart-1" stroke="none" />
    <rect x="15" y="11" width="4" height="6" rx="0.5" className="fill-chart-2" stroke="none" />
    <rect x="15" y="5" width="4" height="6" rx="0.5" className="fill-chart-1" stroke="none" />
  </Glyph>
)

/** A pole in grey, the wires blue. */
export const TransmissionPlanningIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M12 2v20" />
    <path d="M2 5h20" />
    <path d="M3 3v2" />
    <path d="M7 3v2" />
    <path d="M17 3v2" />
    <path d="M21 3v2" />
    <path d="m19 5-7 7-7-7" className={B} />
  </Glyph>
)

/** A battery in grey, the bolt yellow. */
export const StorageDispatchIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M14.856 6H16a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.935" />
    <path d="M22 14v-4" />
    <path d="M5.14 18H4a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h2.936" />
    <path d="m11 7-3 5h4l-3 5" className={Y} strokeWidth={2.4} />
  </Glyph>
)

/** A handshake in grey, one cuff green and one blue. */
export const CleanProcurementIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="m11 17 2 2a1 1 0 1 0 3-3" />
    <path d="m14 14 2.5 2.5a1 1 0 1 0 3-3l-3.88-3.88a3 3 0 0 0-4.24 0l-.88.88a1 1 0 1 1-3-3l2.81-2.81a5.79 5.79 0 0 1 7.06-.87l.47.28a2 2 0 0 0 1.42.25L21 4" />
    <path d="m21 3 1 11h-2" className={B} />
    <path d="M3 3 2 14l6.5 6.5a1 1 0 1 0 3-3" />
    <path d="M3 4h8" className={G} />
  </Glyph>
)

/** A 2×2 grid outlined in grey, its four zones tinted green, yellow, blue and red. */
export const LocationalMarketsIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <rect x="4" y="4" width="8" height="8" className="fill-chart-1" fillOpacity={0.55} stroke="none" />
    <rect x="12" y="4" width="8" height="8" className="fill-chart-3" fillOpacity={0.55} stroke="none" />
    <rect x="4" y="12" width="8" height="8" className="fill-chart-2" fillOpacity={0.55} stroke="none" />
    <rect x="12" y="12" width="8" height="8" className="fill-chart-4" fillOpacity={0.55} stroke="none" />
    <path d="M12 3v18" />
    <path d="M3 12h18" />
    <rect x="3" y="3" width="18" height="18" rx="2" />
  </Glyph>
)

/** A dashed baseline in grey, the price trace red. */
export const MarginalPriceIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M2 18h20" strokeDasharray="2 3" />
    <path
      d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"
      className={R}
    />
  </Glyph>
)

/** A scale's beam and post in grey, the left pan green and the right pan blue. */
export const AssetCostBenefitIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M12 3v18" />
    <path d="M3 7h1a17 17 0 0 0 8-2 17 17 0 0 0 8 2h1" />
    <path d="M7 21h10" />
    <path d="m19 8 3 8a5 5 0 0 1-6 0zV7" className={B} />
    <path d="m5 8 3 8a5 5 0 0 1-6 0zV7" className={G} />
  </Glyph>
)

/** A pipe T in grey with hydrogen flowing through it as green dashes. */
export const HydrogenGridIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M2 6h20" />
    <path d="M2 12h7" />
    <path d="M15 12h7" />
    <path d="M9 12v9" />
    <path d="M15 12v9" />
    <path d="M4 9h16" className={G} strokeDasharray="2.4 2.4" />
    <path d="M12 13v7" className={G} strokeDasharray="2.4 2.4" />
  </Glyph>
)

/** Two houses in grey on a red heat loop. */
export const MunicipalHeatIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M2 13V8l4-4 4 4v5" />
    <path d="M14 13V8l4-4 4 4v5" />
    <path d="M6 13v4h12v-4" className={R} />
    <circle cx="12" cy="19.5" r="2" className="fill-chart-4" stroke="none" />
  </Glyph>
)

/** A factory in grey with a green leaf at its chimney. */
export const IndustrialDecarbonisationIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M3 21V10l5 3.5V10l5 3.5V10l5 3.5V21H3z" />
    <path d="M5 10V5h3v2" />
    <path d="M21 3c-3.5 0-6 2-6 5.5 3.5 0 6-2 6-5.5z" className={`${G} fill-chart-1`} fillOpacity={0.25} />
    <path d="M15 8.5 18 5.5" className={G} />
  </Glyph>
)

/** A fuel drop in grey holding a yellow bolt over a blue wave. */
export const EFuelsIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M12 2.5C8.5 7.5 5 10.5 5 15a7 7 0 0 0 14 0c0-4.5-3.5-7.5-7-12.5z" />
    <path d="m12.8 8-2.3 4h3l-2.3 4" className={Y} />
    <path d="M8.5 18c1.2-1 2.3-1 3.5 0s2.3 1 3.5 0" className={B} />
  </Glyph>
)

/** A CO2 cloud in grey, a blue arrow taking it below ground. */
export const CarbonManagementIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M16 11.4h-5.1a4.2 4.2 0 1 1 4.03-5.4h1.07a2.7 2.7 0 1 1 0 5.4z" />
    <path d="M2 17h20" />
    <path d="M12 13v8" className={B} />
    <path d="m9 18 3 3 3-3" className={B} />
  </Glyph>
)

/** A car in grey with a yellow bolt on it. */
export const TransportElectrificationIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M3 17v-5l2.5-5.5H15l3 5.5h2a2 2 0 0 1 2 2V17" />
    <circle cx="7" cy="17.5" r="2" />
    <circle cx="17" cy="17.5" r="2" />
    <path d="M12.5 8 10 12.5h4L11.5 17" className={Y} strokeWidth={2.2} />
  </Glyph>
)

/** A shield in grey with a green plug inside. */
export const SecurityOfSupplyIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M12 22s8-3.5 8-10V5l-8-3-8 3v7c0 6.5 8 10 8 10z" />
    <path d="M9.5 8.5v2.5" className={G} />
    <path d="M14.5 8.5v2.5" className={G} />
    <path d="M8.5 11h7v1.5a3.5 3.5 0 0 1-7 0z" className={G} />
    <path d="M12 16v2" className={G} />
  </Glyph>
)

/** Links in grey between three nodes filled green, blue and yellow. */
export const ImportNetworkIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3" />
    <path d="M12 12V8" />
    <rect x="9" y="2" width="6" height="6" rx="1" className={`${G} fill-chart-1`} />
    <rect x="2" y="16" width="6" height="6" rx="1" className={`${B} fill-chart-2`} />
    <rect x="16" y="16" width="6" height="6" rx="1" className={`${Y} fill-chart-3`} />
  </Glyph>
)

/** A dashed square in grey around the PyPSA triangle: green, with red, blue and yellow corners. */
export const PlaygroundIcon: StudyTypeIcon = (props) => (
  <Glyph {...props}>
    <path d="M5 3a2 2 0 0 0-2 2" />
    <path d="M19 3a2 2 0 0 1 2 2" />
    <path d="M21 19a2 2 0 0 1-2 2" />
    <path d="M5 21a2 2 0 0 1-2-2" />
    <path d="M9 3h1" />
    <path d="M9 21h1" />
    <path d="M14 3h1" />
    <path d="M14 21h1" />
    <path d="M3 9v1" />
    <path d="M21 9v1" />
    <path d="M3 14v1" />
    <path d="M21 14v1" />
    <path d="M12 7.5 L16.5 15.5 L7.5 15.5 Z" className={G} />
    <circle cx="12" cy="7.5" r="1.3" className="fill-chart-4" stroke="none" />
    <circle cx="16.5" cy="15.5" r="1.3" className="fill-chart-2" stroke="none" />
    <circle cx="7.5" cy="15.5" r="1.3" className="fill-chart-3" stroke="none" />
  </Glyph>
)
