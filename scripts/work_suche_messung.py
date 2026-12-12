# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Messung der Suche über die eigenen Inhalte einer Organisation (Issue #1698, ADR
``docs/adr/20261203-work-suche-verschluesselt.md``).

Baut einen künstlichen Bestand einer großen Fraktion (Standard 20.000 Objekte: Aufgaben, Kommentare, Notizen,
Dokumente, Protokolle und Dateien mit Texterkennung), packt und verschlüsselt ihn wie im Betrieb (AES-256-GCM je
Eintrag), lädt ihn wieder und misst:

* Aufbau und Verschlüsselung, Größe in der Datenbank,
* Laden (Entschlüsseln und Entpacken) und Speicherbedarf im Prozess,
* Antwortzeiten nach Wörtern, nach Bedeutung (Vektoren, Standard 1024 Dimensionen) und beides zusammen,
* Aktualisieren eines Eintrags.

Die Vektoren sind zufällig: Gemessen wird die Rechenzeit, nicht die Qualität (die misst #1694 mit echten Modellen).

    cd mandari && python ../scripts/work_suche_messung.py --objekte 20000
"""

from __future__ import annotations

import argparse
import os
import random
import statistics
import sys
import time
import tracemalloc
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mandari"))

from apps.work.suche import kern  # noqa: E402 – Pfad erst oben gesetzt

SILBEN = (
    "an be ver ge ent er zer un ab auf aus bei ein mit nach vor zu schul rad weg stadt rat haus halt platz bau "
    "kita kind jugend sport verkehr park wohn raum geld mittel plan antrag frage sitz ung keit heit schaft ion "
    "lich isch ig bar sam los voll netz energie klima wasser strom licht bahn bus markt kultur feuer wehr grün "
    "flä che amt kreis land bund förder gesetz recht ord nung pflicht kosten haus halt jahr teil zahl bericht"
).split()
ECHTE = (
    "Radweg Schulweg Haushalt Klimaschutz Bebauungsplan Kita Spielplatz Feuerwehr Straßenbeleuchtung Busverbindung "
    "Fraktionssitzung Antrag Anfrage Stellungnahme Beschluss Verwaltung Bürgermeister Ausschuss Haushaltsrede "
    "Sanierung Schwimmbad Wohnungsbau Mietspiegel Parkhaus Fahrradstraße Lärmschutz Grünfläche Baumschutz Jugendzentrum"
).split()
ARTEN = (
    # Art, Anteil, Wörter Titel, Wörter Text
    ("aufgabe", 0.30, 6, 40),
    ("kommentar", 0.25, 0, 30),
    ("notiz", 0.15, 0, 60),
    ("dokument", 0.125, 8, 600),
    ("protokoll", 0.075, 6, 150),
    ("datei", 0.10, 5, 3000),
)
ABSCHNITT = 1200


def wortschatz(rng: random.Random, anzahl: int) -> list[str]:
    woerter = set(ECHTE)
    while len(woerter) < anzahl:
        wort = "".join(rng.choice(SILBEN) for _ in range(rng.randint(2, 4)))
        woerter.add(wort.capitalize() if rng.random() < 0.4 else wort)
    return sorted(woerter)


def text(rng: random.Random, woerter: list[str], gewichte: list[float], n: int) -> str:
    if n <= 0:
        return ""
    folge = rng.choices(woerter, weights=gewichte, k=n)
    saetze = [" ".join(folge[i : i + 12]) + "." for i in range(0, n, 12)]
    return " ".join(saetze)


def vektoren(rng: random.Random, laenge: int, dim: int) -> list[kern.Vektor]:
    ergebnis = []
    for anfang in range(0, max(laenge, 1), ABSCHNITT):
        werte = os.urandom(dim)
        norm = sum(b * b for b in memoryview(werte).cast("b")) ** 0.5
        ergebnis.append(
            kern.Vektor(
                bits=rng.getrandbits(dim), werte=werte, norm=norm, anfang=anfang, ende=min(laenge, anfang + ABSCHNITT)
            )
        )
    return ergebnis


def verschluesseln(schluessel: AESGCM, daten: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + schluessel.encrypt(nonce, daten, None)


def entschluesseln(schluessel: AESGCM, daten: bytes) -> bytes:
    return schluessel.decrypt(daten[:12], daten[12:], None)


def ms(werte: list[float]) -> str:
    werte = sorted(werte)
    p95 = werte[min(len(werte) - 1, int(len(werte) * 0.95))]
    return f"Median {statistics.median(werte) * 1000:7.1f} ms, p95 {p95 * 1000:7.1f} ms, max {werte[-1] * 1000:7.1f} ms"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--objekte", type=int, default=20_000)
    parser.add_argument("--dimensionen", type=int, default=1024, help="0 = ohne Vektoren")
    parser.add_argument("--anfragen", type=int, default=60)
    parser.add_argument("--saat", type=int, default=1698)
    parser.add_argument("--dateiwoerter", type=int, default=3000, help="Wörter je Datei (Texterkennung), etwa 6 Seiten")
    args = parser.parse_args()
    arten = [(a, anteil, t, args.dateiwoerter if a == "datei" else w) for a, anteil, t, w in ARTEN]

    rng = random.Random(args.saat)
    woerter = wortschatz(rng, 40_000)
    gewichte = [1 / (i + 1) ** 1.05 for i in range(len(woerter))]
    rng.shuffle(gewichte)
    schluessel = AESGCM(AESGCM.generate_key(bit_length=256))

    # --- Aufbau ---
    t0 = time.perf_counter()
    gepackt: list[bytes] = []
    texte: dict[str, bytes] = {}
    zaehler: dict[str, int] = {}
    vektorzahl = 0
    for i in range(args.objekte):
        art, _anteil, titelwoerter, textwoerter = rng.choices(arten, weights=[a[1] for a in arten])[0]
        inhalt = text(rng, woerter, gewichte, max(1, int(rng.gauss(textwoerter, textwoerter / 3))))
        titel = text(rng, woerter, gewichte, titelwoerter).rstrip(".")
        v = vektoren(rng, len(inhalt), args.dimensionen) if args.dimensionen else []
        vektorzahl += len(v)
        e, roh = kern.eintrag(art, f"{i:08d}", titel, inhalt, {"datum": "2026-12-02"}, vektoren=v, modell="messung")
        gepackt.append(verschluesseln(schluessel, kern.verpacken(e)))
        texte[e.schluessel] = verschluesseln(schluessel, kern.text_verpacken(roh))
        zaehler[art] = zaehler.get(art, 0) + 1
    aufbau = time.perf_counter() - t0
    groesse = sum(len(g) for g in gepackt)
    groesse_text = sum(len(g) for g in texte.values())

    # --- Laden (Zeit ohne, Speicher mit tracemalloc: die Messung des Speichers verlangsamt jede Zuweisung) ---
    def laden_() -> kern.Bestand:
        b = kern.Bestand()
        for g in gepackt:
            b.setzen(kern.entpacken(entschluesseln(schluessel, g)))
        return b

    t0 = time.perf_counter()
    bestand = laden_()
    laden = time.perf_counter() - t0
    del bestand
    tracemalloc.start()
    bestand = laden_()
    speicher, _spitze = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    # --- Schnappschuss: schreiben (Hintergrund) und laden (kalter Prozess) ---
    t0 = time.perf_counter()
    schnapp = verschluesseln(schluessel, bestand.schnappschuss())
    schnapp_schreiben = time.perf_counter() - t0
    t0 = time.perf_counter()
    aus_schnapp = kern.Bestand.aus_schnappschuss(entschluesseln(schluessel, schnapp))
    schnapp_laden = time.perf_counter() - t0
    assert len(aus_schnapp) == len(bestand)
    del aus_schnapp

    # --- Anfragen ---
    haeufig = sorted(range(len(woerter)), key=lambda i: -gewichte[i])
    anfragen = []
    for i in range(args.anfragen):
        anzahl = 1 + i % 3
        # gemischt: häufige, mittlere und seltene Wörter, einmal mit Tippfehler
        auswahl = [woerter[haeufig[rng.randint(0, 200 if i % 2 else 5000)]] for _ in range(anzahl)]
        if i % 10 == 0:
            auswahl[0] = auswahl[0][:-1] + "x"
        anfragen.append(" ".join(auswahl))

    def textquelle(schluessel_: list[str]) -> dict[str, str]:
        return {k: kern.text_entpacken(entschluesseln(schluessel, texte[k])) for k in schluessel_ if k in texte}

    zeiten_wort, zeiten_bedeutung, zeiten_beides, zeiten_seite, zeiten_phrase, treffer = [], [], [], [], [], []
    for q in anfragen:
        a = kern.anfrage(q)
        t0 = time.perf_counter()
        ergebnis = bestand.woerter(a)
        zeiten_wort.append(time.perf_counter() - t0)
        treffer.append(len(ergebnis))
        if args.dimensionen:
            qv = [rng.gauss(0, 1) for _ in range(args.dimensionen)]
            bestand.bedeutung(qv, "messung")  # erster Aufruf baut die Vektorliste
            t0 = time.perf_counter()
            bestand.bedeutung(qv, "messung")
            zeiten_bedeutung.append(time.perf_counter() - t0)
            t0 = time.perf_counter()
            bestand.suchen(a, abfragevektor=qv, modell="messung")
            zeiten_beides.append(time.perf_counter() - t0)
        # Seite: Ausschnitte der ersten 25 Treffer (Texte nachladen, entschlüsseln, entpacken)
        t0 = time.perf_counter()
        geladen = textquelle([e.schluessel for e, _p in ergebnis[:25]])
        for e, _p in ergebnis[:25]:
            kern.ausschnitt(geladen.get(e.schluessel, ""), a)
        zeiten_seite.append(time.perf_counter() - t0)
        if len(a.begriffe) > 1:
            phrase = kern.anfrage(f'"{q}"')
            t0 = time.perf_counter()
            bestand.woerter(phrase, texte=textquelle)
            zeiten_phrase.append(time.perf_counter() - t0)

    # --- Aktualisieren ---
    t0 = time.perf_counter()
    for i in range(100):
        e, roh = kern.eintrag("aufgabe", f"neu{i}", "Neue Aufgabe", text(rng, woerter, gewichte, 40), {})
        gepackt_ = verschluesseln(schluessel, kern.verpacken(e))
        verschluesseln(schluessel, kern.text_verpacken(roh))
        bestand.setzen(kern.entpacken(entschluesseln(schluessel, gepackt_)))
    aktualisieren = (time.perf_counter() - t0) / 100

    print(f"Objekte: {args.objekte} ({', '.join(f'{k} {v}' for k, v in sorted(zaehler.items()))})")
    print(f"Abschnitte mit Vektor: {vektorzahl} ({args.dimensionen} Dimensionen)")
    print(f"Aufbau und Verschlüsselung: {aufbau:.1f} s (einmalig, danach je Änderung)")
    print(f"Größe verschlüsselt in der Datenbank: Suchteil {groesse / 1e6:.1f} MB, Texte {groesse_text / 1e6:.1f} MB")
    print(f"Laden des Suchteils (entschlüsseln, entpacken, Index): {laden:.2f} s")
    print(f"Speicher im Prozess: {speicher / 1e6:.0f} MB (Schätzung des Bestands {bestand.groesse() / 1e6:.0f} MB)")
    print(
        f"Schnappschuss: {len(schnapp) / 1e6:.1f} MB verschlüsselt, schreiben {schnapp_schreiben:.2f} s, "
        f"laden {schnapp_laden:.2f} s"
    )
    print(f"Nach Wörtern: {ms(zeiten_wort)}; Treffer im Mittel {statistics.mean(treffer):.0f}")
    print(f"Ausschnitte für 25 Treffer (Texte nachladen): {ms(zeiten_seite)}")
    if zeiten_phrase:
        print(f"Phrase (Folge am Text geprüft): {ms(zeiten_phrase)}")
    if zeiten_bedeutung:
        print(f"Nach Bedeutung: {ms(zeiten_bedeutung)}")
        print(f"Beides (RRF): {ms(zeiten_beides)}")
    print(f"Eintrag aktualisieren: {aktualisieren * 1000:.1f} ms")


if __name__ == "__main__":
    main()
