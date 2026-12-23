# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geheimnisse aus Dateien statt aus der ``.env`` (Issue #1950).

Geprüft werden das Lesen (``mandari_oparl.geheimnisse``), die Vollständigkeit der Listen gegenüber dem Code, die
Ergänzung ``deploy/geheimnisse/compose.yml`` und das Skript ``geheimnisse.sh`` mit einem Ersatz für systemd-creds. Die
echte Installation prüft der Rauchtest der CI (``deploy/scripts/installation_rauchtest.sh``).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from mandari_oparl.geheimnisse import GEHEIMNISSE, GeheimnisError, laden

from apps.common.tests.shell import BASH, starte

REPO = Path(__file__).resolve().parents[4]
ORDNER = REPO / "deploy" / "geheimnisse"
SKRIPT = ORDNER / "geheimnisse.sh"
COMPOSE = REPO / "docker-compose.yml"

im_repository = pytest.mark.skipif(not SKRIPT.exists(), reason="Skript nur im Repository, nicht im Image")
mit_bash = pytest.mark.skipif(BASH is None or not SKRIPT.exists(), reason="braucht bash und das Repository")

#: Namen, die nach einem Geheimnis klingen, aber keines aus der Umgebung einer Installation sind
KEIN_GEHEIMNIS = {
    "OLD_MASTER_KEY": "nur für einen Lauf von rotate_encryption übergeben",
    "DEMO_PASSWORD": "öffentliches Passwort der Demo-Instanz",
    "INDEXNOW_KEY": "steht öffentlich unter /<schlüssel>.txt",
    "WEBMCP_ORIGIN_TRIAL_TOKEN": "steht öffentlich im Seitenkopf",
    "OIDC_RSA_PRIVATE_KEY_FILE": "eigene Datei mit eigener Prüfung (apps.accounts.oidc.signing_keys)",
    "OIDC_RSA_PRIVATE_KEY_PREVIOUS_FILE": "eigene Datei mit eigener Prüfung (apps.accounts.oidc.signing_keys)",
}


# ---------------------------------------------------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------------------------------------------------


def _datei(ordner: Path, name: str, inhalt: str) -> str:
    pfad = ordner / name
    pfad.write_bytes(inhalt.encode())
    return str(pfad)


def test_ohne_dateien_bleibt_die_umgebung(tmp_path: Path) -> None:
    umgebung = {"SECRET_KEY": "a", "SECRET_KEY_FILE": " ", "DATABASE_URL": "postgresql://mandari:@postgres:5432/x"}
    vorher = dict(umgebung)
    assert laden(umgebung) == []
    assert umgebung == vorher


def test_datei_hat_vorrang_und_umbruch_zaehlt_nicht(tmp_path: Path) -> None:
    umgebung = {"SECRET_KEY": "alt", "SECRET_KEY_FILE": _datei(tmp_path, "s", " mit Rand \r\n")}
    assert laden(umgebung) == ["SECRET_KEY"]
    assert umgebung["SECRET_KEY"] == " mit Rand "


@pytest.mark.parametrize("inhalt", [None, "", "\n"])
def test_fehlende_oder_leere_datei_bricht_ab(tmp_path: Path, inhalt: str | None) -> None:
    pfad = str(tmp_path / "fehlt") if inhalt is None else _datei(tmp_path, "leer", inhalt)
    umgebung = {"ENCRYPTION_MASTER_KEY": "geheim-alt", "ENCRYPTION_MASTER_KEY_FILE": pfad}
    with pytest.raises(GeheimnisError) as fehler:
        laden(umgebung)
    assert "ENCRYPTION_MASTER_KEY_FILE" in str(fehler.value)
    assert "geheim-alt" not in str(fehler.value)


