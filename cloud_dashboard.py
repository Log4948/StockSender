"""Authenticated Cloud Scheduler target for StockSender dashboard emails."""

import logging
import os
from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from flask import Flask, request
from google.api_core.exceptions import Conflict
from google.cloud import firestore

import stockSender

app = Flask(__name__)
app.logger.setLevel(logging.INFO)

CENTRAL = ZoneInfo("America/Chicago")
SLOTS = {(9, 0), (14, 30)}
MAX_LATENESS_SECONDS = 600
SCHEDULE_HEADER = "X-CloudScheduler-ScheduleTime"


def utc_now():
    return datetime.now(timezone.utc)


def parse_slot(header):
    if not header or not header.strip():
        raise ValueError("missing_schedule_header")
    try:
        scheduled = datetime.fromisoformat(header.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("malformed_schedule_header") from None
    if scheduled.tzinfo is None:
        raise ValueError("missing_schedule_timezone")
    local = scheduled.astimezone(CENTRAL)
    if (local.hour, local.minute) not in SLOTS:
        # Only log parsed time data, never the raw request header.
        raise ValueError(f"unexpected_chicago_slot:{local.isoformat()}")
    # Cron is minute-based. Normalize seconds within the expected minute so
    # they cannot extend the freshness cutoff or create a new dispatch slot.
    scheduled = scheduled.astimezone(timezone.utc).replace(second=0, microsecond=0)
    suffix = f"{local.hour:02d}{local.minute:02d}" if local.minute else f"{local.hour:02d}"
    return scheduled, f"{local.date().isoformat()}-{suffix}"


def in_window(scheduled):
    age = (utc_now() - scheduled).total_seconds()
    return 0 <= age < MAX_LATENESS_SECONDS


@lru_cache
def firestore_client():
    return firestore.Client()


def claim_slot(slot_id, scheduled):
    ref = firestore_client().collection("stocksender_dispatches").document(slot_id)
    try:
        # Do not delete a claim on SMTP failure: an ambiguous SMTP response
        # may mean Gmail accepted the message, so retrying could duplicate it.
        ref.create({"scheduled_for": scheduled, "claimed_at": firestore.SERVER_TIMESTAMP},
                   retry=None, timeout=10)
    except Conflict:
        return None
    return ref


@app.post("/send-dashboard")
def send_dashboard():
    # Cloud Run IAM accepts only the Scheduler service account in production.
    try:
        scheduled, slot_id = parse_slot(request.headers.get(SCHEDULE_HEADER))
    except ValueError as exc:
        app.logger.warning("dashboard outcome=invalid_schedule reason=%s", exc)
        return {"status": "invalid_schedule"}, 400

    def status(outcome, phase=None, level="info"):
        getattr(app.logger, level)(
            "dashboard slot=%s outcome=%s phase=%s age_seconds=%.1f", slot_id,
            outcome, phase, (utc_now() - scheduled).total_seconds(),
        )
        return {"status": outcome}

    if not in_window(scheduled):
        return status("skipped_outside_window", "start", "warning")
    status("started")

    try:
        if not stockSender.API_KEY:
            raise RuntimeError("Finnhub is not configured")
        html = stockSender.build_dashboard()
    except Exception as exc:
        # Avoid logging provider URLs or credentials embedded in exceptions.
        app.logger.error("Dashboard build failed slot=%s error_type=%s", slot_id, type(exc).__name__)
        return {"status": "build_failed"}, 500
    if not in_window(scheduled):
        return status("skipped_outside_window", "build", "warning")
    if os.getenv("DASHBOARD_SEND_ENABLED") != "true":
        return status("dry_run_ready", "build")

    if not all((stockSender.EMAIL_ADDRESS, stockSender.EMAIL_PASSWORD, stockSender.TO_EMAIL)):
        app.logger.error("Dashboard mail settings missing slot=%s", slot_id)
        return {"status": "mail_not_configured"}, 500

    try:
        claim = claim_slot(slot_id, scheduled)
    except Exception as exc:
        app.logger.error("Dashboard claim failed slot=%s error_type=%s", slot_id, type(exc).__name__)
        return {"status": "claim_failed"}, 503
    if claim is None:
        return status("already_claimed")
    if not in_window(scheduled):
        return status("skipped_outside_window", "send", "warning")

    try:
        stockSender.send_email(html)
    except Exception as exc:
        app.logger.error("Dashboard send uncertain slot=%s error_type=%s", slot_id, type(exc).__name__)
        return {"status": "send_uncertain"}, 502
    try:
        claim.update({"smtp_accepted_at": firestore.SERVER_TIMESTAMP}, retry=None, timeout=10)
    except Exception as exc:
        app.logger.warning("SMTP accepted dashboard; status write failed slot=%s error_type=%s",
                           slot_id, type(exc).__name__)
    return status("smtp_accepted")
