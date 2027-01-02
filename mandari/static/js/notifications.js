/**
 * Benachrichtigungen in Work: Zahl im Seitentitel und ein Hinweis, sobald neue eintreffen.
 *
 * Fragt regelmäßig die ungelesenen Benachrichtigungen ab. Jede Benachrichtigung wird in einem Browser höchstens
 * einmal eingeblendet: Der Zeitpunkt der neuesten schon gezeigten steht im Speicher des Browsers, der Server liefert
 * nur neuere (`?since=`). Vorher erschien die neueste ungelesene bei jedem Seitenaufruf erneut. Die Einblendung
 * selbst übernimmt die gemeinsame Anzeige unten rechts (templates/partials/toasts.html, Ereignis `show-toast`);
 * eine eigene oben rechts verdeckte Glocke und Kopfzeile.
 *
 * Kommt die Person über eine Push-Mitteilung oder eine E-Mail (`?benachrichtigung=<kennung>`, Issue #1987), gilt die
 * Benachrichtigung als gelesen. Trifft eine Push-Mitteilung ein, während die Seite vorn ist, fragt sie sofort ab. Hat
 * das geklappt, zeigt der Service Worker (templates/pwa/sw.js) keine eigene. Scheitert das Markieren am Netz oder am
 * Server, bleibt es für diesen Tab vorgemerkt und folgt mit den nächsten Abfragen, auch auf der nächsten Seite.
 */

