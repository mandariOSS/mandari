// SPDX-License-Identifier: AGPL-3.0-or-later
// Mandari Service Worker — bewusst konservativ:
//   * HTML/Navigationen: IMMER network-first und NIE in den Cache schreiben
//     (Cache Storage ist unverschlüsselt — keine authentifizierten Inhalte ablegen).
//   * /static/: cache-first (Dateinamen sind inhaltsgehasht, also immutable).
//   * Offline: vorgecachte Fallback-Seite nur für Navigationsanfragen.
// Versionierung: Die Konfiguration setzt der Django-View ein (mandari/pwa.py ersetzt die markierte
// SW_CONFIG-Zeile durch JSON: Build/Release-Kennung, Offline-URL, Kern-Assets, Symbole der Push-Mitteilungen).
// Die Datei ist reines JavaScript ohne Template-Syntax, damit Linter und CodeQL sie prüfen.
// Neue Version übernimmt beim nächsten Laden (skipWaiting + clients.claim).

const SW_CONFIG = { cacheVersion: 'dev', offlineUrl: '/offline/', precache: [], symbol: '', zeichen: '' }; // __SW_CONFIG__

const CACHE_VERSION = SW_CONFIG.cacheVersion;
const STATIC_CACHE = 'mandari-static-' + CACHE_VERSION;
// v2: Die Offline-Seite wird ohne Cookies geholt. Der neue Name lässt activate frühere Einträge löschen, die mit
// Anmeldung geholt wurden (eine Weiterleitung konnte dabei eine persönliche Seite in den Cache legen).
const OFFLINE_CACHE = 'mandari-offline-v2-' + CACHE_VERSION;
const OFFLINE_URL = SW_CONFIG.offlineUrl;

// Kern-Assets fürs App-Shell-Gefühl (gehashte Namen => sicher cachebar).
const PRECACHE_STATIC = SW_CONFIG.precache;

// Offline-Seite holen und ablegen. Ohne Cookies und ohne Weiterleitungen: In den Cache kommt nur die allgemeine
// Offline-Seite, nie eine Seite, auf die ein angemeldetes Konto umgeleitet würde (etwa die Einrichtung des zweiten
// Faktors).
async function cacheOfflinePage() {
    const offlineCache = await caches.open(OFFLINE_CACHE);
    try {
        const offlineResponse = await fetch(
            new Request(OFFLINE_URL, { cache: 'reload', credentials: 'omit', redirect: 'error' })
        );
        if (offlineResponse.ok && !offlineResponse.redirected) {
            await offlineCache.put(OFFLINE_URL, offlineResponse);
        }
    } catch (error) {
        // Ohne Offline-Seite weiter; die nächste gelungene Navigation holt sie nach.
    }
}

// Fehlt die Offline-Seite (der Abruf bei der Installation ist gescheitert), wird sie nachgeholt.
async function ensureOfflinePage() {
    const cached = await caches.match(OFFLINE_URL, { cacheName: OFFLINE_CACHE });
    if (!cached) {
        await cacheOfflinePage();
    }
}

self.addEventListener('install', (event) => {
    event.waitUntil((async () => {
        await cacheOfflinePage();
        const staticCache = await caches.open(STATIC_CACHE);
        // Einzeln addieren: ein fehlendes Asset darf die Installation nicht kippen.
        await Promise.allSettled(PRECACHE_STATIC.map((url) => staticCache.add(url)));
        await self.skipWaiting();
    })());
});

self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        const keys = await caches.keys();
        await Promise.all(
            keys
                .filter((key) => key.startsWith('mandari-') && key !== STATIC_CACHE && key !== OFFLINE_CACHE)
                .map((key) => caches.delete(key))
        );
        await self.clients.claim();
    })());
});

self.addEventListener('fetch', (event) => {
    const request = event.request;
    if (request.method !== 'GET') return;

    const url = new URL(request.url);
    if (url.origin !== self.location.origin) return;

    // Navigationen (HTML): network-first, KEIN Caching der Antwort.
    if (request.mode === 'navigate') {
        event.respondWith((async () => {
            try {
                const response = await fetch(request);
                // Das Netz ist da: eine fehlende Offline-Seite jetzt nachholen
                event.waitUntil(ensureOfflinePage());
                return response;
            } catch (err) {
                const cached = await caches.match(OFFLINE_URL, { cacheName: OFFLINE_CACHE });
                return cached || Response.error();
            }
        })());
        return;
    }

    // Statische Assets: cache-first (inhaltsgehashte Dateinamen).
    if (url.pathname.startsWith('/static/')) {
        event.respondWith((async () => {
            const cached = await caches.match(request, { cacheName: STATIC_CACHE });
            if (cached) return cached;
            const response = await fetch(request);
            if (response.ok) {
                const cache = await caches.open(STATIC_CACHE);
                cache.put(request, response.clone());
            }
            return response;
        })());
        return;
    }

    // Alles andere (API, Media, HTMX-Partials …): nicht anfassen — direkt Netz.
});

