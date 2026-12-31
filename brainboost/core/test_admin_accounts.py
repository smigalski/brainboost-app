from datetime import timedelta
from html.parser import HTMLParser
import re
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.tokens import default_token_generator
from django.contrib.messages import get_messages
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import resolve, reverse
from django.utils.http import urlsafe_base64_decode

from .models import CustomUser, Lead, ParentProfile, StudentProfile, TutorProfile


class AccountPageParser(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.links = []
        self.forms = []
        self.current_form = None
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and "href" in attrs:
            self.links.append(attrs["href"])
        elif tag == "form":
            self.current_form = {**attrs, "inputs": {}}
            self.forms.append(self.current_form)
        elif tag == "input" and self.current_form is not None and "name" in attrs:
            self.current_form["inputs"][attrs["name"]] = attrs.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.current_form = None


@override_settings(
    MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}},
    DEFAULT_FROM_EMAIL="BrainBoost <sender@example.com>",
)
class AdminAccountSearchTests(TestCase):
    def setUp(self):
        self.staff = CustomUser.objects.create_user(
            username="accounts_admin", first_name="Heidi", last_name="Verwaltung",
            email="admin@example.com", role=CustomUser.Roles.TUTOR, is_staff=True,
        )
        self.staff_profile = TutorProfile.objects.create(user=self.staff)
        self.other_tutor_user = CustomUser.objects.create_user(
            username="accounts_other_tutor", first_name="Nora", last_name="Tutorin",
            email="nora.tutorin@example.com", role=CustomUser.Roles.TUTOR,
        )
        self.other_tutor = TutorProfile.objects.create(user=self.other_tutor_user)
        self.mother = CustomUser.objects.create_user(
            username="mutter_4711", first_name="Mara", last_name="Sommer",
            email="mara.sommer@example.com", role=CustomUser.Roles.PARENT,
        )
        self.parent = ParentProfile.objects.create(user=self.mother)
        self.child_user = CustomUser.objects.create_user(
            username="kind_9821", first_name="Sina", last_name="Beispielkind",
            email="sina.kind@example.com", role=CustomUser.Roles.STUDENT,
        )
        self.child = StudentProfile.objects.create(
            user=self.child_user, created_by_tutor=self.other_tutor,
        )
        self.child.parents.add(self.parent)
        self.child.assigned_tutors.add(self.other_tutor)
        self.independent_user = CustomUser.objects.create_user(
            username="accounts_independent", first_name="Alex", last_name="Studium",
            email="alex.studium@example.com", role=CustomUser.Roles.INDEPENDENT_STUDENT,
        )
        StudentProfile.objects.create(user=self.independent_user)
        self.client.force_login(self.staff)

    def search(self, **params):
        return self.client.get(reverse("admin_accounts"), params)

    def result_ids(self, response):
        return [account.pk for account in response.context["page_obj"].object_list]

    def parsed_page(self, response):
        return AccountPageParser(response.content.decode())

    def resend_url(self, user=None):
        return reverse("resend_set_password_email", args=[(user or self.mother).pk])

    def invitation_forms(self, response):
        actions = {self.resend_url(account) for account in response.context["page_obj"].object_list}
        return [
            form for form in self.parsed_page(response).forms
            if form.get("method", "").lower() == "post" and form.get("action") in actions
        ]

    def test_staff_can_find_unassigned_parent_without_a_lead(self):
        self.assertFalse(Lead.objects.exists())
        self.assertFalse(self.child.assigned_tutors.filter(pk=self.staff_profile.pk).exists())

        response = self.search(q=self.mother.email)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.result_ids(response), [self.mother.pk])
        self.assertContains(response, self.mother.get_full_name())
        self.assertContains(response, self.mother.email)
        self.assertTrue(any(
            form.get("method", "").lower() == "post" and form.get("action") == self.resend_url()
            for form in self.parsed_page(response).forms
        ))

    def test_name_email_and_username_search_are_case_insensitive(self):
        for query in ("MARA", "SOMMER", "MARA.SOMMER@EXAMPLE.COM", "MUTTER_4711"):
            with self.subTest(query=query):
                response = self.search(q=query, role=CustomUser.Roles.PARENT)
                self.assertEqual(self.result_ids(response), [self.mother.pk])

    def test_all_search_words_must_match_in_any_order(self):
        for query in ("Mara Sommer", "  SOMMER   mara  "):
            with self.subTest(query=query):
                self.assertEqual(self.result_ids(self.search(q=query)), [self.mother.pk])

        self.assertEqual(self.result_ids(self.search(q="Mara Studium")), [])

    def test_parent_can_be_found_by_linked_child_name_or_email(self):
        for query in ("SINA BEISPIELKIND", "SINA.KIND@EXAMPLE.COM"):
            with self.subTest(query=query):
                response = self.search(q=query, role=CustomUser.Roles.PARENT)
                self.assertEqual(self.result_ids(response), [self.mother.pk])

    def test_multiple_matching_children_do_not_duplicate_parent_results(self):
        second_child = StudentProfile.objects.create(user=CustomUser.objects.create_user(
            username="kind_9822", first_name="Lena", last_name="Beispielkind",
            role=CustomUser.Roles.STUDENT,
        ))
        second_child.parents.add(self.parent)

        response = self.search(q="Beispielkind", role=CustomUser.Roles.PARENT)

        self.assertEqual(self.result_ids(response), [self.mother.pk])
        self.assertEqual(response.context["page_obj"].paginator.count, 1)

    def test_role_filter_supports_every_account_role(self):
        for role, _label in CustomUser.Roles.choices:
            with self.subTest(role=role):
                response = self.search(role=role)
                self.assertSetEqual(
                    set(self.result_ids(response)),
                    set(CustomUser.objects.filter(role=role).values_list("pk", flat=True)),
                )

    def test_unknown_role_is_ignored(self):
        response = self.search(role="not-a-role")

        self.assertSetEqual(
            set(self.result_ids(response)), set(CustomUser.objects.values_list("pk", flat=True)),
        )

    def test_search_with_no_results_shows_no_invitation_form(self):
        response = self.search(q="unbekanntes-konto-7654321")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.result_ids(response), [])
        self.assertFalse(self.invitation_forms(response))

    def test_pagination_and_invitation_return_path_keep_search_and_role(self):
        CustomUser.objects.bulk_create([
            CustomUser(
                username=f"pagination_parent_{index}", first_name="Suchfamilie",
                last_name=f"Person {index:02d}", email=f"familie{index}@example.com",
                role=CustomUser.Roles.PARENT, password="!not-set",
            )
            for index in range(30)
        ])
        params = {"q": "Suchfamilie", "role": CustomUser.Roles.PARENT}
        first_page = self.search(**params)
        second_page = self.search(**params, page=2)

        self.assertEqual(len(self.result_ids(first_page)), 25)
        self.assertEqual(len(self.result_ids(second_page)), 5)
        self.assertTrue(set(self.result_ids(first_page)).isdisjoint(self.result_ids(second_page)))
        self.assertEqual(first_page.context["page_obj"].paginator.count, 30)
        for response, target_page in ((first_page, "2"), (second_page, "1")):
            with self.subTest(target_page=target_page):
                parsed = self.parsed_page(response)
                self.assertTrue(any(
                    parse_qs(urlsplit(link).query) == {
                        "q": ["Suchfamilie"], "role": [CustomUser.Roles.PARENT], "page": [target_page],
                    }
                    for link in parsed.links
                ))
                post_forms = self.invitation_forms(response)
                self.assertTrue(post_forms)
                for form in post_forms:
                    next_url = urlsplit(form["inputs"]["next"])
                    self.assertEqual(next_url.path, reverse("admin_accounts"))
                    query = parse_qs(next_url.query)
                    self.assertEqual(query["q"], ["Suchfamilie"])
                    self.assertEqual(query["role"], [CustomUser.Roles.PARENT])
                    self.assertEqual(query.get("page", ["1"]), [str(response.context["page_obj"].number)])

    def test_admin_hub_and_workspace_navigation_link_to_account_search(self):
        search_url = reverse("admin_accounts")
        self.assertEqual(search_url, "/admins/konten/")
        for route in ("admin_tasks", "lead_dashboard", "campaign_link_builder", "meta_ads_guide"):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertContains(response, f'href="{search_url}"')

    def test_regular_tutor_and_parent_cannot_search_or_send_invitations(self):
        for user in (self.other_tutor_user, self.mother):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                response = self.search(q=self.mother.email)
                self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
                response = self.client.post(self.resend_url())
                self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)

    def test_anonymous_users_are_sent_to_login_for_search_and_invitation(self):
        self.client.logout()
        for method, url in ((self.client.get, reverse("admin_accounts")), (self.client.post, self.resend_url())):
            with self.subTest(url=url):
                response = method(url)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(urlsplit(response.url).path, reverse("login"))
                self.assertEqual(parse_qs(urlsplit(response.url).query)["next"], [url])
        self.assertEqual(len(mail.outbox), 0)

    def test_superuser_can_search_and_send_without_staff_flag(self):
        superuser = CustomUser.objects.create_user(
            username="accounts_superuser", role=CustomUser.Roles.TUTOR,
            is_superuser=True, is_staff=False,
        )
        self.client.force_login(superuser)

        self.assertEqual(self.result_ids(self.search(q=self.mother.email)), [self.mother.pk])
        response = self.client.post(self.resend_url())

        self.assertEqual(response.status_code, 302)
        self.assertEqual([message.to for message in mail.outbox], [[self.mother.email]])

    def test_search_is_read_only_and_get_does_not_send_an_invitation(self):
        self.assertEqual(self.client.post(reverse("admin_accounts")).status_code, 405)
        self.assertEqual(self.client.get(self.resend_url()).status_code, 302)
        self.assertEqual(len(mail.outbox), 0)

    def test_resend_replaces_expired_link_without_creating_or_reassigning_accounts(self):
        expired_at = default_token_generator._now() - timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT + 1)
        with patch.object(default_token_generator, "_now", return_value=expired_at):
            expired_token = default_token_generator.make_token(self.mother)
        self.assertFalse(default_token_generator.check_token(self.mother, expired_token))
        self.assertFalse(self.mother.has_usable_password())
        initial_password = self.mother.password
        before_counts = {
            model: model.objects.count()
            for model in (CustomUser, ParentProfile, StudentProfile, TutorProfile, Lead)
        }
        before_parents = set(self.child.parents.values_list("pk", flat=True))
        before_tutors = set(self.child.assigned_tutors.values_list("pk", flat=True))
        return_url = reverse("admin_accounts") + "?" + urlencode({"q": "Sommer", "role": "parent"})

        response = self.client.post(self.resend_url(), {"next": return_url})

        self.assertRedirects(response, return_url, fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.mother.email])
        self.assertTrue(mail.outbox[0].alternatives)
        links = re.findall(r"https?://[^\s<>]+", mail.outbox[0].body)
        setup_links = [link for link in links if "/passwort/setzen/" in link]
        self.assertEqual(len(setup_links), 1)
        resolved = resolve(urlsplit(setup_links[0]).path)
        self.assertEqual(resolved.url_name, "password_reset_confirm")
        self.assertEqual(int(urlsafe_base64_decode(resolved.kwargs["uidb64"])), self.mother.pk)
        self.assertTrue(default_token_generator.check_token(self.mother, resolved.kwargs["token"]))
        self.assertNotEqual(resolved.kwargs["token"], expired_token)
        setup_response = Client().get(urlsplit(setup_links[0]).path, follow=True)
        self.assertEqual(setup_response.status_code, 200)
        self.assertTrue(setup_response.context["validlink"])
        for model, count in before_counts.items():
            with self.subTest(model=model.__name__):
                self.assertEqual(model.objects.count(), count)
        self.child.refresh_from_db()
        self.mother.refresh_from_db()
        self.assertEqual(self.mother.password, initial_password)
        self.assertEqual(self.child.created_by_tutor_id, self.other_tutor.pk)
        self.assertSetEqual(set(self.child.parents.values_list("pk", flat=True)), before_parents)
        self.assertSetEqual(set(self.child.assigned_tutors.values_list("pk", flat=True)), before_tutors)
        self.assertTrue(any(
            message.level == messages.SUCCESS and "erneut" in str(message)
            for message in get_messages(response.wsgi_request)
        ))

    def test_admin_can_resend_to_all_account_roles(self):
        for user in (self.mother, self.child_user, self.independent_user, self.other_tutor_user):
            with self.subTest(role=user.role):
                response = self.client.post(self.resend_url(user))
                self.assertEqual(response.status_code, 302)
                self.assertEqual(mail.outbox[-1].to, [user.email])
        self.assertEqual(len(mail.outbox), 4)

    def test_missing_email_and_inactive_accounts_are_not_sent_invitations(self):
        no_email = CustomUser.objects.create_user(username="accounts_no_email", role=CustomUser.Roles.PARENT)
        inactive = CustomUser.objects.create_user(
            username="accounts_inactive", email="inactive@example.com",
            role=CustomUser.Roles.PARENT, is_active=False,
        )
        for user in (no_email, inactive):
            with self.subTest(username=user.username):
                response = self.client.post(self.resend_url(user))
                self.assertEqual(response.status_code, 302)
                self.assertTrue(any(
                    message.level == messages.ERROR for message in get_messages(response.wsgi_request)
                ))
        self.assertEqual(len(mail.outbox), 0)

    @patch("core.views.profiles._send_set_password_email", side_effect=RuntimeError("private SMTP server detail"))
    def test_mail_failure_shows_general_error_without_exception_details(self, send):
        return_url = reverse("admin_accounts") + "?q=Sommer&role=parent"

        response = self.client.post(self.resend_url(), {"next": return_url})

        self.assertRedirects(response, return_url, fetch_redirect_response=False)
        send.assert_called_once()
        feedback = " ".join(str(message) for message in get_messages(response.wsgi_request))
        self.assertIn("Passwort-Mail konnte nicht erneut versendet werden", feedback)
        self.assertNotIn("private SMTP server detail", feedback)
        self.assertNotIn("RuntimeError", feedback)
        self.assertEqual(len(mail.outbox), 0)

    def test_external_return_urls_are_replaced_with_dashboard(self):
        for next_url in ("https://evil.example/redirect", "//evil.example/redirect"):
            with self.subTest(next_url=next_url):
                response = self.client.post(self.resend_url(), {"next": next_url})
                self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)

    def test_resend_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        response = client.get(reverse("admin_accounts"), {"q": self.mother.email})
        invitation_form = next(
            form for form in self.parsed_page(response).forms
            if form.get("action") == self.resend_url()
        )

        self.assertEqual(client.post(self.resend_url()).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)
        response = client.post(self.resend_url(), invitation_form["inputs"])
        self.assertEqual(response.status_code, 302)
        self.assertEqual([message.to for message in mail.outbox], [[self.mother.email]])
