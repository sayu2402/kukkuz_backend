from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase

from apps.accounts.models import User


class UserModelTests(TestCase):
    def test_custom_user_model_is_migrated(self):
        model = get_user_model()
        self.assertIs(model, User)
        self.assertEqual(model._meta.label, "accounts.User")
        user = model.objects.create_user(
            username="synthetic-user", email="synthetic@example.invalid"
        )
        self.assertFalse(user.has_usable_password())

    def test_relocated_app_preserves_database_identity(self):
        self.assertEqual(apps.get_app_config("accounts").name, "apps.accounts")
        self.assertEqual(User._meta.db_table, "accounts_user")
        self.assertIn("accounts_user", connection.introspection.table_names())
        self.assertIn(
            ("accounts", "0001_initial"),
            MigrationRecorder(connection).applied_migrations(),
        )
