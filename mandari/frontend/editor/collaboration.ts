/**
 * Real-time collaboration module for the Mandari Document Editor.
 *
 * Uses Yjs for CRDT-based conflict-free editing with a custom WebSocket
 * transport that communicates with the Django Channels consumer.
 */

import Collaboration from '@tiptap/extension-collaboration'
import CollaborationCaret from '@tiptap/extension-collaboration-caret'
import * as decoding from 'lib0/decoding'
import * as encoding from 'lib0/encoding'
import { IndexeddbPersistence } from 'y-indexeddb'
import * as awarenessProtocol from 'y-protocols/awareness'
import * as syncProtocol from 'y-protocols/sync'
import * as Y from 'yjs'

export interface CollabOptions {
  /** WebSocket URL, e.g. ws://localhost:8000/ws/documents/<id>/ */
  wsUrl: string
  /** Document ID for IndexedDB persistence */
  documentId?: string
  /** Current user info */
  user: {
    name: string
    color: string
    /** Eindeutige Kennung der Person: Namen können doppelt vorkommen */
    id?: string
  }
  /** Called when presence list changes */
  onPresenceChange?: (users: CollabUser[]) => void
  /** Called on connection status change */
  onStatusChange?: (status: CollabStatus) => void
  /**
   * Called when the server sends the initial Yjs state.
   * `hasState` is true if the server had a saved Yjs state, false if empty.
   * The editor should only seed from HTML content when hasState is false.
   */
  onInitialState?: (hasState: boolean) => void
  /**
   * Returns the current editor HTML. When provided, the HTML is sent along
   * with each yjs_save so the server can keep content_encrypted current and
   * create throttled revisions.
   */
  getHtml?: () => string
  /**
   * Called when the server requests a document reload (e.g. after a revision
   * restore). Default behavior: window.location.reload(). `reason` is set when
   * access was downgraded or revoked (#582), or when the session of the connection
   * ended and the one new attempt failed (`session_ended`).
   */
  onReloadRequired?: (reason?: ReloadReason) => void
  /**
   * Called after the server persisted a yjs_save (content_hash of the stored
   * HTML). The editor keeps it as the base for conflict detection when it
   * later saves via POST without a connection (#184). ``marke``: was ``sicherungsMarke`` beim Senden dieser
   * Sicherung lieferte (#1018).
   */
  onPersisted?: (contentHash: string, marke?: number) => void
  /**
   * Beim Senden einer Sicherung (yjs_save): Kennzeichen des Stands, den sie enthält, etwa der Änderungszähler des
   * Editors. Die Bestätigung gibt es an ``onPersisted`` zurück. So gelten Eingaben, die zwischen Senden und
   * Bestätigung dazukommen, nicht als gesichert (#1018).
   */
  sicherungsMarke?: () => number
  /**
   * Darf jetzt gesichert werden? Vor dem Anfangsstand enthält das Dokument nur, was bisher geladen ist (oft nichts):
   * Eine Sicherung ersetzte dann den gespeicherten Stand. ``flush()`` meldet bis dahin „nichts zu sichern“ (#1018).
   * Ohne Angabe immer.
   */
  sicherungBereit?: () => boolean
  /**
   * Jede JSON-Nachricht des Servers, bevor der Provider sie auswertet (eigene Nachrichtentypen, etwa Anwesenheit
   * und Neuaufbau bei den Live-Notizen der Fraktionssitzung, Issue #874).
   */
  onJsonMessage?: (msg: any) => void
  /**
   * Selbst speichern (alle 10 s, beim Verbergen, Verlassen und Zerstören). false: nur über flush() – für Editoren,
   * die erst nach dem ersten Stand speichern dürfen (Live-Notizen). Standard: true.
   */
  autoSave?: boolean
  /**
   * Eine Nachricht ist größer, als der Server annimmt (``MAX_NACHRICHT_BYTES``): Sie bleibt ungesendet, der Stand ist
   * nicht gesichert. Gesendet schlösse der Server die Verbindung, der Provider verbände neu und sendete sie wieder.
   */
  onZuGross?: (bytes: number) => void
  /** Obergrenze je Nachricht in Bytes (UTF-8); Standard ``MAX_NACHRICHT_BYTES`` */
  maxNachrichtBytes?: number
}