def test_passwort_kommt_in_adressen_ohne_passwort(tmp_path: Path) -> None:
    umgebung = {
        "POSTGRES_PASSWORD_FILE": _datei(tmp_path, "p", "a/b@c ü"),
        "REDIS_PASSWORD_FILE": _datei(tmp_path, "r", "xyz"),
        "DATABASE_URL": "postgresql://mandari:@postgres:5432/mandari?sslmode=disable",
        "DB_DIRECT_URL": "postgresql://anderer:eigenes@db:5432/mandari",
        "EVENTS_DB_DIRECT_URL": "",
        "REDIS_URL": "redis://:@redis:6379",
    }
    laden(umgebung)
    assert umgebung["DATABASE_URL"] == "postgresql://mandari:a%2Fb%40c%20%C3%BC@postgres:5432/mandari?sslmode=disable"
    assert umgebung["DB_DIRECT_URL"] == "postgresql://anderer:eigenes@db:5432/mandari", "eigenes Passwort bleibt"
    assert umgebung["EVENTS_DB_DIRECT_URL"] == ""
    assert umgebung["REDIS_URL"] == "redis://:xyz@redis:6379"


# ---------------------------------------------------------------------------------------------------------------------
# Listen und Compose-Ergänzung
# ---------------------------------------------------------------------------------------------------------------------


def _liste(name: str) -> set[str]:
    treffer = re.search(rf'^{name}="([^"]*)"', SKRIPT.read_text(encoding="utf-8"), re.MULTILINE)
    assert treffer, name
    return set(treffer.group(1).split())


def test_jedes_geheimnis_im_code_laesst_sich_als_datei_angeben() -> None:
    endung = r"(?:KEY|SECRET|PASSWORD|PASSWORT|TOKEN)(?:_PREVIOUS)?(?:_FILE)?"
    muster = re.compile(rf"environ(?:\.get\(|\[)\s*[\"']([A-Z0-9_]*{endung})[\"']")
    namen: set[str] = set()
    basis = Path(__file__).resolve().parents[3]
    for pfad in (*(basis / "mandari").glob("*.py"), *(basis / "apps").rglob("*.py")):
        if "tests" not in pfad.parts and not pfad.name.startswith("settings_test"):
            namen.update(muster.findall(pfad.read_text(encoding="utf-8")))
    assert {"SECRET_KEY", "OBJ_SECRET", "METRICS_TOKEN"} <= namen
    fehlt = namen - set(GEHEIMNISSE) - set(KEIN_GEHEIMNIS)
    assert not fehlt, f"In GEHEIMNISSE aufnehmen oder hier begründen: {sorted(fehlt)}"


@im_repository
def test_skript_kennt_dieselben_namen() -> None:
    # Diese drei setzt docker-compose.yml; ihr Passwort kommt aus POSTGRES_PASSWORD_FILE und REDIS_PASSWORD_FILE
    assert _liste("NAMEN_ANWENDUNG") == set(GEHEIMNISSE) - {"DATABASE_URL", "DB_DIRECT_URL", "REDIS_URL"}
    assert _liste("NAMEN_INGESTOR") <= _liste("NAMEN_ANWENDUNG")


@im_repository
def test_jeder_dienst_mit_geheimnis_bekommt_seine_dateien() -> None:
    daten: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    ergaenzung: dict[str, Any] = yaml.safe_load((ORDNER / "compose.yml").read_text(encoding="utf-8"))["services"]
    namen = "|".join(_liste("NAMEN_ANWENDUNG") | _liste("NAMEN_WEBSITE"))
    betroffen = {
        dienst
        for dienst, angaben in daten["services"].items()
        if angaben.get("env_file") or re.search(rf"\$\{{(?:{namen})[:}}]", str(angaben))
    }
    assert betroffen == set(ergaenzung)
    for dienst, angaben in ergaenzung.items():
        (bindung,) = angaben["volumes"]
        assert bindung["target"] == "/run/geheimnisse", dienst
        assert bindung["read_only"] is True, dienst
        assert bindung["bind"] == {"create_host_path": False}, dienst
    # Der Ingestor sieht nur sein eigenes Verzeichnis (Issue #962)
    assert ergaenzung["ingestor"]["volumes"][0]["source"].endswith("/ingestor")


