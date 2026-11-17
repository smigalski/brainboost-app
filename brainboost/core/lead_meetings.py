"""Calendar exports for introductory meetings in the lead centre."""

from datetime import date, datetime, timedelta, timezone as datetime_timezone

from django.utils import timezone

from .models import Lead


MEETING_DURATION_MINUTES = 30

LEAD_FIELD_LABELS = {
    "id": "Lead-ID", "role": "Rolle", "name": "Name", "email": "E-Mail",
    "phone": "Telefon", "preferred_contact": "Bevorzugte Kontaktart",
    "postal_code": "PLZ", "street": "Straße", "preferred_weekdays": "Bevorzugte Wochentage",
    "subject": "Fächer", "grade": "Klassenstufe", "tutoring_type": "Unterrichtsform",
    "goal": "Ziel", "urgency": "Dringlichkeit", "message": "Nachricht",
    "status": "Status", "internal_notes": "Interne Notizen", "contacted_at": "Kontaktiert am",
    "appointment_at": "Kennenlerngespräch", "last_status_change_at": "Letzter Statuswechsel",
    "waitlisted_at": "Auf Warteliste seit", "waitlist_previous_tutor_status": "TutorInnen-Status vor Warteliste",
    "follow_up_date": "Follow-up-Datum", "follow_up_done": "Follow-up erledigt",
    "source": "Quelle", "campaign": "Kampagne", "utm_source": "UTM-Quelle",
    "utm_medium": "UTM-Medium", "utm_campaign": "UTM-Kampagne", "utm_content": "UTM-Inhalt",
    "utm_term": "UTM-Suchbegriff", "referrer": "Verweisende Seite",
    "landing_page_path": "Einstiegsseite", "initial_querystring": "Ursprüngliche URL-Parameter",
    "privacy_consent": "Datenschutzzustimmung", "education_status": "Ausbildungsstatus",
    "teaching_subjects": "Angebotene Fächer", "teaching_grades": "Angebotene Klassenstufen",
    "weekly_availability": "Wöchentliche Verfügbarkeit", "experience_level": "Erfahrung",
    "motivation": "Motivation", "converted_tutor": "Verknüpfte TutorIn",
    "converted_parent": "Verknüpftes Elternkonto", "converted_student": "Verknüpftes Lernprofil",
    "created_at": "Anfrage erstellt am", "updated_at": "Zuletzt aktualisiert am",
}


def lead_meeting_details(lead, meeting_at):
    """All lead fields for the internal mail/calendar, never the external invite."""
    details = []
    for field in lead._meta.concrete_fields:
        name = field.name
        value = getattr(lead, name)
        if name == "appointment_at":
            value = meeting_at
        elif name == "status":
            value = Lead.Status.APPOINTMENT_PLANNED.label
        elif name == "preferred_weekdays":
            value = lead.preferred_weekdays_display
        elif field.choices:
            value = getattr(lead, f"get_{name}_display")()
        if isinstance(value, datetime):
            value = timezone.localtime(value).strftime("%d.%m.%Y %H:%M %Z")
        elif isinstance(value, date):
            value = value.strftime("%d.%m.%Y")
        elif isinstance(value, bool):
            value = "Ja" if value else "Nein"
        elif field.is_relation and value is not None:
            value = f"{value} (ID: {value.pk})"
        details.append((LEAD_FIELD_LABELS.get(name, str(field.verbose_name)), str(value) if value not in (None, "") else "–"))
    return details


def _escape_calendar_text(value):
    return str(value).replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def _fold_calendar_line(line):
    """RFC 5545: at most 75 UTF-8 octets per physical line, including folding space."""
    folded = []
    current = ""
    for character in line:
        if len((current + character).encode("utf-8")) > 75:
            folded.append(current)
            current = " "
        current += character
    folded.append(current)
    return "\r\n".join(folded)


def meeting_calendar(lead, meeting_at, meeting_url, description, *, stamp=None, include_lead_name=True):
    stamp = stamp or timezone.now()
    start = meeting_at.astimezone(datetime_timezone.utc)
    end = start + timedelta(minutes=MEETING_DURATION_MINUTES)

    def utc_stamp(value):
        return value.astimezone(datetime_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    # Stable UID identifies the same conversation when a new time is exported.
    # Sequence uses export time; this is an importable file, not an RSVP invitation.
    summary = "BrainBoost: Kennenlerngespräch"
    if include_lead_name:
        summary += " mit " + lead.name
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//BrainBoost//Lead Meetings//DE",
        "CALSCALE:GREGORIAN", "BEGIN:VEVENT",
        f"UID:lead-meeting-{lead.pk}@nachhilfe-brainboost.de",
        f"DTSTAMP:{utc_stamp(stamp)}", f"LAST-MODIFIED:{utc_stamp(stamp)}",
        f"SEQUENCE:{int(stamp.timestamp())}",
        f"DTSTART:{utc_stamp(start)}", f"DTEND:{utc_stamp(end)}",
        f"SUMMARY:{_escape_calendar_text(summary)}",
        f"DESCRIPTION:{_escape_calendar_text(description)}",
        f"LOCATION:{_escape_calendar_text(meeting_url)}",
        "CLASS:PRIVATE", "STATUS:CONFIRMED", "TRANSP:OPAQUE",
        "END:VEVENT", "END:VCALENDAR",
    ]
    return "\r\n".join(_fold_calendar_line(line) for line in lines) + "\r\n"
