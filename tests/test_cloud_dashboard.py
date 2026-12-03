import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from google.api_core.exceptions import AlreadyExists

import cloud_dashboard as dashboard


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.client = dashboard.app.test_client()
        self.header = {dashboard.SCHEDULE_HEADER: "2026-12-05T15:00:00Z"}
        self.now = datetime(2026, 12, 5, 15, 0, 20, tzinfo=timezone.utc)
        self.clock = self.enterContext(patch.object(dashboard, "utc_now", side_effect=lambda: self.now))
        self.enterContext(patch.multiple(dashboard.stockSender, API_KEY="test",
                          EMAIL_ADDRESS="from@example.invalid", TO_EMAIL="to@example.invalid", EMAIL_PASSWORD="test"))
        self.build = self.enterContext(patch.object(dashboard.stockSender, "build_dashboard", return_value="<p>dashboard</p>"))
        self.send = self.enterContext(patch.object(dashboard.stockSender, "send_email"))
        self.claim = self.enterContext(patch.object(dashboard, "claim_slot"))
        self.enterContext(patch.dict(os.environ, {"DASHBOARD_SEND_ENABLED": "false"}))

    def post(self):
        return self.client.post("/send-dashboard", headers=self.header)

    def test_weekend_am_and_pm_across_daylight_saving(self):
        for stamp, suffix in (("2026-12-05T15:00:00Z", "09"), ("2026-12-05T20:30:00Z", "1430"),
                              ("2026-07-04T14:00:00Z", "09"), ("2026-07-04T19:30:00Z", "1430")):
            self.assertEqual(dashboard.parse_slot(stamp)[1], f"{stamp[:10]}-{suffix}")

    def test_old_afternoon_slot_is_rejected(self):
        with self.assertRaises(ValueError):
            dashboard.parse_slot("2026-12-05T22:00:00Z")

    def test_missing_or_wrong_time_never_builds_or_sends(self):
        self.assertEqual(self.client.post("/send-dashboard").status_code, 400)
        self.header[dashboard.SCHEDULE_HEADER] = "2026-12-05T15:01:00Z"
        self.assertEqual(self.post().status_code, 400)
        self.build.assert_not_called()
        self.send.assert_not_called()

    def test_late_request_drops_without_building(self):
        self.now += timedelta(hours=7)
        self.assertEqual(self.post().json["status"], "skipped_outside_window")
        self.build.assert_not_called()
        self.send.assert_not_called()

    def test_slow_build_does_not_send(self):
        def slow_build():
            self.now += timedelta(minutes=11)
            return "dashboard"
        self.build.side_effect = slow_build
        with patch.dict(os.environ, {"DASHBOARD_SEND_ENABLED": "true"}):
            self.assertEqual(self.post().json["status"], "skipped_outside_window")
        self.claim.assert_not_called()
        self.send.assert_not_called()

    def test_dry_run_builds_but_does_not_claim_or_send(self):
        self.assertEqual(self.post().json["status"], "dry_run_ready")
        self.build.assert_called_once()
        self.claim.assert_not_called()
        self.send.assert_not_called()

    def test_atomic_claim_blocks_duplicate_request(self):
        with patch.object(dashboard, "claim_slot", wraps=self.claim_real()) as real_claim:
            with patch.dict(os.environ, {"DASHBOARD_SEND_ENABLED": "true"}), patch.object(dashboard, "firestore_client") as db:
                ref = db.return_value.collection.return_value.document.return_value
                ref.create.side_effect = (None, AlreadyExists("already claimed"))
                self.assertEqual(self.post().json["status"], "smtp_accepted")
                self.assertEqual(self.post().json["status"], "already_claimed")
                self.send.assert_called_once_with("<p>dashboard</p>")
                ref.update.assert_called_once()

    @staticmethod
    def claim_real():
        return ORIGINAL_CLAIM

    def test_late_after_claim_never_sends(self):
        def slow_claim(*args):
            self.now += timedelta(minutes=11)
            return Mock()
        self.claim.side_effect = slow_claim
        with patch.dict(os.environ, {"DASHBOARD_SEND_ENABLED": "true"}):
            self.assertEqual(self.post().json["status"], "skipped_outside_window")
        self.send.assert_not_called()


ORIGINAL_CLAIM = dashboard.claim_slot
