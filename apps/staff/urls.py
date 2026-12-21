from django.urls import path

from . import views

app_name = "staff"
urlpatterns = [
    path("csrf/", views.CsrfView.as_view(), name="csrf"),
    path("login/", views.LoginView.as_view(), name="login"),
    path("enrollment/", views.EnrollmentView.as_view(), name="enrollment"),
    path("enrollment/confirm/", views.ConfirmEnrollmentView.as_view(), name="confirm"),
    path("mfa/recover/", views.RecoveryView.as_view(), name="recover"),
    path("me/", views.MeView.as_view(), name="me"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("sessions/revoke/", views.RevokeView.as_view(), name="revoke"),
    path("identities/", views.DirectoryView.as_view(), name="directory"),
    path(
        "identities/<uuid:staff_id>/",
        views.ChangeAccessView.as_view(),
        name="change-access",
    ),
    path(
        "identities/<uuid:staff_id>/invite/",
        views.ReissueInviteView.as_view(),
        name="reissue",
    ),
    path("audit/", views.AuditView.as_view(), name="audit"),
    path(
        "identities/<uuid:staff_id>/sessions/revoke/",
        views.RevokeStaffSessionsView.as_view(),
        name="revoke-staff-sessions",
    ),
]
