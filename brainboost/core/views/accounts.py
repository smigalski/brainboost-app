from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET

from ..access import has_admin_access
from ..models import CustomUser


@login_required
@require_GET
def admin_accounts(request):
    if not has_admin_access(request.user):
        return redirect("dashboard")

    query = request.GET.get("q", "").strip()[:200]
    role_choices = [
        (CustomUser.Roles.PARENT, "Elternteil"),
        (CustomUser.Roles.STUDENT, "SchülerIn"),
        (CustomUser.Roles.INDEPENDENT_STUDENT, "StudentIn"),
        (CustomUser.Roles.TUTOR, "TutorIn"),
    ]
    role = request.GET.get("role", "")
    if role not in dict(role_choices):
        role = ""

    accounts = CustomUser.objects.all()
    for term in query.split():
        accounts = accounts.filter(
            Q(first_name__icontains=term)
            | Q(last_name__icontains=term)
            | Q(email__icontains=term)
            | Q(username__icontains=term)
            | Q(parent_profile__students__user__first_name__icontains=term)
            | Q(parent_profile__students__user__last_name__icontains=term)
            | Q(parent_profile__students__user__email__icontains=term)
        )
    if role:
        accounts = accounts.filter(role=role)

    accounts = (
        accounts.distinct()
        .select_related("parent_profile", "student_profile")
        .prefetch_related(
            "parent_profile__students__user",
            "student_profile__parents__user",
            "student_profile__assigned_tutors__user",
        )
        .order_by("last_name", "first_name", "email", "pk")
    )
    page = Paginator(accounts, 25).get_page(request.GET.get("page"))
    return render(request, "admin_accounts.html", {
        "query": query,
        "role": role,
        "role_choices": role_choices,
        "page_obj": page,
        "search_querystring": urlencode({"q": query, "role": role}),
    })