@im_repository
def test_pflichtwerte_prueft_compose_genau_einmal() -> None:
    """Bei den Diensten wären ``:?``-Angaben im Weg: Mit den Dateien sind die Variablen dort leer."""
    daten: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    pflicht = _liste("PFLICHT")
    assert daten["x-pflicht"] == [
        f"${{{name}:-${{{name}_FILE:?{name} fehlt in der .env}}}}"
        for name in ("SECRET_KEY", "ENCRYPTION_MASTER_KEY", "POSTGRES_PASSWORD", "REDIS_PASSWORD")
    ]
    dienste = str(daten["services"])
    for name in pflicht:
        assert f"${{{name}:?" not in dienste, name


# ---------------------------------------------------------------------------------------------------------------------
# geheimnisse.sh
# ---------------------------------------------------------------------------------------------------------------------

#: Ersatz für systemd-creds: prüft den Namen und verschlüsselt nur zum Schein
FAKE_CREDS = """#!/usr/bin/env bash
name=""; befehl="$1"; shift
dateien=()
for a in "$@"; do case "$a" in --name=*) name="${a#--name=}" ;; --*) ;; *) dateien+=("$a") ;; esac; done
if [ "$befehl" = encrypt ]; then
    { echo "$name"; base64 -w0; } < "${dateien[0]/#-//dev/stdin}" > "${dateien[1]}"
else
    [ "$(head -n 1 "${dateien[0]}")" = "$name" ] || { echo "Name passt nicht" >&2; exit 1; }
    tail -n +2 "${dateien[0]}" | base64 -d
fi
"""

ENV = """# Beispiel
DOMAIN=ris.example.org
POSTGRES_USER=mandari
POSTGRES_PASSWORD=pg/pass@1
SECRET_KEY="mit Leerzeichen"
ENCRYPTION_MASTER_KEY=QUJDREU= # Kommentar
REDIS_PASSWORD='r$1"\\x'
MISTRAL_API_KEY=
OBJ_KEY=objekt
IMAGE_TAG=v0.16.0
"""


@pytest.fixture
def installation(tmp_path: Path) -> Path:
    (tmp_path / "deploy" / "geheimnisse").mkdir(parents=True)
    for name in ("geheimnisse.sh", "compose.yml"):
        inhalt = (ORDNER / name).read_bytes().replace(b"\r\n", b"\n")
        (tmp_path / "deploy" / "geheimnisse" / name).write_bytes(inhalt)
    (tmp_path / ".env").write_bytes(ENV.encode())
    (tmp_path / ".env.pre-update").write_bytes(ENV.replace("v0.16.0", "v0.15.9").encode())
    (tmp_path / "bin").mkdir()
    (tmp_path / "einheiten").mkdir()
    ersatz = {"systemd-creds": FAKE_CREDS, "systemctl": "#!/usr/bin/env bash\n", "docker": "#!/usr/bin/env bash\n"}
    for name, inhalt_text in ersatz.items():
        (tmp_path / "bin" / name).write_bytes(inhalt_text.encode())
        (tmp_path / "bin" / name).chmod(0o755)
    return tmp_path


def _aufruf(ordner: Path, *argumente: str, eingabe: str = "") -> tuple[int, str]:
    assert BASH is not None
    pfad = os.pathsep.join([str(ordner / "bin"), str(Path(BASH).parent), os.environ.get("PATH", "")])
    ergebnis = starte(
        "deploy/geheimnisse/geheimnisse.sh",
        *argumente,
        cwd=ordner,
        umgebung={
            "PATH": pfad,
            "GEHEIMNISSE_ABLAGE": "ablage",
            "GEHEIMNISSE_LAUFZEIT": "laufzeit",
            "GEHEIMNISSE_EINHEITEN": "einheiten",
        },
        eingabe=eingabe,
    )
    return ergebnis.returncode, ergebnis.stdout + ergebnis.stderr


