from django.urls import path

from . import views

urlpatterns = [
    path("csrf/", views.CsrfView.as_view(), name="customer-csrf"),
    path("register/", views.RegistrationView.as_view(), name="customer-register"),
    path(
        "verify-email/", views.VerificationView.as_view(), name="customer-verify-email"
    ),
    path(
        "resend-verification/",
        views.SendVerificationView.as_view(),
        name="customer-resend-verification",
    ),
    path("login/", views.LoginView.as_view(), name="customer-login"),
    path("logout/", views.LogoutView.as_view(), name="customer-logout"),
    path("me/", views.ProfileView.as_view(), name="customer-profile"),
    path(
        "change-password/",
        views.ChangePasswordView.as_view(),
        name="customer-change-password",
    ),
    path(
        "forgot-password/",
        views.ForgotPasswordView.as_view(),
        name="customer-forgot-password",
    ),
    path(
        "reset-password/",
        views.ResetPasswordView.as_view(),
        name="customer-reset-password",
    ),
    path(
        "sessions/revoke/",
        views.RevokeSessionsView.as_view(),
        name="customer-revoke-sessions",
    ),
]