/**
 * Grund einer Reload-Aufforderung: Zugriff herabgestuft bzw. entzogen (#582); ohne Grund = neuer Stand.
 * `session_ended` meldet der Provider selbst: Die Sitzung der Verbindung gilt nicht mehr, und auch der eine neue
 * Versuch kam nicht zustande (abgemeldet, Sitzung beendet, Passwort an anderer Stelle neu gesetzt).
 */
export type ReloadReason = 'access_changed' | 'access_revoked' | 'session_ended'

export interface CollabUser {
  name: string
  color: string
  clientId?: number
  /** Kennung der Person (`user.id` ihres Editors) */
  id?: string
}

export interface CollabResult {
  /** Yjs document instance */
  ydoc: Y.Doc
  /** TipTap extensions to add to the editor */
  extensions: any[]
  /** Awareness protocol instance */
  awareness: awarenessProtocol.Awareness
  /** Undo manager for collaborative history */
  undoManager: Y.UndoManager
  /** Destroy collaboration (call on editor destroy) */
  destroy: () => void
  /**
   * Stand sofort speichern und auf die Bestätigung des Servers warten (yjs_saved). false ohne Verbindung oder
   * nach Zeitablauf. Für Schritte, die danach den gespeicherten Text lesen (z. B. Einreichen bei der Verwaltung).
   */
  flush: (timeoutMs?: number) => Promise<boolean>
  /**
   * Wie ``flush``, mit dem Grund: ``gesichert`` (bestätigt), ``zu_gross`` (dieser Stand ist größer, als der Server
   * annimmt, und blieb ungesendet) oder ``offen`` (ohne Verbindung oder ohne Bestätigung in der Zeit).
   */
  flushErgebnis: (timeoutMs?: number) => Promise<FlushErgebnis>
  /** Stammt eine Yjs-Änderung (origin des update-Ereignisses) von anderen, also über den WebSocket? */
  isRemoteOrigin: (origin: unknown) => boolean
}

/**
 * Größte Nachricht, die der Server annimmt: Daphne ``--websocket-max-message-size`` in docker-entrypoint.sh (ohne
 * Angabe 1 MB). Eine Sicherung enthält den ganzen Yjs-Stand und das HTML, mit eingebetteten Bildern also gut das
 * Doppelte ihrer Größe.
 */
export const MAX_NACHRICHT_BYTES = 16 * 1024 * 1024

/** Ergebnis einer Sicherung, siehe ``CollabResult.flushErgebnis`` */
export type FlushErgebnis = 'gesichert' | 'zu_gross' | 'offen'

// Message types matching the Django consumer protocol
const MSG_SYNC = 0
const MSG_AWARENESS = 1

/**
 * Schließcode des Servers: Die Sitzung, über die die Verbindung aufgebaut wurde, gilt nicht mehr
 * (apps/accounts/websocket.py, CLOSE_SESSION_ENDED). Der Zugriff selbst besteht; nach einer erneuten Anmeldung oder
 * einem Passwortwechsel im eigenen Profil hat der Browser schon ein neues Cookie.
 */
const CLOSE_SESSION_ENDED = 4440
/**
 * Wartezeit vor dem einen neuen Versuch nach CLOSE_SESSION_ENDED. Der Server schließt, sobald das Passwort gespeichert
 * ist; die Antwort mit dem neuen Cookie ist dann noch unterwegs.
 */
const SESSION_RETRY_MS = 2000

/**
 * Custom WebSocket provider for Django Channels + Yjs.
 *
 * Instead of using y-websocket's built-in provider (which expects a
 * y-websocket compatible server), this sends binary Yjs sync messages
 * encoded as base64 JSON to the Django consumer.
 */
export type CollabStatus = 'connecting' | 'connected' | 'disconnected'

