import { createElementObject, createLayerComponent, extendContext } from '@react-leaflet/core'
import type { Layer, LayerGroup } from 'leaflet'
import type { PropsWithChildren } from 'react'
import { MarkerClusterGroup as LeafletMarkerClusterGroup } from 'leaflet.markercluster'
import { clusterPinIcon } from '../mapIcons'

interface ClusterLike {
  getChildCount(): number
}

type Props = PropsWithChildren<Record<string, unknown> & { iconCreateFunction?: (cluster: ClusterLike) => unknown }>

/**
 * Groups nearby child `<Marker>` pins into a single cluster badge that splits
 * apart on zoom/click (leaflet.markercluster) - keeps OverviewMap.tsx's
 * all-AirTags-and-devices view readable as more objects get tracked, instead
 * of every pin fully overlapping once several sit close together. A thin
 * `@react-leaflet/core` wrapper (same pattern react-leaflet's own LayerGroup
 * uses internally) rather than a community React cluster package, since none
 * of those yet support react-leaflet v5/React 19 - this keeps ordinary
 * `<Marker>`/`<Popup>` JSX working unchanged as children.
 *
 * Cluster badges default to `clusterPinIcon` (matches the app's own pin
 * styling, see mapIcons.ts) instead of leaflet.markercluster's stock grey/
 * yellow/orange circles - `MarkerCluster.Default.css`, which only supplies
 * those, is deliberately not imported. leaflet.markercluster v2 also dropped
 * `MarkerCluster.css` (animations use the Web Animations API), so no plugin
 * CSS is imported here. Callers can still override via `iconCreateFunction`.
 *
 * leaflet.markercluster v2 ships TS types targeting Leaflet 2.0; this project
 * is on Leaflet 1.9/@types/leaflet, so we keep the wrapper's public surface
 * narrow and cast the runtime instance to a Leaflet Layer for react-leaflet.
 */
export const MarkerClusterGroup = createLayerComponent<Layer, Props>(
  ({ children: _children, ...options }, context) => {
    const group = new LeafletMarkerClusterGroup({
      iconCreateFunction: (cluster: ClusterLike) => clusterPinIcon(cluster.getChildCount()),
      ...options,
    } as unknown as ConstructorParameters<typeof LeafletMarkerClusterGroup>[0])
    return createElementObject(
      group as unknown as Layer,
      extendContext(context, { layerContainer: group as unknown as LayerGroup }),
    )
  },
)