def _env(pfad: Path) -> dict[str, str]:
    from apps.common.doctor.umgebung import lies_env_datei

    return lies_env_datei(pfad.read_text(encoding="utf-8"))


def _offen(ordner: Path, pfad: str) -> str:
    return (ordner / "laufzeit" / "mandari" / "geheimnisse" / pfad).read_text(encoding="utf-8")


@mit_bash
def test_einrichten_verschluesselt_und_leert_die_env(installation: Path) -> None:
    vorher = _env(installation / ".env")
    code, ausgabe = _aufruf(installation, "einrichten", "--ja")
    assert code == 0, ausgabe
    geheim = [
        vorher[n] for n in ("POSTGRES_PASSWORD", "SECRET_KEY", "ENCRYPTION_MASTER_KEY", "REDIS_PASSWORD", "OBJ_KEY")
    ]
    for datei in (".env", ".env.pre-update"):
        text = (installation / datei).read_text(encoding="utf-8")
        assert not [wert for wert in geheim if wert in text], datei
        assert text.count("COMPOSE_FILE=docker-compose.yml:deploy/geheimnisse/compose.yml\n") == 1
        assert "SECRET_KEY_FILE=/run/geheimnisse/SECRET_KEY\n" in text
        assert "# Beispiel\nDOMAIN=ris.example.org\n" in text, "übrige Zeilen bleiben"
    assert "IMAGE_TAG=v0.15.9" in (installation / ".env.pre-update").read_text(encoding="utf-8")
    assert not [wert for wert in geheim if wert in ausgabe]

    # Jeder Dienst nur mit seinen Dateien
    assert _offen(installation, "anwendung/SECRET_KEY") == "mit Leerzeichen"
    assert _offen(installation, "anwendung/ENCRYPTION_MASTER_KEY") == "QUJDREU="
    assert _offen(installation, "redis/REDIS_PASSWORD") == 'r$1"\\x'
    assert _offen(installation, "redis/valkey.conf") == 'requirepass "r$1\\"\\\\x"\n'
    assert _offen(installation, "website/WEBSITE_SECRET_KEY") == "mit Leerzeichen"
    assert (
        _offen(installation, "website/WEBSITE_DATABASE_URL")
        == "postgresql://mandari:pg%2Fpass%401@postgres:5432/mandari_website"
    )
    ingestor = installation / "laufzeit" / "mandari" / "geheimnisse" / "ingestor"
    assert {pfad.name for pfad in ingestor.iterdir()} == {"POSTGRES_PASSWORD", "REDIS_PASSWORD"}
    assert "oeffnen" in (installation / "einheiten" / "mandari-geheimnisse.service").read_text(encoding="utf-8")

    code, ausgabe = _aufruf(installation, "status")
    assert code == 0, ausgabe
    assert "ENCRYPTION_MASTER_KEY" in ausgabe
    assert "WARNUNG" not in ausgabe


@mit_bash
def test_env_und_zurueck_liefern_dieselben_werte(installation: Path) -> None:
    vorher = _env(installation / ".env")
    assert _aufruf(installation, "einrichten", "--ja")[0] == 0
    code, ausgabe = _aufruf(installation, "env")
    assert code == 0
    (installation / "sicherung").write_text(ausgabe, encoding="utf-8")
    assert _env(installation / "sicherung") == vorher
    code, ausgabe = _aufruf(installation, "zurueck")
    assert code == 0, ausgabe
    assert _env(installation / ".env") == vorher
    assert _env(installation / ".env.pre-update") == {**vorher, "IMAGE_TAG": "v0.15.9"}