class DjangoYjsProvider {
  private ws: WebSocket | null = null
  private ydoc: Y.Doc
  private awareness: awarenessProtocol.Awareness
  private wsUrl: string
  private connected = false
  private reconnectTimer: any = null
  private reconnectAttempts = 0
  private saveTimer: any = null
  private destroyed = false
  /** Nach einer Reload-Aufforderung des Servers ist unser Stand veraltet: nichts mehr persistieren (#184). */
  private reloadRequested = false
  /** Der laufende Verbindungsaufbau ist der eine neue Versuch nach CLOSE_SESSION_ENDED. */
  private sessionRetry = false
  private initialStateReceived = false
  private onStatusChange?: (status: CollabStatus) => void
  private onInitialState?: (hasState: boolean) => void
  private getHtml?: () => string
  private onReloadRequired?: (reason?: ReloadReason) => void
  private onPersisted?: (contentHash: string, marke?: number) => void
  private sicherungsMarke?: () => number
  private sicherungBereit?: () => boolean
  /**
   * Marken der gesendeten, noch unbestätigten Sicherungen in Sendereihenfolge (#1018). Der Server antwortet je
   * Verbindung der Reihe nach; bleibt eine Antwort aus (Fehler beim Speichern), gilt eine spätere Bestätigung für eine
   * ältere Marke: Dann zählt weniger als gesichert, nie mehr. ``nr`` zählt die gesendeten Sicherungen.
   */
  private offeneSicherungen: Array<{ nr: number; marke?: number }> = []
  private sendeNr = 0
  private onJsonMessage?: (msg: any) => void
  private autoSave = true
  private _beforeUnloadHandler: (() => void) | null = null
  /**
   * Wartende auf die Bestätigung ihrer Sicherung (flush), mit deren Nummer: Eine späte Bestätigung einer älteren
   * Sicherung (nach Zeitablauf) beendet keinen späteren flush, dessen Stand noch nicht bestätigt ist.
   */
  private persistWaiters: Array<{ nr: number; fertig: (ergebnis: FlushErgebnis) => void }> = []
  private _visibilityHandler: (() => void) | null = null
  private onZuGross?: (bytes: number) => void
  private maxNachricht = MAX_NACHRICHT_BYTES

  constructor(
    wsUrl: string,
    ydoc: Y.Doc,
    awareness: awarenessProtocol.Awareness,
    onStatusChange?: (status: CollabStatus) => void,
    onInitialState?: (hasState: boolean) => void,
    getHtml?: () => string,
    onReloadRequired?: (reason?: ReloadReason) => void,
    onPersisted?: (contentHash: string, marke?: number) => void,
    onJsonMessage?: (msg: any) => void,
    autoSave = true,
    sicherungsMarke?: () => number,
    sicherungBereit?: () => boolean,
    onZuGross?: (bytes: number) => void,
    maxNachrichtBytes?: number,
  ) {
    this.wsUrl = wsUrl
    this.ydoc = ydoc
    this.awareness = awareness
    this.onStatusChange = onStatusChange
    this.onInitialState = onInitialState
    this.getHtml = getHtml
    this.onReloadRequired = onReloadRequired
    this.onPersisted = onPersisted
    this.sicherungsMarke = sicherungsMarke
    this.sicherungBereit = sicherungBereit
    this.onJsonMessage = onJsonMessage
    this.autoSave = autoSave
    this.onZuGross = onZuGross
    if (maxNachrichtBytes) this.maxNachricht = maxNachrichtBytes

    // Listen to Yjs document updates
    this.ydoc.on('update', this._onDocUpdate)

    // Listen to awareness updates
    this.awareness.on('update', this._onAwarenessUpdate)

    if (this.autoSave) {
      // Periodically save full Yjs state to server (every 10s)
      this.saveTimer = setInterval(() => this._saveFullState(), 10000)

      // Save aggressively when browser/tab lifecycle changes.
      this._beforeUnloadHandler = () => this._saveFullState()
      this._visibilityHandler = () => {
        if (document.visibilityState === 'hidden') {
          this._saveFullState()
        }
      }
      window.addEventListener('beforeunload', this._beforeUnloadHandler)
      document.addEventListener('visibilitychange', this._visibilityHandler)
    }

    this.connect()
  }

