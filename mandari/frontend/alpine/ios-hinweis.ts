/**
 * Hinweis „Zum Home-Bildschirm hinzufügen“ für Safari auf iPhone und iPad (templates/pwa/ios_install_hint.html).
 * Vorher Inline-Skript mit globaler Funktion; der CSP-Build von Alpine findet nur per `Alpine.data` registrierte
 * Komponenten (Issue #172).
 */

import { defineComponent } from '../js/alpine/component'
import { gemerktLesen, gemerktSchreiben } from '../js/alpine/csp-helfer'

const AUSGEBLENDET = 'iosInstallHintDismissed'

/** Safari auf iOS/iPadOS (iPadOS meldet sich als Macintosh mit Touch), nicht schon als App gestartet? */
export function iosSafariImBrowser(ua: string, touchPunkte: number, eigenstaendig: boolean): boolean {
  const ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && touchPunkte > 1)
  const safari = /Safari/.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS|Chrome/.test(ua)
  return ios && safari && !eigenstaendig
}

export const iosInstallHint = defineComponent(() => ({
  show: false,

  init() {
    if (gemerktLesen(AUSGEBLENDET)) return
    const eigenstaendig =
      window.matchMedia('(display-mode: standalone)').matches ||
      (window.navigator as Navigator & { standalone?: boolean }).standalone === true
    this.show = iosSafariImBrowser(navigator.userAgent, navigator.maxTouchPoints, eigenstaendig)
  },

  dismiss() {
    this.show = false
    gemerktSchreiben(AUSGEBLENDET, '1')
  },
}))
