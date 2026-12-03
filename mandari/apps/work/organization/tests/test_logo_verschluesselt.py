"""
Logo einer Work-Organisation verschlüsselt (Teil von #1695): im Speicher nur Geheimtext, ausgeliefert nur an
Mitglieder, eingebettet auf der Einladungsseite, im Briefkopf über das Feld gelesen.
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import pytest
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from PIL import Image

from apps.common.dateiverschluesselung import MAGIE
from apps.common.tests.factories import UserFactory
from apps.tenants.models import Organization, PartyGroup
from apps.work.motions.export_service import _logo_daten
from apps.work.motions.models import OrganizationLetterhead
from apps.work.organization import services

pytestmark = pytest.mark.django_db


def _png(farbe: str = "red") -> bytes:
    puffer = io.BytesIO()
    Image.new("RGB", (8, 8), farbe).save(puffer, format="PNG")
    return puffer.getvalue()


PNG = _png()


@pytest.fixture(autouse=True)
def _speicher(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = str(tmp_path)


def _roh(org: Organization) -> bytes:
    with org.logo.storage.open(str(org.logo.name), "rb") as datei:
        return bytes(datei.read())


def _logo_hochladen(org: Organization) -> Organization:
    services.update_general_settings(
        org,
        name=org.name,
        description="",
        primary_color="",
        logo=SimpleUploadedFile("logo.png", PNG, content_type="image/png"),
        remove_logo=False,
    )
    return Organization.objects.get(pk=org.pk)


def test_im_speicher_liegt_nur_geheimtext(org: Organization) -> None:
    gespeichert = _logo_hochladen(org)

    assert gespeichert.logo_schluessel
    roh = _roh(gespeichert)
    assert roh.startswith(MAGIE) and b"PNG" not in roh
    assert gespeichert.logo.read() == PNG


def test_entfernen_nimmt_den_datenschluessel_mit(org: Organization) -> None:
    gespeichert = _logo_hochladen(org)
    services.update_general_settings(
        gespeichert, name=org.name, description="", primary_color="", logo=None, remove_logo=True
    )

    danach = Organization.objects.get(pk=org.pk)
    assert not danach.logo and danach.logo_schluessel is None


def test_speichern_ohne_schluesselspalte_ist_ein_fehler(org: Organization) -> None:
    """Sonst stünde die neue Datei ohne ihren Datenschlüssel in der Datenbank und wäre verloren."""
    org.logo = SimpleUploadedFile("logo.png", PNG, content_type="image/png")
    with pytest.raises(ValueError, match="logo_schluessel"):
        org.save(update_fields=["logo"])


def test_auslieferung_nur_an_mitglieder(org: Organization, make_member: Any, client_for: Any) -> None:
    gespeichert = _logo_hochladen(org)
    adresse = gespeichert.logo_url
    assert adresse.startswith(reverse("work:organization_logo", kwargs={"org_slug": org.slug}) + "?v=")

    mitglied = client_for(make_member(org).user)
    antwort = mitglied.get(adresse)
    assert antwort.status_code == 200
    assert antwort.content == PNG
    assert antwort["Content-Type"] == "image/png"
    assert antwort["Cache-Control"].startswith("private")
    assert antwort["X-Content-Type-Options"] == "nosniff"

    fremde = Organization.objects.create(name="Andere Fraktion", slug="andere-fraktion")
    aussen = client_for(make_member(fremde).user)
    assert aussen.get(adresse).status_code in (403, 404)
    assert Client().get(adresse).status_code == 302  # zur Anmeldung


def test_ohne_logo_oder_mit_fremdem_inhalt_kein_bild(org: Organization, make_member: Any, client_for: Any) -> None:
    mitglied = client_for(make_member(org).user)
    adresse = reverse("work:organization_logo", kwargs={"org_slug": org.slug})
    assert mitglied.get(adresse).status_code == 404

    org.logo.save("logo.png", ContentFile(b"<svg onload=alert(1)>"))
    assert mitglied.get(adresse).status_code == 404


def test_adresse_wechselt_mit_der_datei(org: Organization) -> None:
    erste = _logo_hochladen(org).logo_url
    zweite = _logo_hochladen(Organization.objects.get(pk=org.pk)).logo_url
    assert erste != zweite


def test_ohne_eigenes_logo_das_der_partei(org: Organization) -> None:
    """Logos der Parteien gehören zur Plattform und bleiben unverschlüsselt (``tenants.PartyGroup``)."""
    assert org.effective_logo_url == ""
    partei = PartyGroup.objects.create(name="Partei", slug="partei-logo")
    partei.logo.save("partei.png", ContentFile(PNG))
    org.party_group = partei
    assert org.effective_logo_url == partei.logo.url

    gespeichert = _logo_hochladen(org)
    gespeichert.party_group = partei
    assert gespeichert.effective_logo_url == gespeichert.logo_url


def test_einladungsseite_bettet_das_logo_ein(org: Organization, make_member: Any, client_for: Any) -> None:
    """Wer eingeladen ist, ist noch kein Mitglied: Das Logo steht eingebettet in der Seite."""
    _logo_hochladen(org)
    admin = make_member(org, ["members.invite"], email="admin@example.org", is_admin=True)
    services.invite_member(org, admin.user, "neu@example.org", [], "")
    treffer = re.search(r"/work/invitation/([^/\s\"<]+)/", str(mail.outbox[-1].body))
    assert treffer is not None
    eingeladen = client_for(UserFactory(email="neu@example.org"))  # type: ignore[no-untyped-call]

    antwort = eingeladen.get(reverse("work:accept_invitation", kwargs={"token": treffer.group(1)}))

    assert antwort.status_code == 200
    assert antwort.context["logo_daten"].startswith("data:image/png;base64,")
    assert "organizations/logos/" not in antwort.content.decode()


def test_briefkopf_liest_das_logo_ueber_das_feld(org: Organization) -> None:
    _logo_hochladen(org)
    briefkopf = OrganizationLetterhead.objects.create(organization=org, name="Standard", header_logo_enabled=True)
    assert _logo_daten(briefkopf) == PNG


def test_bestand_wird_verschluesselt(org: Organization) -> None:
    """Altbestand im Klartext (vor der Umstellung) stellt ``dateien_verschluesseln`` um."""
    name = org.logo.storage.save("organizations/logos/alt.png", ContentFile(PNG))
    Organization.objects.filter(pk=org.pk).update(logo=name, logo_schluessel=None)
    assert Organization.objects.get(pk=org.pk).logo.read() == PNG

    call_command("dateien_verschluesseln", "--feld", "tenants.Organization.logo", stdout=io.StringIO())

    danach = Organization.objects.get(pk=org.pk)
    assert danach.logo_schluessel and _roh(danach).startswith(MAGIE)
    assert danach.logo.read() == PNG
