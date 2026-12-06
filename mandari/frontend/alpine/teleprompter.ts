/**
 * Teleprompter für Redenotizen (templates/work/meetings/teleprompter.html), vorher Inline-Skript (Issue #172).
 *
 * Markup: `<body x-data="teleprompter">`, der Text in `x-ref="content"`. Leertaste startet und hält an, Pfeil hoch und
 * runter verschieben den Text, Plus und Minus ändern die Schriftgröße (50–200 %), Esc geht zurück. Die Steuerung blendet
 * sich nach drei Sekunden aus und bei Mauskontakt wieder ein.
 */

import { defineComponent } from '../js/alpine/component'

/** Dauer in Sekunden als „m:ss min“. */
export function dauerText(sekunden: number): string {
  const s = Math.max(0, Math.floor(Number(sekunden) || 0))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} min`
}

export const teleprompter = defineComponent(() => ({
  showControls: true,
  isPlaying: false,
  scrollPosition: 0,
  scrollSpeed: 5,
  fontSize: 100,
  containerHeight: window.innerHeight - 200,
  animationFrame: 0,

  init() {
    window.setTimeout(() => {
      this.showControls = false
    }, 3000)

    document.addEventListener('keydown', (event: KeyboardEvent) => {
      if (event.key === ' ' || event.key === 'Spacebar') {
        event.preventDefault()
        this.togglePlay()
      } else if (event.key === 'ArrowUp') {
        event.preventDefault()
        this.scrollPosition += 50
      } else if (event.key === 'ArrowDown') {
        event.preventDefault()
        this.scrollPosition -= 50
      } else if (event.key === '+' || event.key === '=') {
        this.increaseFontSize()
      } else if (event.key === '-') {
        this.decreaseFontSize()
      } else if (event.key === 'Escape') {
        window.history.back()
      }
    })

    window.addEventListener('resize', () => {
      this.containerHeight = window.innerHeight - 200
    })
  },

  togglePlay() {
    this.isPlaying = !this.isPlaying
    if (this.isPlaying) {
      this.startScrolling()
    } else {
      this.stopScrolling()
    }
  },

  startScrolling() {
    const schritt = () => {
      if (!this.isPlaying) return
      // Der Regler liefert über x-model eine Zeichenkette
      this.scrollPosition -= Number(this.scrollSpeed) / 10
      this.animationFrame = requestAnimationFrame(schritt)
    }
    this.animationFrame = requestAnimationFrame(schritt)
  },

  stopScrolling() {
    if (this.animationFrame) cancelAnimationFrame(this.animationFrame)
  },

  increaseFontSize() {
    this.fontSize = Math.min(200, this.fontSize + 10)
  },

  decreaseFontSize() {
    this.fontSize = Math.max(50, this.fontSize - 10)
  },

  dauerText(sekunden: number): string {
    return dauerText(sekunden)
  },
}))
