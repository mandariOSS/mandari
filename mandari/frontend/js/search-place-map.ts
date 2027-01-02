/**
 * Karte im Ortsband der Suche (templates/partials/search_ortsband.html, Konzept Insight-Suche P0.8).
 *
 * Liest `#suche-ort-daten` (json_script: Mittelpunkt der erkannten Straße, Umkreis in Metern, Orte der
 * gezeigten Vorgänge) und zeichnet Umkreis, Straße und Vorgänge. Für einen erkannten Stadtteil (Ortsband über
 * Flächen, Issue #940) kommt statt des Umkreises die Fläche (`area`, GeoJSON) mit den Orten darin. Die Seite eines
 * Stadtteils (templates/pages/districts/detail.html, Issue #2030) nennt zu jedem Ort die Vorgänge (`places`): Sie stehen
 * als Links im Popup. Leaflet kommt als Vendor-Skript (`static/vendor/leaflet/`). Nach jedem Austausch der Ergebnisse
 * (HTMX) wird die neue Karte gezeichnet.
 * Ohne JavaScript bleibt die Liste daneben vollständig, der Link führt zur Kartenseite.
 */

import { readJsonScript } from './json-script'
import { kartenAufDeutsch } from './karten-deutsch'
import {
  type LeafletGeoJson,
  type LeafletLayer,
  type LeafletMap,
  type LeafletStatic,
  placeStyle,
  themeColor,
} from './paper-map'

type LatLng = [number, number]

interface SearchPlaceData {
  center: LatLng
  radius: number
  name: string
  points: LatLng[]
  area?: { type: string; coordinates: unknown[] }
  places?: PlaceWithPapers[]
}

interface PlaceWithPapers {
  at: LatLng
  papers: { title: string; url: string }[]
}

/** So viele Vorgänge nennt das Popup eines Orts */
const POPUP_MAX = 5

/** Links Platz für die Zoomknöpfe, damit sie den Anfang der Titel nicht verdecken */
const POPUP_OPTIONS = { maxWidth: 240, autoPanPaddingTopLeft: [52, 8], autoPanPaddingBottomRight: [8, 8] }

type LeafletWithCircle = LeafletStatic & {
  circle(latlng: LatLng, options: Record<string, unknown>): LeafletLayer
}

export function initSearchPlaceMap(): void {
  const element = document.getElementById('suche-ortskarte')
  const leaflet = (window as unknown as { L?: LeafletWithCircle }).L
  const data = readJsonScript<SearchPlaceData>('suche-ort-daten')
  if (!element || !leaflet || !data || element.dataset.gezeichnet) return
  element.dataset.gezeichnet = 'ja'

  kartenAufDeutsch(leaflet)
  const map: LeafletMap = leaflet.map(element, {
    zoomControl: true,
    attributionControl: true,
    scrollWheelZoom: false,
  })
  const tileUrl = (element.dataset.tileUrl ?? '').replace('/0/0/0', '/{z}/{x}/{y}')
  leaflet
    .tileLayer(tileUrl, {
      attribution: '&copy; <a href="https://openstreetmap.org/copyright">OpenStreetMap</a>',
      maxZoom: 18,
    })
    .addTo(map)

  if (data.area) {
    drawArea(leaflet, map, data, data.area)
    return
  }

  const umkreis = leaflet.circle(data.center, {
    radius: data.radius,
    color: themeColor(700),
    weight: 2,
    dashArray: '6 6',
    fill: false,
  })
  umkreis.addTo(map)
  for (const punkt of data.points) {
    leaflet.circleMarker(punkt, { ...placeStyle(), radius: 5, weight: 2 }).addTo(map)
  }
  leaflet.circleMarker(data.center, { ...placeStyle(), radius: 8, fillColor: themeColor(800) }).addTo(map)
  // Ausschnitt aus dem Umkreis berechnen; getBounds() des Kreises braucht eine schon gesetzte Ansicht
  const [lat, lon] = data.center
  const dLat = data.radius / 111_320
  const dLon = data.radius / (111_320 * Math.max(Math.cos((lat * Math.PI) / 180), 0.01))
  map.fitBounds(
    leaflet.latLngBounds([
      [lat - dLat, lon - dLon],
      [lat + dLat, lon + dLon],
    ]),
    { padding: [12, 12] },
  )
}

/** Stadtteil: erst den Ausschnitt aus der Fläche setzen, dann die Ebenen hinzufügen (Leaflet wirft sonst). */
function drawArea(
  leaflet: LeafletWithCircle,
  map: LeafletMap,
  data: SearchPlaceData,
  area: NonNullable<SearchPlaceData['area']>,
): void {
  const flaeche: LeafletGeoJson = leaflet.geoJSON(area, {
    style: { color: themeColor(700), weight: 2, fillOpacity: 0.12 },
  })
  const bounds = flaeche.getBounds()
  if (!bounds.isValid()) return
  map.fitBounds(bounds, { padding: [12, 12] })
  flaeche.addTo(map)
  for (const punkt of data.points) {
    leaflet.circleMarker(punkt, { ...placeStyle(), radius: 5, weight: 2 }).addTo(map)
  }
  for (const ort of data.places ?? []) {
    const punkt = leaflet.circleMarker(ort.at, { ...placeStyle(), radius: 6, weight: 2 })
    punkt.bindPopup(papersPopup(ort.papers), POPUP_OPTIONS)
    punkt.addTo(map)
  }
}

/** Vorgänge eines Orts als Links; Titel nur als Text, Ziele nur im Bürgerportal */
function papersPopup(papers: PlaceWithPapers['papers']): HTMLElement {
  const liste = document.createElement('ul')
  liste.className = 'space-y-2'
  for (const paper of papers.slice(0, POPUP_MAX)) {
    const zeile = document.createElement('li')
    if (paper.url.startsWith('/insight/')) {
      const link = document.createElement('a')
      link.href = paper.url
      link.textContent = paper.title
      zeile.append(link)
    } else {
      zeile.textContent = paper.title
    }
    liste.append(zeile)
  }
  if (papers.length > POPUP_MAX) {
    const rest = document.createElement('li')
    rest.textContent = `und ${papers.length - POPUP_MAX} weitere`
    liste.append(rest)
  }
  return liste
}

document.addEventListener('htmx:afterSettle', () => {
  try {
    initSearchPlaceMap()
  } catch (error) {
    // Die Karte ist Beiwerk: Liste und Link zur Kartenseite bleiben nutzbar
    console.warn('Karte im Ortsband nicht gezeichnet', error)
  }
})
