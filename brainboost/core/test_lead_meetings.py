from datetime import datetime, timedelta, timezone as datetime_timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from .lead_meetings import lead_meeting_details, meeting_calendar
from .models import CustomUser, Lead, TutorProfile
from .views.leads import _send_lead_meeting_invitation


def calendar_lines(message):
    attachment = message.attachments[0]
    assert attachment.filename.endswith('.ics')
    assert attachment.mimetype == 'text/calendar'
    return attachment.content.replace('\r\n ', '').split('\r\n')


@override_settings(
    MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}},
    DEFAULT_FROM_EMAIL="BrainBoost <brainboost@example.com>",
    LEAD_NOTIFICATION_EMAIL="team@example.com, office@example.com",
    LEAD_MEETING_BBB_URL="https://bbb.example.com/kennenlernen",
    APP_BASE_URL="https://app.example.com",
    TIME_ZONE="Europe/Berlin",
)
class LeadMeetingCalendarTests(TestCase):
    def setUp(self):
        self.lead = Lead.objects.create(
            role=Lead.Role.PARENT, name="Maria Muster", email="maria@example.com",
            phone="0176123456", preferred_contact=Lead.PreferredContact.EMAIL,
            subject="Mathe", grade="8", goal="Prüfung", urgency="Ab jetzt",
            tutoring_type=Lead.TutoringType.BOTH, postal_code="38100", street="Musterstraße",
            preferred_weekdays=[Lead.Weekday.MONDAY, Lead.Weekday.FRIDAY],
            message="Nachricht aus der Anfrage", internal_notes="Nur für das BrainBoost-Team",
            source="website", utm_campaign="Herbst", motivation="Motivationsangabe",
            education_status=Lead.EducationStatus.STUDENT,
            weekly_availability="Montags nachmittags", teaching_subjects="Physik",
            teaching_grades="Oberstufe", experience_level=Lead.ExperienceLevel.SOME,
            privacy_consent=True, status=Lead.Status.CONTACTED,
        )
        self.meeting_at = datetime(2027, 1, 12, 15, 0, tzinfo=ZoneInfo('Europe/Berlin'))

    def test_external_and_each_internal_recipient_get_a_calendar_attachment(self):
        failed = _send_lead_meeting_invitation(self.lead, self.meeting_at)
        self.assertEqual(failed, [])
        self.assertEqual([message.to for message in mail.outbox], [
            ['maria@example.com'], ['team@example.com'], ['office@example.com'],
        ])
        for message in mail.outbox:
            with self.subTest(recipient=message.to):
                lines = calendar_lines(message)
                self.assertIn('BEGIN:VCALENDAR', lines)
                self.assertIn('BEGIN:VEVENT', lines)
                self.assertIn('DTSTART:20270112T140000Z', lines)
                self.assertIn('DTEND:20270112T143000Z', lines)
                self.assertIn('LOCATION:https://bbb.example.com/kennenlernen', lines)
                self.assertIn('Kalenderdatei (.ics)', message.body)
                self.assertIn('Google Kalender', message.body)
                self.assertIn('Apple Kalender', message.body)
                self.assertIn('Kalenderdatei (.ics)', message.alternatives[0].content)
                mime_calendars = [part for part in message.message().walk() if part.get_content_type() == 'text/calendar']
                self.assertEqual(len(mime_calendars), 1)
                self.assertEqual(mime_calendars[0].get_content_disposition(), 'attachment')

    def test_all_lead_fields_are_in_internal_details_and_private_data_stays_internal(self):
        _send_lead_meeting_invitation(self.lead, self.meeting_at)
        details = lead_meeting_details(self.lead, self.meeting_at)
        self.assertEqual(len(details), len(self.lead._meta.concrete_fields))
        external = mail.outbox[0]
        internal = mail.outbox[1]
        internal_calendar = '\n'.join(calendar_lines(internal))
        for value in ('0176123456', 'Prüfung', 'Musterstraße', 'Montag, Freitag', 'Herbst',
                      'Motivationsangabe', 'Physik', 'Oberstufe', 'Nachricht aus der Anfrage',
                      'Nur für das BrainBoost-Team', 'https://app.example.com/admins/leads/'):
            with self.subTest(value=value):
                self.assertNotIn(value, internal.body)
                self.assertNotIn(value, internal.alternatives[0].content)
                self.assertIn(value.replace(',', '\\,'), internal_calendar)
        self.assertIn('Status: Termin geplant', internal_calendar)
        self.assertIn('12.01.2027 15:00 CET', internal_calendar)
        self.assertNotIn('Nur für das BrainBoost-Team', external.body)
        self.assertNotIn('Nur für das BrainBoost-Team', external.alternatives[0].content)
        self.assertNotIn('Nur für das BrainBoost-Team', '\n'.join(calendar_lines(external)))
        self.assertNotIn('Herbst', '\n'.join(calendar_lines(external)))
        for message in mail.outbox:
            for value in (self.lead.name, self.lead.email, self.lead.phone):
                self.assertNotIn(value, message.subject)
                self.assertNotIn(value, message.body)
                self.assertNotIn(value, message.alternatives[0].content)
        self.assertNotIn(self.lead.name, '\n'.join(calendar_lines(external)))
        self.assertNotIn('Rolle:', '\n'.join(calendar_lines(external)))

    def test_converted_tutor_receives_invite_at_current_account_email(self):
        user = CustomUser.objects.create_user(username='current_tutor', email='current@example.com', role=CustomUser.Roles.TUTOR)
        self.lead.role = Lead.Role.TUTOR
        self.lead.converted_tutor = TutorProfile.objects.create(user=user)
        self.lead.save()
        _send_lead_meeting_invitation(self.lead, self.meeting_at)
        self.assertEqual(mail.outbox[0].to, ['current@example.com'])
        self.assertNotIn('current@example.com', mail.outbox[1].body)
        self.assertIn('current@example.com', '\n'.join(calendar_lines(mail.outbox[1])))

    def test_reschedule_keeps_uid_and_changes_time_and_revision(self):
        with patch('core.views.leads.timezone.now', return_value=datetime(2026, 10, 16, tzinfo=datetime_timezone.utc)):
            _send_lead_meeting_invitation(self.lead, self.meeting_at)
        original = calendar_lines(mail.outbox[0])
        with patch('core.views.leads.timezone.now', return_value=datetime(2026, 10, 17, tzinfo=datetime_timezone.utc)):
            _send_lead_meeting_invitation(self.lead, self.meeting_at + timedelta(days=1), is_rescheduled=True)
        changed = calendar_lines(mail.outbox[3])
        property_value = lambda lines, name: next(line for line in lines if line.startswith(name + ':'))
        self.assertEqual(property_value(original, 'UID'), property_value(changed, 'UID'))
        self.assertNotEqual(property_value(original, 'SEQUENCE'), property_value(changed, 'SEQUENCE'))
        self.assertIn('DTSTART:20270113T140000Z', changed)
        self.assertIn('Neuer Termin', mail.outbox[3].subject)
        self.assertIn('verschoben', mail.outbox[4].body)

    def test_summer_and_winter_clock_change_are_exported_as_unambiguous_utc(self):
        for start, expected in (
            (datetime(2027, 7, 12, 15, tzinfo=ZoneInfo('Europe/Berlin')), 'DTSTART:20270712T130000Z'),
            (datetime(2026, 10, 25, 2, 30, tzinfo=ZoneInfo('Europe/Berlin'), fold=1), 'DTSTART:20261025T013000Z'),
        ):
            with self.subTest(start=start):
                self.assertIn(expected, meeting_calendar(self.lead, start, 'https://bbb.example.com', 'Test'))

    def test_long_unicode_text_is_folded_by_octets_and_cannot_inject_calendar_properties(self):
        self.lead.name = 'Müller, Test; ' + '🧠ä' * 80 + '\r\nATTENDEE:mailto:other@example.com'
        description = 'Zeile 1\nZeile 2, mit; Zeichen\\ und Umlauten äöü ' * 40
        content = meeting_calendar(self.lead, self.meeting_at, 'https://bbb.example.com', description)
        for line in content.split('\r\n'):
            self.assertLessEqual(len(line.encode('utf-8')), 75)
        unfolded = content.replace('\r\n ', '')
        self.assertEqual(unfolded.count('BEGIN:VEVENT'), 1)
        self.assertNotIn('\r\nATTENDEE:', unfolded)
        self.assertIn('Müller\\, Test\\;', unfolded)
        self.assertIn('Zeile 1\\nZeile 2\\, mit\\; Zeichen\\\\', unfolded)
        self.assertTrue(content.endswith('\r\n'))

    def test_meeting_duration_remains_thirty_minutes_across_clock_change(self):
        start = datetime(2026, 10, 25, 2, 45, tzinfo=ZoneInfo('Europe/Berlin'), fold=0)
        content = meeting_calendar(self.lead, start, 'https://bbb.example.com', 'Test')
        self.assertIn('DTSTART:20261025T004500Z', content)
        self.assertIn('DTEND:20261025T011500Z', content)

    def test_internal_failure_does_not_undo_successful_external_invitation(self):
        original_send = mail.EmailMultiAlternatives.send
        def send(message, *args, **kwargs):
            if message.to == ['team@example.com']:
                raise RuntimeError('internal transport failure')
            return original_send(message, *args, **kwargs)
        staff = CustomUser.objects.create_user(username='meeting_staff', is_staff=True)
        self.client.force_login(staff)
        with patch('core.views.leads.EmailMultiAlternatives.send', new=send):
            response = self.client.post(reverse('lead_update_status', args=[self.lead.pk]), {
                'status': Lead.Status.APPOINTMENT_PLANNED,
                'appointment_at': self.meeting_at.strftime('%Y-%m-%dT%H:%M'),
            }, follow=True)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.status, Lead.Status.APPOINTMENT_PLANNED)
        self.assertEqual(self.lead.appointment_at, self.meeting_at)
        self.assertContains(response, 'internen Versand nachholen')
        self.assertEqual([message.to for message in mail.outbox], [['maria@example.com'], ['office@example.com']])

    def test_external_failure_sends_no_internal_confirmation(self):
        with patch('core.views.leads.EmailMultiAlternatives.send', return_value=0):
            with self.assertRaisesMessage(RuntimeError, 'email_send_failed'):
                _send_lead_meeting_invitation(self.lead, self.meeting_at)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(LEAD_NOTIFICATION_EMAIL='team@example.com, team@example.com')
    def test_duplicate_operator_addresses_only_receive_one_copy(self):
        _send_lead_meeting_invitation(self.lead, self.meeting_at)
        self.assertEqual(len(mail.outbox), 2)

    def test_multiline_lead_name_does_not_break_internal_mail_headers(self):
        self.lead.name = 'Maria\r\nMuster'
        self.assertEqual(_send_lead_meeting_invitation(self.lead, self.meeting_at), [])
        self.assertEqual(len(mail.outbox), 3)
        self.assertNotIn('Maria', mail.outbox[1].subject)