  connect() {
    if (this.destroyed) return
    this.onStatusChange?.('connecting')

    try {
      this.ws = new WebSocket(this.wsUrl)
      this.ws.binaryType = 'arraybuffer'

      this.ws.onopen = () => {
        this.connected = true
        this.reconnectAttempts = 0
        // Der Server nimmt eine Verbindung nur mit gültiger Sitzung an: Der neue Versuch ist gelungen
        this.sessionRetry = false
        this.onStatusChange?.('connected')

        // Send initial sync step 1
        const encoder = encoding.createEncoder()
        encoding.writeVarUint(encoder, MSG_SYNC)
        syncProtocol.writeSyncStep1(encoder, this.ydoc)
        this._sendBinary(encoding.toUint8Array(encoder))

        // Send awareness state
        const awarenessUpdate = awarenessProtocol.encodeAwarenessUpdate(this.awareness, [this.ydoc.clientID])
        const aEncoder = encoding.createEncoder()
        encoding.writeVarUint(aEncoder, MSG_AWARENESS)
        encoding.writeVarUint8Array(aEncoder, awarenessUpdate)
        this._sendBinary(encoding.toUint8Array(aEncoder))
      }

      this.ws.onmessage = (event) => {
        // Nach destroy() nichts mehr melden: Ein neuer Editor hat übernommen (Issue #1166)
        if (this.destroyed) return
        if (typeof event.data === 'string') {
          // JSON message from Django consumer
          this._handleJsonMessage(JSON.parse(event.data))
        } else {
          // Binary message (Yjs protocol)
          this._handleBinaryMessage(new Uint8Array(event.data))
        }
      }

      this.ws.onclose = (event) => {
        this.connected = false
        // Bestätigungen kommen nur über die Verbindung, auf der gesendet wurde
        this.offeneSicherungen = []
        // Das Schließen nach destroy() ist kein Verbindungsabbruch: Sonst wiche der neu aufgebaute Editor sofort auf
        // das Formular aus (Notizen der Fraktionssitzung, Issue #1166)
        if (this.destroyed) return
        this.onStatusChange?.('disconnected')
        if (this.sessionRetry) {
          // Auch mit dem aktuellen Cookie keine Verbindung: Die Anmeldung gilt nicht mehr
          this._sessionEnded()
          return
        }
        if (event.code === CLOSE_SESSION_ENDED) {
          // Genau ein neuer Versuch, mit dem Cookie, das der Browser dann hat
          this.sessionRetry = true
          if (this.reconnectTimer) clearTimeout(this.reconnectTimer)
          this.reconnectTimer = setTimeout(() => this.connect(), SESSION_RETRY_MS)
          return
        }
        this._scheduleReconnect()
      }

      this.ws.onerror = () => {
        // onclose will also fire
      }
    } catch (e) {
      this.onStatusChange?.('disconnected')
      if (this.sessionRetry) this._sessionEnded()
      else this._scheduleReconnect()
    }
  }

  /** Die Sitzung gilt nicht mehr und der neue Versuch ist gescheitert: nichts mehr sichern, die Seite lädt neu. */
  private _sessionEnded() {
    if (this.reloadRequested) return
    this.reloadRequested = true
    if (this.saveTimer) clearInterval(this.saveTimer)
    if (this.onReloadRequired) this.onReloadRequired('session_ended')
    else window.location.reload()
  }