// ---- Push-Mitteilungen (Issue #1987) ----------------------------------------------------------------------------
// Inhalt und Zeitpunkt bestimmt der Server (apps/work/notifications/push.py); ein- und ausgeschaltet wird je Gerät in
// den Einstellungen (frontend/js/push.ts).

// Safari verlangt zu jeder Mitteilung eine Anzeige und entzieht sonst die Erlaubnis; andere Browser verzichten darauf,
// solange eine Seite von mandari vorn ist.
const MUSS_ANZEIGEN = /AppleWebKit/.test(self.navigator.userAgent) && !/Chrome|Chromium/.test(self.navigator.userAgent);

// Ist Work dieser Organisation gerade vorn, zeigt die Seite die Benachrichtigung selbst (static/js/notifications.js).
// Sie antwortet, sobald sie den neuen Stand hat. Gelingt ihr das nicht rechtzeitig, übernimmt die Mitteilung.
const FRIST_DER_SEITE = 3000;

async function zeigtDieSeite(organisation) {
    if (!organisation) return false;
    const fenster = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const vorn = fenster.find(
        (client) => client.focused && new URL(client.url).pathname.startsWith('/work/' + organisation + '/')
    );
    if (!vorn) return false;
    return new Promise((fertig) => {
        const kanal = new MessageChannel();
        const frist = setTimeout(() => fertig(false), FRIST_DER_SEITE);
        kanal.port1.onmessage = (antwort) => {
            clearTimeout(frist);
            fertig(Boolean(antwort.data && antwort.data.zeigt));
        };
        vorn.postMessage({ art: 'benachrichtigung' }, [kanal.port2]);
    });
}

async function mitteilen(daten) {
    if (Number.isInteger(daten.ungelesen) && 'setAppBadge' in self.navigator) {
        self.navigator.setAppBadge(daten.ungelesen).catch(() => {});
    }
    if (!MUSS_ANZEIGEN && (await zeigtDieSeite(daten.organisation))) return;
    await self.registration.showNotification(daten.titel || 'mandari', {
        body: daten.text || 'Es gibt eine neue Benachrichtigung.',
        lang: 'de',
        // Eine spätere Mitteilung zum selben Gegenstand ersetzt die frühere, meldet sich aber wieder
        tag: daten.thema || 'mandari',
        renotify: true,
        timestamp: daten.zeit || Date.now(),
        icon: SW_CONFIG.symbol || undefined,
        badge: SW_CONFIG.zeichen || undefined,
        data: { ziel: daten.ziel || '' },
    });
}

self.addEventListener('push', (event) => {
    let daten = {};
    try {
        daten = event.data ? event.data.json() : {};
    } catch (error) {
        // Unlesbar: allgemeiner Hinweis, denn ohne Anzeige meldet der Browser selbst einen
    }
    event.waitUntil(mitteilen(daten));
});

// Adresse ohne die Kennung der Benachrichtigung; die nimmt eine geöffnete Seite selbst heraus
function seitenadresse(adresse) {
    const url = new URL(adresse);
    url.searchParams.delete('benachrichtigung');
    return url.pathname + '?' + url.searchParams.toString() + url.hash;
}

self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    const ziel = new URL((event.notification.data && event.notification.data.ziel) || '/work/', self.location.origin);
    if (ziel.origin !== self.location.origin) return;
    event.waitUntil((async () => {
        const fenster = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
        // Zeigt schon ein Fenster genau diese Seite (auch Filter und Sprungmarke), kommt es nach vorn. Ein anderes wird
        // nie umgelenkt: Dort kann etwas Ungespeichertes stehen.
        const offen = fenster.find((client) => seitenadresse(client.url) === seitenadresse(ziel.href));
        if (offen) {
            offen.postMessage({ art: 'geoeffnet', ziel: ziel.href });
            await offen.focus();
            return;
        }
        await self.clients.openWindow(ziel.href);
    })());
});
