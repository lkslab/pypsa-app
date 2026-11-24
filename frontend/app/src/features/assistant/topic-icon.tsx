import { GenericTopicIcon, Glyph, type TopicIcon } from "./topic-icons"

const ICONS: Record<string, TopicIcon> = {
  // balance scale weighing cost against benefit
  "asset-cost-benefit": (p) => (
    <Glyph {...p}>
      <path d="M3 20h18M12 4v16M7 4h10" />
      <path d="M7 4l-3 7h6zM17 4l-3 7h6z" className="stroke-chart-1" />
    </Glyph>
  ),
  // growing capacity bars
  "capacity-expansion": (p) => (
    <Glyph {...p}>
      <path d="M4 20h16M6 20v-4M11 20v-8" />
      <path d="M16 20V8M14 11l2-3 2 3" className="stroke-chart-1" />
    </Glyph>
  ),
  // cloud with a down-arrow capturing CO2
  "carbon-management": (p) => (
    <Glyph {...p}>
      <path d="M7 15a4 4 0 0 1-.5-7.9A5.5 5.5 0 0 1 17 8a3.5 3.5 0 0 1 0 7" />
      <path d="M12 12v8m-3-3 3 3 3-3" className="stroke-chart-2" />
    </Glyph>
  ),
  // plug with a leaf-green tick
  "clean-procurement": (p) => (
    <Glyph {...p}>
      <path d="M9 3v4M15 3v4M7 7h10v4a5 5 0 0 1-10 0z" />
      <path d="M12 16v1.5" />
      <path d="M9.5 19.5l1.5 1.5 3-3" className="stroke-chart-1" />
    </Glyph>
  ),
  // droplet with a molecule bond
  "e-fuels": (p) => (
    <Glyph {...p}>
      <path d="M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z" />
      <path d="M10 15h4" className="stroke-chart-3" />
      <circle cx="9.5" cy="15" r="0.6" className="fill-chart-3 stroke-chart-3" />
      <circle cx="14.5" cy="15" r="0.6" className="fill-chart-3 stroke-chart-3" />
    </Glyph>
  ),
  // pipe run with a valve and H2 mark
  "hydrogen-grid": (p) => (
    <Glyph {...p}>
      <path d="M2 17h5v-5h10v5h5M7 12V8M17 12V8M5 8h4M15 8h4" />
      <path d="M10 4v4M14 4v4M10 6h4" className="stroke-chart-2" />
    </Glyph>
  ),
  // factory with chimney
  "industrial-decarbonisation": (p) => (
    <Glyph {...p}>
      <path d="M3 21V11l6 3v-3l6 3V6h4v15z" />
      <path d="M17 3c1-1 2 0 1.5 1" className="stroke-chart-1" />
    </Glyph>
  ),
  // map pin with a rising local price
  "locational-electricity-markets": (p) => (
    <Glyph {...p}>
      <path d="M12 21s-6-5.5-6-10a6 6 0 0 1 12 0c0 4.5-6 10-6 10z" />
      <path d="M12 8v6M10 10l2-2 2 2" className="stroke-chart-3" />
    </Glyph>
  ),
  // price curve with a forecast dash
  "marginal-price-prediction": (p) => (
    <Glyph {...p}>
      <path d="M4 4v16h16" />
      <path d="M7 15l3-4 3 3 2-4" />
      <path d="M15 10l4-3" className="stroke-chart-4" strokeDasharray="1.5 2" />
    </Glyph>
  ),
  // house with heat waves
  "municipal-heat": (p) => (
    <Glyph {...p}>
      <path d="M3 11l9-7 9 7M5 10v10h14V10" />
      <path d="M9 17c1-1.5-1-2.5 0-4M13 17c1-1.5-1-2.5 0-4" className="stroke-chart-4" />
    </Glyph>
  ),
  // shield with a bolt
  "security-of-supply": (p) => (
    <Glyph {...p}>
      <path d="M12 3l8 3v6c0 4.5-3.5 8-8 9-4.5-1-8-4.5-8-9V6z" />
      <path d="M13 8l-3 4h4l-3 4" className="stroke-chart-3" />
    </Glyph>
  ),
  // battery with charge level
  "storage-dispatch": (p) => (
    <Glyph {...p}>
      <rect x="3" y="7" width="16" height="10" rx="2" />
      <path d="M21 10v4" />
      <path d="M6.5 10v4M10 10v4" className="stroke-chart-1" />
    </Glyph>
  ),
  // pylon with lines
  "transmission-planning": (p) => (
    <Glyph {...p}>
      <path d="M12 3v18M8 21l4-12 4 12M7 9h10M9 14h6" />
      <path d="M2 6l5 3M22 6l-5 3" className="stroke-chart-2" />
    </Glyph>
  ),
  // electric vehicle with a bolt
  "transport-electrification": (p) => (
    <Glyph {...p}>
      <path d="M3 16v-4l2-4h10l3 4h3v4h-2M8 16h6" />
      <circle cx="6" cy="17" r="2" />
      <circle cx="16" cy="17" r="2" />
      <path d="M11 9l-1.5 2h3L11 13" className="stroke-chart-3" />
    </Glyph>
  ),
}

export function topicIcon(slug: string): TopicIcon {
  return ICONS[slug] ?? GenericTopicIcon
}