  private _handleJsonMessage(msg: any) {
    this.onJsonMessage?.(msg)
    if (msg.type === 'yjs_sync' && msg.data) {
      // Received Yjs sync data as base64
      const data = this._b64ToUint8(msg.data)
      this._handleBinaryMessage(data)
    } else if (msg.type === 'awareness' && msg.data) {
      try {
        const data = this._b64ToUint8(msg.data)
        awarenessProtocol.applyAwarenessUpdate(this.awareness, data, this)
      } catch (e) {
        console.warn('Failed to apply awareness update:', e)
      }
    } else if (msg.type === 'yjs_state') {
      // Initial state from server. data is base64 string or null.
      if (!this.initialStateReceived) {
        this.initialStateReceived = true
        if (msg.data) {
          try {
            const state = this._b64ToUint8(msg.data)
            Y.applyUpdate(this.ydoc, state)
            this.onInitialState?.(true)
          } catch (e) {
            console.warn('Failed to apply Yjs state from server, starting fresh:', e)
            this.onInitialState?.(false)
          }
        } else {
          // Server has no saved state — client should seed from HTML
          this.onInitialState?.(false)
        }
      }
    } else if (msg.type === 'yjs_saved' && typeof msg.content_hash === 'string') {
      // Server persisted our yjs_save; remember the fingerprint of the stored HTML (#184).
      const bestaetigt = this.offeneSicherungen.shift()
      this.onPersisted?.(msg.content_hash, bestaetigt?.marke)
      // Gesichert ist der Stand dieser Sicherung und der davor gesendeten, nicht der späteren
      if (bestaetigt) this._wartendeMelden(bestaetigt.nr, 'gesichert')
    } else if (msg.type === 'yjs_save_rejected') {
      // Antwort auf eine Sicherung, die der Server verworfen hat: Ihre Marke ist erledigt, gesichert ist nichts (#1018)
      const verworfen = this.offeneSicherungen.shift()
      if (verworfen) this._wartendeMelden(verworfen.nr, 'offen')
    } else if (msg.type === 'reload') {
      // Server requests a full document reload (e.g. after revision restore or a POST
      // save by someone without connection). Our Yjs state is now stale: a late yjs_save
      // (tab hidden, beforeunload, destroy) must not overwrite the stored content (#184).
      // After access was downgraded or revoked the server sends a reason (#582). Only the first
      // request counts – the page is reloading anyway.
      if (this.reloadRequested) return
      this.reloadRequested = true
      if (this.saveTimer) clearInterval(this.saveTimer)
      if (this.onReloadRequired) {
        this.onReloadRequired(
          msg.reason === 'access_changed' || msg.reason === 'access_revoked' ? msg.reason : undefined,
        )
      } else {
        window.location.reload()
      }
    }
  }

  private _handleBinaryMessage(data: Uint8Array) {
    try {
      const decoder = decoding.createDecoder(data)
      const msgType = decoding.readVarUint(decoder)

      if (msgType === MSG_SYNC) {
        const encoder = encoding.createEncoder()
        encoding.writeVarUint(encoder, MSG_SYNC)
        syncProtocol.readSyncMessage(decoder, encoder, this.ydoc, this)
        if (encoding.length(encoder) > 1) {
          this._sendBinary(encoding.toUint8Array(encoder))
        }
      } else if (msgType === MSG_AWARENESS) {
        const update = decoding.readVarUint8Array(decoder)
        awarenessProtocol.applyAwarenessUpdate(this.awareness, update, this)
      }
    } catch (e) {
      console.warn('Failed to handle binary message:', e)
    }
  }

  private _onDocUpdate = (update: Uint8Array, origin: any) => {
    if (origin === this) return // Don't echo our own updates
    const encoder = encoding.createEncoder()
    encoding.writeVarUint(encoder, MSG_SYNC)
    syncProtocol.writeUpdate(encoder, update)
    this._sendBinary(encoding.toUint8Array(encoder))
  }

  private _onAwarenessUpdate = (
    { added, updated, removed }: { added: number[]; updated: number[]; removed: number[] },
    origin: any,
  ) => {
    if (origin === this) return
    const changedClients = added.concat(updated).concat(removed)
    const update = awarenessProtocol.encodeAwarenessUpdate(this.awareness, changedClients)
    const encoder = encoding.createEncoder()
    encoding.writeVarUint(encoder, MSG_AWARENESS)
    encoding.writeVarUint8Array(encoder, update)
    this._sendBinary(encoding.toUint8Array(encoder))
  }

  private _sendBinary(data: Uint8Array) {
    if (this.ws && this.connected && this.ws.readyState === WebSocket.OPEN) {
      // Send as base64 JSON (Django consumer expects JSON)
      this._senden(
        JSON.stringify({
          type: 'yjs_sync',
          data: this._uint8ToB64(data),
        }),
      )
    }
  }

  /**
   * Nachricht senden, wenn der Server sie annimmt. Eine größere schlösse die Verbindung; nach dem Neuverbinden käme
   * sie wieder, gesichert wäre nie etwas. Sie bleibt deshalb ungesendet, und ``onZuGross`` meldet es.
   */
  private _senden(text: string): boolean {
    if (!this.ws) return false
    // UTF-8 hat höchstens drei Bytes je UTF-16-Einheit: genau zählen nur, wenn es knapp werden kann
    if (text.length * 3 > this.maxNachricht) {
      const bytes = new TextEncoder().encode(text).length
      if (bytes > this.maxNachricht) {
        console.warn(`Nachricht zu groß für den Server (${bytes} Bytes), nicht gesendet`)
        this.onZuGross?.(bytes)
        return false
      }
    }
    this.ws.send(text)
    return true
  }

