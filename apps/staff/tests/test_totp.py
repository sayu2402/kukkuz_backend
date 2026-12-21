from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, override_settings
from django.views.debug import SafeExceptionReporterFilter

from ..services import totp


class TotpTests(SimpleTestCase):
    def test_rfc_6238_sha1_vectors(self):
        key = b"12345678901234567890"
        for seconds, expected in (
            (59, "94287082"),
            (1111111109, "07081804"),
            (20000000000, "65353130"),
        ):
            with self.subTest(seconds=seconds):
                self.assertEqual(totp.hotp(key, seconds // 30, digits=8), expected)

    @override_settings(STAFF_MFA_KEY="")
    def test_missing_key_fails_closed(self):
        with self.assertRaises(totp.StaffAuthUnavailable):
            totp.seed(uuid4(), uuid4())

    @override_settings(DEBUG=False)
    def test_verifier_frame_redacts_key_and_code_in_exception_reports(self):
        with patch.object(totp, "hotp", side_effect=RuntimeError("test failure")):
            try:
                totp.verify(b"synthetic-test-key", "000000", -1)
            except RuntimeError as error:
                trace = error.__traceback__
                while (
                    trace
                    and trace.tb_frame.f_code is not totp.verify.__wrapped__.__code__
                ):
                    trace = trace.tb_next
                self.assertIsNotNone(trace)
                reporter = SafeExceptionReporterFilter()
                variables = dict(
                    reporter.get_traceback_frame_variables(None, trace.tb_frame)
                )
                for name in ("key", "code"):
                    self.assertEqual(variables[name], reporter.cleansed_substitute)
            else:
                self.fail("Expected the test verifier failure")