@mit_bash
def test_aendern_und_loeschen_ueber_die_env(installation: Path) -> None:
    assert _aufruf(installation, "einrichten", "--ja")[0] == 0
    with (installation / ".env").open("ab") as datei:
        datei.write(b"MISTRAL_API_KEY=neu\nOBJ_KEY=\n")
    code, ausgabe = _aufruf(installation, "einrichten")
    assert code == 0, ausgabe
    assert _offen(installation, "anwendung/MISTRAL_API_KEY") == "neu"
    assert _offen(installation, "ingestor/MISTRAL_API_KEY") == "neu"
    assert not (installation / "laufzeit" / "mandari" / "geheimnisse" / "anwendung" / "OBJ_KEY").exists()
    umgebung = _env(installation / ".env")
    assert umgebung["MISTRAL_API_KEY_FILE"] == "/run/geheimnisse/MISTRAL_API_KEY"
    assert "OBJ_KEY_FILE" not in umgebung
    assert umgebung["COMPOSE_FILE"] == "docker-compose.yml:deploy/geheimnisse/compose.yml"

    # Nach einem Neustart ist /run leer: Der Dienst legt alles wieder an
    (installation / "laufzeit").rename(installation / "vor-dem-neustart")
    code, ausgabe = _aufruf(installation, "oeffnen")
    assert code == 0, ausgabe
    vorher = installation / "vor-dem-neustart" / "mandari" / "geheimnisse"
    dateien = [str(pfad.relative_to(vorher)) for pfad in vorher.rglob("*") if pfad.is_file()]
    assert len(dateien) > 8
    assert _offen(installation, "anwendung/ENCRYPTION_MASTER_KEY") == "QUJDREU="
    for datei in dateien:
        assert _offen(installation, datei) == (vorher / datei).read_text(encoding="utf-8"), datei


@mit_bash
@pytest.mark.parametrize(
    ("zeile", "meldung"),
    [
        ("SECRET_KEY=CHANGE_ME_generate", "Platzhalter"),
        ('SECRET_KEY="a$b"', "einfache Anführungszeichen"),
        ("SECRET_KEY=", "SECRET_KEY fehlt"),
        ("COMPOSE_FILE=docker-compose.yml:deploy/roles/web.yml", "Mehrere Server"),
        ("COMPOSE_FILE=$EIGENE", "einfache Anführungszeichen"),
    ],
)
def test_im_zweifel_bleibt_alles_wie_es_ist(installation: Path, zeile: str, meldung: str) -> None:
    with (installation / ".env").open("ab") as datei:
        datei.write(f"{zeile}\n".encode())
    vorher = (installation / ".env").read_bytes()
    code, ausgabe = _aufruf(installation, "einrichten", "--ja")
    assert code == 1
    assert meldung in ausgabe
    assert (installation / ".env").read_bytes() == vorher
    assert not (installation / "ablage").exists()


@mit_bash
@pytest.mark.parametrize("befehl", [("einrichten", "--ja"), ("zurueck",)])
def test_ein_fehler_beim_umschreiben_laesst_die_datei_stehen(installation: Path, befehl: tuple[str, ...]) -> None:
    """Sonst träte ein halber Inhalt an die Stelle der Datei."""
    if befehl == ("zurueck",):
        assert _aufruf(installation, "einrichten", "--ja")[0] == 0
    with (installation / ".env.pre-update").open("ab") as datei:
        datei.write(b"COMPOSE_FILE=$EIGENE\n")
    vorher = (installation / ".env.pre-update").read_bytes()
    code, ausgabe = _aufruf(installation, *befehl)
    assert code == 1
    assert "COMPOSE_FILE" in ausgabe
    assert (installation / ".env.pre-update").read_bytes() == vorher
    assert not list(installation.glob(".env*.neu.*"))
    assert (installation / "ablage" / "mandari-geheimnisse.cred").exists(), "die Geheimnisse bleiben erhalten"


@mit_bash
def test_ohne_zusage_geschieht_nichts(installation: Path) -> None:
    vorher = (installation / ".env").read_bytes()
    assert _aufruf(installation, "einrichten", eingabe="nein\n")[0] == 1
    assert (installation / ".env").read_bytes() == vorher