  /** Stand sofort speichern und auf die Bestätigung warten (siehe CollabResult.flush). */
  flush(timeoutMs = 4000): Promise<boolean> {
    return this.flushErgebnis(timeoutMs).then((ergebnis) => ergebnis === 'gesichert')
  }

  /** Wie flush, mit dem Grund (siehe CollabResult.flushErgebnis) */
  flushErgebnis(timeoutMs = 4000): Promise<FlushErgebnis> {
    if (this.reloadRequested || !this.ws || !this.connected || this.ws.readyState !== WebSocket.OPEN) {
      return Promise.resolve('offen')
    }
    // Vor dem Anfangsstand gibt es nichts aus diesem Fenster zu sichern; gespeichert ist der Stand des Servers (#1018)
    if (this.sicherungBereit && !this.sicherungBereit()) return Promise.resolve('gesichert')
    const gesendet = this._saveFullState()
    if (gesendet === 'zu_gross') return Promise.resolve('zu_gross')
    if (gesendet === null) return Promise.resolve('offen')
    return new Promise((resolve) => {
      const warten = {
        nr: gesendet,
        fertig: (ergebnis: FlushErgebnis) => {
          clearTimeout(timer)
          resolve(ergebnis)
        },
      }
      const timer = setTimeout(() => {
        this.persistWaiters = this.persistWaiters.filter((w) => w !== warten)
        resolve('offen')
      }, timeoutMs)
      this.persistWaiters.push(warten)
    })
  }

  /** Wartende, deren Sicherung bis einschließlich Nummer ``bis`` beantwortet ist, erfahren das Ergebnis */
  private _wartendeMelden(bis: number, ergebnis: FlushErgebnis) {
    const fertige = this.persistWaiters.filter((w) => w.nr <= bis)
    this.persistWaiters = this.persistWaiters.filter((w) => w.nr > bis)
    for (const w of fertige) w.fertig(ergebnis)
  }

  /**
   * Send full Yjs state to server for persistence (via yjs_save message). Ergebnis: Nummer der gesendeten Sicherung,
   * ``zu_gross`` (größer, als der Server annimmt, ungesendet) oder null (nichts gesendet).
   */
  private _saveFullState(): number | 'zu_gross' | null {
    if (this.reloadRequested) return null
    // Vor dem Anfangsstand nicht sichern: Das (noch leere) Dokument ersetzte den gespeicherten Stand (#1018)
    if (this.sicherungBereit && !this.sicherungBereit()) return null
    if (!this.ws || !this.connected || this.ws.readyState !== WebSocket.OPEN) return null
    try {
      // Stand dieser Sicherung: Eingaben danach sind erst mit einer späteren Bestätigung gesichert (#1018)
      const marke = this.sicherungsMarke?.()
      const state = Y.encodeStateAsUpdate(this.ydoc)
      const message: { type: string; data: string; html?: string } = {
        type: 'yjs_save',
        data: this._uint8ToB64(state),
      }
      // Aktuelles HTML mitsenden — der Server hält damit content_encrypted
      // aktuell und legt gedrosselt Revisionen an.
      if (this.getHtml) {
        try {
          const html = this.getHtml()
          if (html) message.html = html
        } catch (e) {
          // HTML ist optional — Fehler hier dürfen das Yjs-Save nicht blockieren
        }
      }
      // Nichts gesendet, nichts gesichert: Wer auf diese Sicherung wartet (flush), erfährt es sofort
      if (!this._senden(JSON.stringify(message))) return 'zu_gross'
      this.sendeNr += 1
      this.offeneSicherungen.push({ nr: this.sendeNr, marke })
      return this.sendeNr
    } catch (e) {
      console.warn('Failed to save Yjs state:', e)
      return null
    }
  }