(function() {
    'use strict';

    const CONFIG = {
        pollInterval: 10000,  // Abstand der Abfragen in Millisekunden
        limit: 5,             // so viele liefert der Server höchstens je Abfrage
        abrufFrist: 8000,     // danach gilt eine Anfrage als gescheitert, vor der nächsten
    };

    /** Kennung einer Benachrichtigung (UUID) */
    const KENNUNG = /^[0-9a-f-]{36}$/;

    let pollingInterval = null;
    let lastCount = 0;
    let orgSlug = null;
    let konto = '';
    // Stand dieser Seite; er gilt, wenn der Browser nichts speichern lässt oder das Schreiben scheitert
    let merker;
    // Ein Abruf zur Zeit: Zwei gleichzeitige Antworten könnten sich überholen
    let laufend = null;
    // Geöffnete Benachrichtigungen, die der Server noch nicht als gelesen kennt
    let ungemeldet = new Set();
    let meldet = false;

    function init() {
        const container = document.querySelector('[data-org-slug]');
        if (container) {
            orgSlug = container.dataset.orgSlug;
            konto = container.dataset.konto || '';
        } else {
            const match = window.location.pathname.match(/\/work\/([^\/]+)/);
            if (match) {
                orgSlug = match[1];
            }
        }
        if (!orgSlug) {
            return;
        }
        ungemeldet = new Set(ungemeldetLesen());
        geoeffnet(window.location.href, true);
        startPolling();
        document.addEventListener('visibilitychange', handleVisibilityChange);
        if ('serviceWorker' in navigator) {
            navigator.serviceWorker.addEventListener('message', nachrichtVomServiceWorker);
        }
    }

    /**
     * Benachrichtigung aus dem Link als gelesen markieren. Der Parameter verschwindet aus der Adresse, damit er nicht
     * in Lesezeichen oder geteilte Links gerät.
     */
    function geoeffnet(adresse, bereinigen) {
        const ziel = new URL(adresse, window.location.origin);
        const kennung = ziel.searchParams.get('benachrichtigung');
        if (!kennung) return;
        if (bereinigen) {
            ziel.searchParams.delete('benachrichtigung');
            window.history.replaceState(window.history.state, '', ziel.pathname + ziel.search + ziel.hash);
        }
        if (!KENNUNG.test(kennung)) return;
        ungemeldet.add(kennung);
        gelesenMelden();
    }

    function ungemeldetName() {
        return `mandari:gelesen-offen:${konto}:${orgSlug}`;
    }

    function ungemeldetLesen() {
        try {
            const liste = JSON.parse(window.sessionStorage.getItem(ungemeldetName()) || '[]');
            return Array.isArray(liste) ? liste.filter((kennung) => KENNUNG.test(kennung)) : [];
        } catch (e) {
            return [];
        }
    }

    function ungemeldetMerken() {
        try {
            if (ungemeldet.size) window.sessionStorage.setItem(ungemeldetName(), JSON.stringify([...ungemeldet]));
            else window.sessionStorage.removeItem(ungemeldetName());
        } catch (e) {
            // Speicher gesperrt: Es bleibt für diese Seite vorgemerkt
        }
    }

    /** Vorgemerktes als gelesen melden. Hat der Server geantwortet, folgen Glocke und Seitentitel gleich. */
    async function gelesenMelden() {
        if (meldet) return;
        meldet = true;
        let erledigt = false;
        ungemeldetMerken();
        for (const kennung of ungemeldet) {
            if (await alsGelesen(kennung)) {
                ungemeldet.delete(kennung);
                erledigt = true;
            }
        }
        ungemeldetMerken();
        meldet = false;
        if (erledigt) await neuAbrufen();
    }

    /** `false`, wenn ein neuer Versuch lohnt: kein Netz oder ein Fehler des Servers */
    async function alsGelesen(kennung) {
        const token = document.querySelector('meta[name="csrf-token"]');
        try {
            const response = await anfrage(`/work/${orgSlug}/notifications/${kennung}/mark-read/`, {
                method: 'POST',
                headers: { 'X-CSRFToken': token ? token.content : '' },
            });
            return response.status < 500;
        } catch (error) {
            return false;
        }
    }

    /** Anfrage mit Frist: Bleibt eine Antwort aus, stünden sonst alle weiteren still */
    async function anfrage(adresse, angaben, lesen) {
        const abbruch = new AbortController();
        const frist = setTimeout(() => abbruch.abort(), CONFIG.abrufFrist);
        try {
            const response = await fetch(adresse, { ...angaben, signal: abbruch.signal });
            return lesen ? await lesen(response) : response;
        } finally {
            clearTimeout(frist);
        }
    }

    function nachrichtVomServiceWorker(event) {
        const daten = event.data || {};
        if (daten.art === 'geoeffnet') {
            geoeffnet(daten.ziel, false);
        } else if (daten.art === 'benachrichtigung' && event.ports[0]) {
            zeigen().then((zeigt) => event.ports[0].postMessage({ zeigt: zeigt }));
        }
    }

    /**
     * Zu einer eingetroffenen Push-Mitteilung: Steht die Benachrichtigung jetzt auf dieser Seite? Ein Abruf, der schon
     * unterwegs ist, kann sie noch verpasst haben; dann folgt ein zweiter.
     */
    async function zeigen() {
        if (document.visibilityState !== 'visible') {
            poll();
            return false;
        }
        return neuAbrufen();
    }

    /** Abruf, der sicher erst jetzt beginnt: Einer, der schon unterwegs ist, kennt den neuen Stand vielleicht nicht */
    async function neuAbrufen() {
        while (laufend) await laufend;
        return poll();
    }

    function startPolling() {
        if (pollingInterval) return;
        pollingInterval = setInterval(takt, CONFIG.pollInterval);
        poll();
    }

    function takt() {
        if (ungemeldet.size) gelesenMelden();
        poll();
    }

    function schluessel() {
        return `mandari:hinweise-stand:${konto}:${orgSlug}`;
    }

    /**
     * Zeitpunkt der neuesten schon gezeigten Benachrichtigung. `undefined`: in diesem Browser noch nie gemerkt;
     * leer: gemerkt, aber es gab noch keine ungelesene.
     */
    function standLesen() {
        let gespeichert;
        try {
            const wert = window.localStorage.getItem(schluessel());
            if (wert !== null) gespeichert = wert;
        } catch (e) {
            // Speicher gesperrt: der Merker dieser Seite gilt
        }
        // Der spätere von beiden: Ein anderer Reiter kann weiter sein als diese Seite, und nach einem gescheiterten
        // Schreiben ist diese Seite weiter als der Speicher
        return spaeterer(gespeichert, merker);
    }

    /** Ob Zeitpunkt `a` nach `b` liegt; gleiche Millisekunde entscheidet die Schreibweise (Mikrosekunden) */
    function istSpaeter(a, b) {
        const za = Date.parse(a);
        const zb = Date.parse(b);
        if (Number.isNaN(za)) return false;
        if (Number.isNaN(zb)) return true;
        return za === zb ? a > b : za > zb;
    }

    /** Der spätere zweier Stände; `undefined` (nie gemerkt) und leer (noch keine Benachrichtigung) zählen als früher */
    function spaeterer(a, b) {
        if (a === undefined) return b;
        if (b === undefined) return a;
        if (a === '') return b;
        if (b === '') return a;
        return istSpaeter(b, a) ? b : a;
    }

    function standMerken(stand) {
        merker = stand;
        try {
            window.localStorage.setItem(schluessel(), stand);
        } catch (e) {
            // Speicher gesperrt oder voll: der Merker dieser Seite gilt
        }
    }

    /** Neues abfragen und einblenden; liefert, ob das gelang. Läuft schon ein Abruf, geschieht nichts. */
    function poll() {
        if (laufend) return Promise.resolve(false);
        laufend = abrufen().finally(() => {
            laufend = null;
        });
        return laufend;
    }

    async function abrufen() {
        const gemerkt = standLesen();
        const since = gemerkt ? `?since=${encodeURIComponent(gemerkt)}` : '';
        try {
            return await anfrage(
                `/work/${orgSlug}/notifications/latest/${since}`,
                {},
                async (response) => response.ok && handleNotificationUpdate(await response.json())
            );
        } catch (error) {
            console.error('Notifications: Polling error', error);
            return false;
        }
    }

    /**
     * Was aus einer Antwort einzublenden ist und welcher Stand danach gilt. Die Antwort enthält ungelesene
     * Benachrichtigungen, die neueste zuerst. `gemerkt` ist der Stand beim Auswerten, nicht beim Absenden: Eingeblendet
     * wird nur, was danach liegt, und der Stand geht nie zurück. Eine verspätete Antwort (anderer Reiter) zeigt so
     * nichts doppelt. Beim ersten Besuch in einem Browser wird nichts nachgeholt: Die ungelesenen stehen in der Glocke.
     */
    function auswerten(notifications, gemerkt) {
        const liste = (Array.isArray(notifications) ? notifications : []).filter(
            (eintrag) => eintrag && typeof eintrag.created_at === 'string'
        );
        const neueste = liste.length ? liste[0].created_at : '';
        if (gemerkt === undefined) {
            return { zeigen: [], stand: neueste };
        }
        const zeigen = gemerkt === '' ? liste : liste.filter((eintrag) => istSpaeter(eintrag.created_at, gemerkt));
        return { zeigen: zeigen, stand: spaeterer(gemerkt, neueste) };
    }

    /** Inhalt der Einblendung: eine Benachrichtigung mit Titel und Ziel, mehrere als ein Hinweis auf die Übersicht */
    function hinweis(zeigen, uebersicht) {
        if (zeigen.length === 1) {
            const eine = zeigen[0];
            const text = eine.message || eine.title || 'Neue Benachrichtigung';
            return { message: text, titel: eine.message ? (eine.title || '') : '', link: eine.link || uebersicht, type: 'info' };
        }
        const anzahl = zeigen.length >= CONFIG.limit ? 'mehrere' : String(zeigen.length);
        return { message: `Sie haben ${anzahl} neue Benachrichtigungen.`, titel: '', link: uebersicht, type: 'info' };
    }

    /** Antwort auswerten; `false`, wenn Neues dabei nicht eingeblendet würde (verdeckt, erster Besuch im Browser) */
    function handleNotificationUpdate(data) {
        const count = Number(data.count) || 0;
        let zeigt = false;
        updateTitle(count);
        lastCount = count;

        // Ein verdeckter Reiter zeigt nichts und schreibt den Stand nicht fort: Sonst gälte ein Hinweis als gezeigt, den
        // niemand gesehen hat, und der sichtbare Reiter bliebe stumm. Wird die Seite sichtbar, fragt sie neu ab.
        if (document.visibilityState !== 'hidden') {
            const gemerkt = standLesen();
            const ergebnis = auswerten(data.notifications, gemerkt);
            zeigt = gemerkt !== undefined;
            if (ergebnis.stand !== gemerkt) {
                standMerken(ergebnis.stand);
            }
            if (ergebnis.zeigen.length) {
                einblenden(hinweis(ergebnis.zeigen, `/work/${orgSlug}/notifications/`));
            }
        }

        window.dispatchEvent(new CustomEvent('notification:update', {
            detail: { count, notifications: data.notifications },
        }));
        return zeigt;
    }

    /**
     * Hinweis an die Anzeige unten rechts geben, sobald sie zuhört. Sie meldet das selbst
     * (frontend/js/alpine/toast.ts); ein Hinweis, der vorher fertig ist, ginge sonst verloren und gälte als gezeigt.
     */
    function einblenden(detail) {
        const senden = () => window.dispatchEvent(new CustomEvent('show-toast', { detail: detail }));
        if (document.documentElement.dataset.meldungen === 'bereit') {
            senden();
        } else {
            window.addEventListener('meldungen-bereit', senden, { once: true });
        }
    }

    /** Zahl der ungelesenen Benachrichtigungen vor dem Seitentitel, etwa „(3) Aufgaben“ */
    function updateTitle(count) {
        const ohne = document.title.replace(/^\(\d+\+?\)\s*/, '');
        document.title = count > 0 ? `(${count > 99 ? '99+' : count}) ${ohne}` : ohne;
        // Installierte App: dieselbe Zahl am Symbol
        if ('setAppBadge' in navigator) {
            (count > 0 ? navigator.setAppBadge(count) : navigator.clearAppBadge()).catch(() => {});
        }
    }

    function handleVisibilityChange() {
        if (document.visibilityState === 'visible' && pollingInterval) {
            poll();
        }
    }

    window.MandariNotifications = {
        init: init,
        poll: poll,
        getCount: () => lastCount,
        auswerten: auswerten,
        hinweis: hinweis,
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
