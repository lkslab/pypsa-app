# Maps

Three surfaces draw a map: the network tab's Map section, the project's Map tab and the "Open on
map" dialog. They share one look, one hover card style and one basemap pick. The figures that go on the map are
charts: see [charts.md](charts.md).

## The network's Map section

The Map section of a network tab draws the network's buses and branches on the basemap. A toolbar
above the map picks the carrier and edits the encoding: size, bus and branch colour and colormaps,
per-carrier pies, a +/- split, flow arrows and the glyph scale.

The pill at the bottom centre holds the tools:

- **Pan** and **Lasso select** switch the drag mode. Lasso picks the buses it encloses.
- **Search buses** finds a bus by name and flies to it, selecting it.
- **Layers** toggles each branch layer (component and carrier), the real line paths where the
  network has line geometry, and the basemap.
- **Fit to network** frames the whole network.

Hovering a bus shows its per-carrier breakdown; hovering an edge shows its endpoints and value.
Clicking a bus or branch opens the inspector at the right: one bus, one branch, or the list of a
multi-bus selection, with a "Show in tables" jump. Escape or the close button clears the selection.

The time strip docks under the map and picks one bucket of the snapshot axis at a time. It offers
the resolutions the axis supports (All, Month, Week, Day, Snapshot) and a play button that steps
through the buckets.

The carrier, encoding, time bucket, camera and hidden layers live in the tab's URL, so a copied
link restores the view. The picked buses and branch do not.

## The project Map tab

The Map tab stacks input layers, grids and geometries, over the basemap. It starts empty.

### Add to map

"Add to map" sits on the pill of a grid, geometry or capacity-map figure in a chat message, on a run's Inputs
board and on a report chart. It places the figure on the project's map; pressed again it takes the
figure off. The first add opens the Map tab in the background. Only project editors can add or
remove layers; for viewers the button is disabled.

### The layer panel

The panel lists the layers top-first. Each row has:

- an eye to hide or show the layer;
- the title over the figure's file name, which collapses the row;
- an opacity slider;
- the legend, or a state line while the file is not ready yet (the tab polls until it is);
- where the figure came from.

Editors also get a grip to reorder (drag, or the arrow keys on the focused grip) and a remove
button. The pill's **Fit** frames the layers, and its Layers button reopens the panel once closed.

Hovering the map shows one block per layer under the cursor, each headed by its title and file.

On a narrow frame the panel is a sheet instead: it starts closed and opens from the pill's Layers
button.

### URL state

The tab keeps its state in the URL, so shared links stay valid:

| Field | Holds |
| --- | --- |
| `cam` | the camera |
| `off` | the hidden layers |
| `alpha` | per-layer opacity |
| `panel` | whether the panel is open |

## Open on map

"Open on map" on a figure's pill opens a full-size dialog with that one figure over the basemap. It
uses the same palette, hover and panel as the Map tab, but its single layer row is read-only: an
opacity slider and the legend, with no eye, reorder or remove. Its state is not saved and nothing
is added to the project's map.

## Basemap

Every map's basemap menu offers Light, Dark and None. Until you pick, the basemap follows the app
theme. The pick is stored in the browser and is one choice for all three surfaces. The Light and
Dark tiles come from the deployment's configured map styles; where one is not configured the
basemap draws a plain ground.
