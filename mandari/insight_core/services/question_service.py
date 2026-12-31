# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Service für öffentliche Ratsfragen (Abgeordnetenwatch-Stil).

- Mandatsträger:innen-Erkennung (wer darf gefragt werden?)
- Fraktionszuordnung und Antwortquoten (Person, Kommune, Fraktion)
- Moderations-Workflow (Freischalten, Ablehnen, Antwort freischalten)
- E-Mail-Versand (Verifizierung, Benachrichtigungen, Moderation, Erinnerungen)

Pausiert (``INSIGHT_QUESTIONS_ENABLED``, Standard aus, Issue #734) sind die Ratsfragen eingefroren:
Freischalten und Erinnern ändern nichts, keine Funktion hier verschickt eine Mail. Die Seiten zeigen
die bisherigen Fragen ohne Antwortquoten (``views/questions.py``).

Mails aus Ereignissen (Issue #529): Jeder Schritt, der eine Mail auslöst (eingereicht, bestätigt, freigeschaltet,
beantwortet, Antwort freigeschaltet, Erinnerung aus dem Admin), meldet mit ``INSIGHT_NOTIFICATION_SUBSCRIPTION=aktiv``
nur ein Ereignis ``portal.question.*`` mit der Kennung der Frage, in derselben Transaktion wie die Änderung. Die Mails
versendet dann das Abonnement ``insight.benachrichtigung`` (``benachrichtigung_abonnement``) mit denselben Funktionen;
Name und Adresse der fragenden Person stehen nie im Ereignis. Ohne Schalter versenden die Schritte selbst, wie bisher
erst nach dem Speichern (die Verteiler ``*_melden`` speichern und melden in einer Transaktion und versenden danach).
"""

import logging
from collections import defaultdict
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from . import benachrichtigung

logger = logging.getLogger(__name__)

#: Namen kommunaler Hauptorgane (OParl-Organisationen), deren aktive
#: Mitglieder als Mandatsträger:innen gelten.
COUNCIL_ORG_NAMES = [
    "Rat",
    "Stadtrat",
    "Gemeinderat",
    "Kreistag",
    "Regionalrat",
    "Stadtverordnetenversammlung",
    "Stadtvertretung",
    "Gemeindevertretung",
    "Landschaftsversammlung",
    "Verbandsversammlung",
    "Bezirksvertretung",
]

#: Rollen in Hauptorganen, die Verwaltung/Protokoll statt Mandat bedeuten.
NON_MANDATE_ROLE_HINTS = [
    "dezernent",
    "geschäftsstelle",
    "stadtdirektor",
    "verwaltung",
    "schriftführ",
    "protokoll",
    "zugriff",
    "informationssystem",
    "prüfungsamt",
    "beigeordnet",
    "sachbearbeit",
    "mitarbeiter",
    "referent",
    "gast",
]


def _site_url() -> str:
    return getattr(settings, "SITE_URL", "http://localhost:8000")


def questions_enabled() -> bool:
    """Ratsfragen eingeschaltet? Standard aus: pausiert und eingefroren (Issue #734)."""
    return bool(getattr(settings, "INSIGHT_QUESTIONS_ENABLED", False))


def _paused(action: str) -> bool:
    """Pausiert: ``action`` unterbleibt (mit Protokollzeile), Rückgabe ``True``."""
    if questions_enabled():
        return False
    logger.info("Ratsfragen sind pausiert (INSIGHT_QUESTIONS_ENABLED) – %s unterbleibt.", action)
    return True


# =============================================================================
# Mandat & Fraktion
# =============================================================================


def _faction_org_q(prefix: str = "organization__") -> Q:
    return (
        Q(**{f"{prefix}organization_type__iexact": "Fraktion"})
        | Q(**{f"{prefix}classification__icontains": "fraktion"})
        | Q(**{f"{prefix}name__icontains": "fraktion"})
    )


def _council_org_q(prefix: str = "organization__") -> Q:
    return (
        Q(**{f"{prefix}name__in": COUNCIL_ORG_NAMES})
        | Q(**{f"{prefix}classification__iexact": "Rat"})
        | Q(**{f"{prefix}organization_type__iexact": "Hauptorgan"})
    )


def _active_membership_q() -> Q:
    today = timezone.localdate()
    return Q(end_date__isnull=True) | Q(end_date__gte=today)


def mandate_memberships(person_ref):
    """
    Queryset aktiver Mitgliedschaften, die ein Mandat belegen: Fraktion oder
    Hauptorgan (ohne Verwaltungs-/Protokollrollen). ``person_ref`` kann eine
    Person oder ein OuterRef("pk") sein.
    """
    from hub.ris import selectors as ris_selectors

    faction = _faction_org_q()
    qs = (
        # Nur sichtbare Mitgliedschaften: ohne gelöschte Mitgliedschaften und Gremien und ohne zurückgenommene
        ris_selectors.visible_memberships_of(person_ref)
        .filter(_active_membership_q())
        .filter(faction | _council_org_q())
    )
    for hint in NON_MANDATE_ROLE_HINTS:
        qs = qs.exclude(Q(role__icontains=hint) & ~faction)
    return qs.exclude(Q(role="-") & ~faction)


def is_mandate_holder(person) -> bool:
    """Darf diese Person öffentlich befragt werden?"""
    return mandate_memberships(person).exists()


def mandate_holders_queryset(body):
    """Alle aktuellen Mandatsträger:innen einer Kommune."""
    from hub.ris import selectors as ris_selectors

    return (
        ris_selectors.existing_persons([body])
        .annotate(has_mandate=Exists(mandate_memberships(OuterRef("pk"))))
        .filter(has_mandate=True)
    )


def _faction_memberships() -> Any:
    """
    Laufende, sichtbare Fraktionsmitgliedschaften: ohne gelöschte Mitgliedschaften und Fraktionen und ohne von
    mandari Session zurückgenommene Fraktionen (Issue #841 – vorher erschienen sie als Fraktion der Person).
    """
    from hub.ris import selectors as ris_selectors

    return ris_selectors.visible_memberships().filter(_active_membership_q()).filter(_faction_org_q())


def get_faction(person: Any) -> Any:
    """Aktive Fraktion einer Person (OParlOrganization) oder None."""
    membership = (
        _faction_memberships()
        .filter(person=person)
        .select_related("organization")
        .order_by("organization__name")
        .first()
    )
    return membership.organization if membership else None


def get_faction_map(persons) -> dict:
    """{person_id: OParlOrganization} für viele Personen in einer Abfrage."""
    ids = {p.id for p in persons}
    if not ids:
        return {}
    result = {}
    memberships = (
        _faction_memberships().filter(person_id__in=ids).select_related("organization").order_by("organization__name")
    )
    for m in memberships:
        result.setdefault(m.person_id, m.organization)
    return result


def get_council_role(person) -> str | None:
    """Rolle im Hauptorgan (z. B. „Ratsmitglied“), falls vorhanden."""
    from hub.ris import selectors as ris_selectors

    m = (
        # Nur sichtbare Mitgliedschaften (wie die Fraktion der Person, Issue #841)
        ris_selectors.visible_memberships_of(person)
        .filter(_active_membership_q())
        .filter(_council_org_q())
        .exclude(role__isnull=True)
        .exclude(role="")
        .order_by("organization__name")
        .first()
    )
    return m.role if m else None


# =============================================================================
# Statistiken
# =============================================================================


def _stats_from_questions(questions) -> dict:
    total = len(questions)
    answered = [q for q in questions if q.is_answered]
    open_questions = [q for q in questions if not q.is_answered]
    durations = [q.response_days for q in answered if q.response_days is not None]
    return {
        "total": total,
        "answered": len(answered),
        "open": len(open_questions),
        "rate": round(len(answered) / total * 100) if total else 0,
        "avg_response_days": round(sum(durations) / len(durations)) if durations else None,
        "open_over_14": sum(1 for q in open_questions if q.days_open > 14),
    }


def get_answer_stats(person) -> dict:
    """Antwort-Statistik einer Person (nur veröffentlichte Fragen)."""
    from ..models import PublicQuestion

    questions = list(PublicQuestion.objects.filter(recipient=person, status="published"))
    return _stats_from_questions(questions)


def get_body_stats(body) -> dict:
    """Antwort-Statistik der gesamten Kommune."""
    from ..models import PublicQuestion

    questions = list(PublicQuestion.objects.filter(body=body, status="published"))
    return _stats_from_questions(questions)


def get_faction_ranking(body) -> list[dict]:
    """
    Antwortquote je Fraktion (Abgeordnetenwatch-Stil): alle veröffentlichten
    Fragen der Kommune, gruppiert nach aktiver Fraktion der befragten Person.
    """
    from ..models import PublicQuestion

    questions = list(PublicQuestion.objects.filter(body=body, status="published").select_related("recipient"))
    if not questions:
        return []
    faction_map = get_faction_map([q.recipient for q in questions])
    grouped: dict = defaultdict(list)
    for q in questions:
        org = faction_map.get(q.recipient_id)
        key = org.id if org else None
        grouped[key].append((org, q))

    ranking = []
    for _key, entries in grouped.items():
        org = entries[0][0]
        stats = _stats_from_questions([q for _org, q in entries])
        stats["organization"] = org
        stats["name"] = org.short_name or org.name if org else "Ohne Fraktion"
        stats["persons"] = len({q.recipient_id for _org, q in entries})
        ranking.append(stats)
    ranking.sort(key=lambda r: (-r["rate"], -r["total"], r["name"]))
    return ranking


def get_topic_counts(body) -> list[dict]:
    """Themenbereiche mit Anzahl veröffentlichter Fragen (nur belegte)."""
    from ..models import PublicQuestion

    labels = dict(PublicQuestion.TOPIC_CHOICES)
    rows = (
        PublicQuestion.objects.filter(body=body, status="published")
        .values("topic")
        .annotate(n=Count("id"))
        .order_by("-n", "topic")
    )
    return [{"key": r["topic"], "label": labels.get(r["topic"], r["topic"]), "count": r["n"]} for r in rows]


def get_top_recipients(body, limit: int = 5):
    """Mandatsträger:innen mit den meisten veröffentlichten Fragen, nur mit laufendem Amt (Issue #1560)."""
    from hub.ris import selectors as ris_selectors

    return (
        ris_selectors.public_persons([body])
        .annotate(
            question_count=Count("public_questions", filter=Q(public_questions__status="published")),
            answered_count=Count(
                "public_questions",
                filter=Q(public_questions__status="published", public_questions__answer_status="published"),
            ),
        )
        .filter(question_count__gt=0)
        .order_by("-question_count", "family_name")[:limit]
    )


# =============================================================================
# Moderations-Workflow
# =============================================================================


def publish_question(question, user=None) -> bool:
    """Frage freischalten: veröffentlicht, Ratsmitglied + Fragesteller:in informieren."""
    if question.status != "pending" or _paused("Freischalten einer Frage"):
        return False
    now = timezone.now()
    question.status = "published"
    question.published_at = now
    question.moderated_by = user if getattr(user, "pk", None) else None
    question.moderated_at = now
    freigeschaltet_melden(question, ["status", "published_at", "moderated_by", "moderated_at", "updated_at"])
    return True


def freigeschaltet_melden(question: Any, felder: list[str]) -> None:
    """Frage freigeschaltet speichern, Ratsmitglied und fragende Person informieren (Ereignis oder nach dem
    Speichern selbst)."""
    with transaction.atomic():
        question.save(update_fields=felder)
        if benachrichtigung.frage(benachrichtigung.FRAGE_FREIGESCHALTET, question):
            return
    send_question_notification_to_recipient(question)
    send_question_published_to_questioner(question)


def reject_question(question, user=None, reason: str = "") -> bool:
    if question.status != "pending":
        return False
    question.status = "rejected"
    question.moderated_by = user if getattr(user, "pk", None) else None
    question.moderated_at = timezone.now()
    if reason:
        question.rejection_reason = reason
    question.save(update_fields=["status", "moderated_by", "moderated_at", "rejection_reason", "updated_at"])
    return True


def publish_answer(question) -> bool:
    """Antwort freischalten und Fragesteller:in informieren."""
    if question.answer_status != "pending" or _paused("Freischalten einer Antwort"):
        return False
    question.answer_status = "published"
    antwort_freigeschaltet_melden(question, ["answer_status", "updated_at"])
    return True


def antwort_freigeschaltet_melden(question: Any, felder: list[str]) -> None:
    """Antwort freigeschaltet speichern und die fragende Person informieren (Ereignis oder nach dem Speichern selbst)."""
    with transaction.atomic():
        question.save(update_fields=felder)
        if benachrichtigung.frage(benachrichtigung.ANTWORT_FREIGESCHALTET, question):
            return
    send_answer_notification_to_questioner(question)


def erinnern(question: Any) -> bool:
    """
    Erinnerung an das Ratsmitglied aus dem Admin; ``True``, wenn sie versendet oder als Ereignis angefordert ist. Den
    Zeitpunkt (``reminder_sent_at``) setzt, wer versendet: ohne Abonnement hier, sonst das Abonnement. Das Ereignis
    nennt den Zeitpunkt der letzten Erinnerung beim Anfordern: Geht vor dem Auftrag eine andere raus (täglicher Lauf),
    entfällt diese (:func:`schon_erinnert`).
    """
    if _paused("Erinnerung") or question.status != "published" or question.answer_status != "none":
        return False
    letzte = question.reminder_sent_at.isoformat() if question.reminder_sent_at else None
    with transaction.atomic():
        if benachrichtigung.frage(benachrichtigung.ERINNERUNG, question, reminder_sent_at=letzte):
            return True
    return erinnerung_senden(question)


def schon_erinnert(question: Any, letzte: str | None) -> bool:
    """
    Ist seit dem Anfordern (``letzte``: Zeitpunkt der letzten Erinnerung damals, ISO 8601, ``None`` ohne) schon eine
    Erinnerung rausgegangen, etwa aus dem täglichen Lauf oder aus einem früheren Versuch desselben Auftrags?
    """
    from django.utils.dateparse import parse_datetime

    if question.reminder_sent_at is None:
        return False
    return letzte is None or parse_datetime(letzte) != question.reminder_sent_at


def erinnerung_senden(question: Any, *, idempotency_key: str | None = None) -> bool:
    """Erinnerung versenden und vermerken; ``False``, wenn sie nicht rausging."""
    if not send_answer_reminder(question, idempotency_key=idempotency_key):
        return False
    question.reminder_sent_at = timezone.now()
    question.save(update_fields=["reminder_sent_at"])
    return True


def get_moderator_emails() -> list[str]:
    """Empfänger für Moderations-Hinweise: Einstellung, sonst aktive Superuser (``apps.common.betriebsempfaenger``)."""
    from apps.common import betriebsempfaenger

    return betriebsempfaenger.moderation()


# =============================================================================
# E-Mails
# =============================================================================


def _teil(schluessel: str | None, teil: str) -> str | None:
    """
    Idempotenzschlüssel einer Mail aus dem Schlüssel des Ereignisses (nur aus dem Abonnement). Mit Schlüssel gehen
    Fehler beim Versand an den Auftrag (``fail_silently`` nur ohne), der dann wiederholt wird.
    """
    return f"{schluessel}:{teil}" if schluessel else None


def send_verification_email(question, *, idempotency_key: str | None = None) -> bool:
    """
    Sendet Verifizierungs-E-Mail an Fragesteller:in.

    Gespeichert ist nur der Hash des Bestätigungstokens; ohne frisch erzeugtes Token enthält die Mail
    einen neuen Link.
    """
    from apps.common import mail

    if _paused("Bestätigungsmail"):
        return False
    site_url = _site_url()
    verify_url = f"{site_url}/insight/fragen/verifizieren/{question.token_for_link()}/"

    return mail.send_template(
        kind="insight.fragen",
        subject=f"Bitte bestätigen Sie Ihre Frage an {question.recipient.display_name}",
        template_name="emails/questions/verification",
        context={"question": question, "verify_url": verify_url, "site_url": site_url},
        to=[question.questioner_email],
        idempotency_key=_teil(idempotency_key, "bestaetigung"),
        fail_silently=idempotency_key is None,
    )


def send_question_notification_to_recipient(question, *, idempotency_key: str | None = None) -> bool:
    """Benachrichtigt Ratsmitglied über freigeschaltete Frage."""
    from apps.common import mail

    if _paused("Mail an das Ratsmitglied"):
        return False
    if not question.recipient.email:
        logger.warning(f"Ratsmitglied {question.recipient} hat keine E-Mail-Adresse.")
        return False

    site_url = _site_url()
    return mail.send_template(
        kind="insight.fragen",
        subject=f"Neue Frage von {question.questioner_name}",
        template_name="emails/questions/notification",
        context={
            "question": question,
            "answer_url": f"{site_url}/insight/fragen/antworten/{question.answer_token}/",
            "question_url": f"{site_url}{question.get_absolute_url()}",
            "site_url": site_url,
        },
        to=[question.recipient.email],
        idempotency_key=_teil(idempotency_key, "ratsmitglied"),
        fail_silently=idempotency_key is None,
    )


def send_question_published_to_questioner(question, *, idempotency_key: str | None = None) -> bool:
    """Fragesteller:in: Frage ist jetzt öffentlich (mit Link)."""
    from apps.common import mail

    if _paused("Mail an die Fragesteller:in"):
        return False
    site_url = _site_url()
    return mail.send_template(
        kind="insight.fragen",
        subject=f"Ihre Frage an {question.recipient.display_name} ist jetzt öffentlich",
        template_name="emails/questions/published",
        context={
            "question": question,
            "question_url": f"{site_url}{question.get_absolute_url()}",
            "site_url": site_url,
        },
        to=[question.questioner_email],
        idempotency_key=_teil(idempotency_key, "fragende"),
        fail_silently=idempotency_key is None,
    )


def send_answer_notification_to_questioner(question, *, idempotency_key: str | None = None) -> bool:
    """Benachrichtigt Fragesteller:in über veröffentlichte Antwort."""
    from apps.common import mail

    if _paused("Mail über die Antwort"):
        return False
    site_url = _site_url()
    return mail.send_template(
        kind="insight.fragen",
        subject=f"{question.recipient.display_name} hat Ihre Frage beantwortet",
        template_name="emails/questions/answer_notification",
        context={
            "question": question,
            "question_url": f"{site_url}{question.get_absolute_url()}",
            "site_url": site_url,
        },
        to=[question.questioner_email],
        idempotency_key=_teil(idempotency_key, "fragende"),
        fail_silently=idempotency_key is None,
    )


def send_answer_reminder(question, *, idempotency_key: str | None = None) -> bool:
    """Sendet Erinnerung an Ratsmitglied."""
    from apps.common import mail

    if _paused("Erinnerung"):
        return False
    if not question.recipient.email:
        return False

    site_url = _site_url()
    return mail.send_template(
        kind="insight.fragen",
        subject=f"Erinnerung: Unbeantwortete Frage von {question.questioner_name}",
        template_name="emails/questions/answer_reminder",
        context={
            "question": question,
            "answer_url": f"{site_url}/insight/fragen/antworten/{question.answer_token}/",
            "site_url": site_url,
        },
        to=[question.recipient.email],
        idempotency_key=_teil(idempotency_key, "erinnerung"),
        fail_silently=idempotency_key is None,
    )


def send_moderation_notification(question, kind: str = "question", *, idempotency_key: str | None = None) -> bool:
    """Moderator:innen: neue Frage bzw. neue Antwort wartet auf Freigabe."""
    from apps.common import mail

    if _paused("Moderations-Hinweis"):
        return False
    recipients = get_moderator_emails()
    if idempotency_key:  # aus dem Abonnement: unlesbare Adressen (Tresor) wiederholen statt auslassen
        from apps.common.mail import ereignisse

        ereignisse.lesbar(*recipients)
    recipients = [adresse for adresse in recipients if adresse]
    if not recipients:
        logger.info("Keine Moderations-Empfänger konfiguriert — Hinweis-E-Mail entfällt.")
        return False

    site_url = _site_url()
    if kind == "answer":
        subject = f"Antwort wartet auf Freigabe: {question.subject}"
    else:
        subject = f"Neue Ratsfrage wartet auf Freigabe: {question.subject}"
    return mail.send_template(
        kind="insight.fragen",
        subject=subject,
        template_name="emails/questions/moderation",
        context={
            "question": question,
            "kind": kind,
            "admin_url": f"{site_url}/admin/insight_core/publicquestion/{question.id}/change/",
            "site_url": site_url,
        },
        to=recipients,
        idempotency_key=_teil(idempotency_key, "moderation"),
        fail_silently=idempotency_key is None,
    )


def send_due_reminders(days: int = 14, repeat_days: int = 14, dry_run: bool = False) -> int:
    """
    Erinnert Ratsmitglieder an offene Fragen: erstmals ``days`` Tage nach
    Veröffentlichung, danach alle ``repeat_days`` Tage. Liefert die Anzahl; pausiert immer 0.
    """
    from ..models import PublicQuestion

    if _paused("Erinnerungslauf"):
        return 0

    now = timezone.now()
    due = (
        PublicQuestion.objects.filter(status="published", answer_status="none")
        .filter(published_at__lte=now - timedelta(days=days))
        .filter(Q(reminder_sent_at__isnull=True) | Q(reminder_sent_at__lte=now - timedelta(days=repeat_days)))
        .select_related("recipient")
    )
    count = 0
    for question in due:
        if dry_run:
            count += 1
            continue
        if send_answer_reminder(question):
            question.reminder_sent_at = now
            question.save(update_fields=["reminder_sent_at"])
            count += 1
    return count


def check_rate_limit(email: str, max_per_day: int = 3) -> bool:
    """Prüft ob E-Mail-Adresse das Tageslimit überschritten hat."""
    from ..models import PublicQuestion

    today_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    count = PublicQuestion.objects.filter(questioner_email__iexact=email, created_at__gte=today_start).count()
    return count < max_per_day


# --- Fragen und Antworten speichern (ohne Anmeldung, bestätigt über Links per E-Mail) -----------------------------
# Bürgerfragen gehören dem Bürgerportal, nicht einem Mandanten; sie laufen nicht über die Befehlsschicht, werden aber
# nur hier geschrieben, nie in den Views (Kennzahl K9). Drosselung und Formular prüft die View vorher.


def frage_einreichen(form: Any, recipient: Any) -> Any:
    """Frage aus dem Formular an ein Ratsmitglied speichern; sie wartet auf die Bestätigung aus dem Postfach, um die
    eine Mail mit Link bittet."""
    question = form.save(commit=False)
    question.recipient = recipient
    question.body = recipient.body
    question.status = "unverified"
    question.issue_token()
    eingereicht_melden(question)
    return question


def eingereicht_melden(question: Any) -> None:
    """Neue Frage speichern und um Bestätigung bitten (Ereignis oder nach dem Speichern selbst). Das Abonnement stellt
    einen eigenen Link aus (``bestaetigungslink_ausstellen``)."""
    with transaction.atomic():
        question.save()
        if benachrichtigung.frage(benachrichtigung.FRAGE_EINGEREICHT, question):
            return
    send_verification_email(question)


def bestaetigungslink_ausstellen(question: Any, schluessel: str) -> None:
    """
    Link zur Bestätigung für die Mail aus dem Abonnement: Gespeichert ist nur der Hash des Tokens aus der Anfrage,
    deshalb ein neues Token. Es ist aus dem Schlüssel des Ereignisses abgeleitet: Ein wiederholter Auftrag stellt
    dasselbe aus, der Link in der (vom Postausgang nur einmal angenommenen) Mail bleibt gültig.
    """
    import base64

    from django.utils.crypto import salted_hmac

    roh = salted_hmac("insight.ratsfrage.bestaetigung", schluessel, algorithm="sha256").digest()
    question.issue_token(base64.urlsafe_b64encode(roh).decode().rstrip("="))
    question.save(update_fields=[question.token_field])


def frage_bestaetigen(question: Any) -> None:
    """Bestätigung aus dem Postfach: Die Frage geht in die Moderation, die davon erfährt."""
    question.status = "pending"
    zur_moderation_melden(question, "question", ["status", "updated_at"])


def antwort_einreichen(question: Any, text: str) -> None:
    """Antwort des Ratsmitglieds über den Link aus der Mail; sie geht in die Moderation, die davon erfährt."""
    question.answer_text = text
    question.answered_at = timezone.now()
    question.answer_status = "pending"
    zur_moderation_melden(question, "answer", ["answer_text", "answered_at", "answer_status", "updated_at"])


def zur_moderation_melden(question: Any, kind: str, felder: list[str]) -> None:
    """Neue Frage (``question``) bzw. Antwort (``answer``) speichern; sie wartet auf Freigabe: Moderation informieren
    (Ereignis oder nach dem Speichern selbst)."""
    typ = benachrichtigung.FRAGE_BESTAETIGT if kind == "question" else benachrichtigung.ANTWORT_EINGEREICHT
    with transaction.atomic():
        question.save(update_fields=felder)
        if benachrichtigung.frage(typ, question):
            return
    send_moderation_notification(question, kind=kind)
