# Charts

The assistant draws charts, and so can a report, a run's boards and a network's Results tab. Every
chart is one source drawn as one form. You ask for a form in chat, or write it into a report, and
the same chart can be adjusted later in words.

## Forms

Each source offers its own forms. Charts of a network are drawn from its results; charts of a run's
files are drawn from the files in its workdir (see [runs.md](runs.md#input-charts)).

### Networks

- **Statistics**: any statistic over up to eight networks, as bar, stacked bar, line, area,
  duration curve or heatmap. Time, or the first groupby column, is on x and the next dimension is
  the series; more than two dimensions are refused. A chart can be split into small multiples,
  fold the smallest series into one Other, and, on a duration curve, mark thresholds.
- **Compare**: one metric across two to twelve networks, as stacked bars, a delta to the reference,
  dots, lines over time or a scorecard. The first network is the reference unless another is named.
- **Attribute**: a numeric component attribute of one network, as one bar per component, a line
  aggregated over components, or a heatmap of the top components per step.
- **Dispatch**: storage charge, discharge and state of charge, or generator output, of one carrier
  in one network. It needs a time axis.
- **Sankey**: the energy flows of one network, carriers supplying and drawing from each bus
  carrier.
- **Cost treemap**: the system cost of one network, bus carriers outside and carriers inside, sized
  by cost.
- **Capacity map**: the capacity of one network as a pie per bus on a map, sliced by carrier.
  Buses without valid coordinates are not drawn.
- **Conversion graph**: what converts into what in one network, bus carriers as hubs. Structure
  only, no numbers.

### Run files

- **Grid**: a variable of a NetCDF or GeoTIFF file as coloured cells on a map.
- **Geometry**: the features of a GeoJSON or CSV file on a map, as polygons coloured by a value,
  points or lines.
- **Table**: a CSV or NetCDF file as bars, stacked bars, lines, areas or a heatmap, with filters and
  an aggregate for rows that share a key.

## Where charts appear

- **Chat**: the assistant may point at one figure that carries a reply's point.
- **Boards**: a run's Inputs board and a network's Results tab hold charts as figures.
- **Reports**: a chart is a block of the report. The pill's Add to report menu appends a chat or
  board chart to one.

## The pill

Hovering a chart, or selecting it in a report, shows its pill. What it offers depends on the chart
and the surface:

- **Download PNG** and **Download CSV** export the figure and its data table. A sankey, treemap,
  graph or map has no table, so no CSV.
- **Fullscreen** opens the chart large.
- **Open on map** and **Add to map** show on grid, geometry and capacity-map charts. On a
  network's Results tab only Open on map shows. See [maps.md](maps.md).
- **Adjust in chat** opens a small box where you say what to change; the message goes to the
  assistant naming the chart. The boards show it as a button labelled Adjust.
- **Add to report** appends the chart to a report.
- In a report, the pill also has a width control (1/3, 1/2, 2/3 inside a row), **Edit directive**
  and **Delete**.

## What the assistant can change

Ask for a change with Adjust in chat or just in words; the assistant reads the chart back, changes
what you asked and sends the whole chart again. It can set:

- **Colours**: a colour per series, by CSS name, hex, rgb or hsl.
- **Axis range and log**: a lower and upper bound and a logarithmic scale, per axis, including the
  secondary y axis where the chart has one.
- **Order**: categories by value or by name, or the series in a stated order.
- **Legend**: at the bottom, at the right or hidden.
- **Height**: from 240 to 960 pixels.
- **Reference lines**: horizontal or vertical lines at a value, with an optional label, on the
  cartesian forms that allow them.
- **Small tweaks**: anything else the chart library exposes within a fixed allow list is merged
  over the drawn chart. A tweak outside the list is refused by the assistant and ignored in a
  report.

## Maps

Grid, geometry and capacity-map charts also draw on the app's map. The Map tab, its layer panel and
the basemap pick are in [maps.md](maps.md). The inline figure never uses map tiles.
