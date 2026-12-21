from rest_framework.test import APIClient

from ..models import (
    StaffAuditEvent,
    StaffSession,
)
from .helpers import BASE, PASSWORD, Role, StaffAPITestCase, create_staff, session_for


class StaffAuthorizationTests(StaffAPITestCase):
    def test_owner_quorum_and_delegation_prevent_privilege_escalation(self):
        owner = create_staff()
        manager = create_staff(Role.MANAGER)
        operator = create_staff(Role.OPERATOR)
        manager_client = APIClient(enforce_csrf_checks=True)
        operator_client = APIClient()
        session_for(owner, self.client)
        session_for(manager, manager_client)
        operator_session = session_for(operator, operator_client)
        owner_path = f"identities/{owner.pk}/"
        operator_path = f"identities/{operator.pk}/"
        self.assert_envelope(
            self.write(owner_path, {"enabled": False}, method="patch"), 409
        )
        self.assert_envelope(
            self.write(owner_path, {"role": Role.OPERATOR}, method="patch"), 409
        )
        self.assert_envelope(
            self.write(
                owner_path,
                {"role": Role.OPERATOR},
                method="patch",
                client=manager_client,
            ),
            403,
        )
        self.assert_envelope(
            self.write(
                operator_path,
                {"role": Role.OWNER},
                method="patch",
                client=manager_client,
            ),
            403,
        )
        self.assert_envelope(
            self.write(
                "identities/",
                {"email": "new@example.invalid", "role": Role.MANAGER},
                client=manager_client,
            ),
            403,
        )
        self.assert_envelope(operator_client.get(BASE + "identities/"), 403)
        directory = self.assert_envelope(manager_client.get(BASE + "identities/"), 200)[
            "data"
        ]
        self.assertEqual(set(directory), {"results", "count", "next", "previous"})
        self.assertEqual(
            {entry["id"] for entry in directory["results"]}, {str(operator.pk)}
        )
        self.assert_envelope(
            self.write(
                operator_path,
                {"role": Role.AUDITOR},
                method="patch",
                client=manager_client,
            ),
            403,
        )
        self.assertTrue(StaffSession.objects.filter(pk=operator_session.pk).exists())
        self.assert_envelope(
            self.write(f"{owner_path}sessions/revoke/", client=manager_client), 403
        )
        self.assertEqual(
            self.write(
                f"{operator_path}sessions/revoke/", client=manager_client
            ).status_code,
            204,
        )
        self.assertFalse(StaffSession.objects.filter(pk=operator_session.pk).exists())
        enabled = create_staff()
        self.assert_envelope(
            self.write(owner_path, {"enabled": False}, method="patch"), 200
        )
        self.assert_envelope(self.client.get(BASE + "me/"), 403)
        enabled.refresh_from_db()
        self.assertTrue(enabled.is_active)

    def test_audit_is_paginated_and_restricted_and_does_not_expose_secrets(self):
        auditor = create_staff(Role.AUDITOR)
        manager = create_staff(Role.MANAGER)
        auditor_client = APIClient()
        manager_client = APIClient()
        session_for(auditor, auditor_client)
        session_for(manager, manager_client)
        for _ in range(27):
            StaffAuditEvent.objects.create(
                actor=auditor, subject=manager, event=StaffAuditEvent.Event.LOGIN
            )
        page = self.assert_envelope(auditor_client.get(BASE + "audit/"), 200)["data"]
        self.assertEqual(page["count"], 27)
        self.assertEqual(len(page["results"]), 25)
        self.assertTrue(page["next"].endswith("?page=2"))
        self.assertEqual(page["results"][0]["actor"], str(auditor.pk))
        self.assertEqual(page["results"][0]["details"], {})
        self.assert_envelope(manager_client.get(BASE + "audit/"), 403)
        response = auditor_client.get(BASE + "audit/?page=3")
        self.assert_envelope(response, 404)
        self.assertNotContains(response, PASSWORD, status_code=404)