  private _uint8ToB64(arr: Uint8Array): string {
    let binary = ''
    for (let i = 0; i < arr.length; i++) {
      binary += String.fromCharCode(arr[i])
    }
    return btoa(binary)
  }

  private _b64ToUint8(b64: string): Uint8Array {
    const binary = atob(b64)
    const arr = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; i++) {
      arr[i] = binary.charCodeAt(i)
    }
    return arr
  }

  private _scheduleReconnect() {
    if (this.destroyed) return
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer)
    const base = Math.min(30000, 1000 * 2 ** this.reconnectAttempts)
    const jitter = Math.floor(Math.random() * 500)
    const delay = base + jitter
    this.reconnectAttempts += 1
    this.reconnectTimer = setTimeout(() => this.connect(), delay)
  }

  destroy() {
    this.destroyed = true
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer)
    if (this.saveTimer) clearInterval(this.saveTimer)
    if (this._beforeUnloadHandler) {
      window.removeEventListener('beforeunload', this._beforeUnloadHandler)
    }
    if (this._visibilityHandler) {
      document.removeEventListener('visibilitychange', this._visibilityHandler)
    }
    // Save final state before disconnecting
    if (this.autoSave) this._saveFullState()
    this.ydoc.off('update', this._onDocUpdate)
    this.awareness.off('update', this._onAwarenessUpdate)
    awarenessProtocol.removeAwarenessStates(this.awareness, [this.ydoc.clientID], 'destroy')
    if (this.ws) {
      this.ws.close()
      this.ws = null
    }
  }
}

/**
 * Initialize real-time collaboration for a TipTap editor.
 *
 * Returns Yjs extensions that should be added to the TipTap editor config,
 * plus a destroy function for cleanup.
 */
export function initCollaboration(options: CollabOptions): CollabResult {
  const ydoc = new Y.Doc()
  const yXmlFragment = ydoc.getXmlFragment('default')
  const undoManager = new Y.UndoManager(yXmlFragment)
  const awareness = new awarenessProtocol.Awareness(ydoc)

  // IndexedDB persistence — load document from local cache instantly
  let idbProvider: IndexeddbPersistence | null = null
  if (options.documentId) {
    idbProvider = new IndexeddbPersistence(`mandari-doc-${options.documentId}`, ydoc)
  }

  // Set local awareness state (user info for cursor labels)
  awareness.setLocalStateField('user', {
    id: options.user.id,
    name: options.user.name,
    color: options.user.color,
    colorLight: options.user.color + '40',
  })

  // Track presence changes
  if (options.onPresenceChange) {
    const updatePresence = () => {
      const states = awareness.getStates()
      const users: CollabUser[] = []
      states.forEach((state, clientId) => {
        if (state.user) {
          users.push({
            name: state.user.name,
            color: state.user.color,
            clientId,
            id: state.user.id,
          })
        }
      })
      options.onPresenceChange!(users)
    }
    awareness.on('change', updatePresence)
  }

  // Create custom provider
  const provider = new DjangoYjsProvider(
    options.wsUrl,
    ydoc,
    awareness,
    options.onStatusChange,
    options.onInitialState,
    options.getHtml,
    options.onReloadRequired,
    options.onPersisted,
    options.onJsonMessage,
    options.autoSave ?? true,
    options.sicherungsMarke,
    options.sicherungBereit,
    options.onZuGross,
    options.maxNachrichtBytes,
  )

  // Build TipTap extensions
  const extensions = [
    Collaboration.configure({
      document: ydoc,
    }),
    CollaborationCaret.configure({
      provider: { awareness } as any,
      user: {
        id: options.user.id,
        name: options.user.name,
        color: options.user.color,
      },
    }),
  ]

  const destroy = () => {
    provider.destroy()
    if (idbProvider) {
      idbProvider.destroy()
    }
    ydoc.destroy()
  }

  const flush = (timeoutMs?: number) => provider.flush(timeoutMs)
  const flushErgebnis = (timeoutMs?: number) => provider.flushErgebnis(timeoutMs)

  const isRemoteOrigin = (origin: unknown) => origin === provider

  return { ydoc, extensions, awareness, undoManager, destroy, flush, flushErgebnis, isRemoteOrigin }
}
