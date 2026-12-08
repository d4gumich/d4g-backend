import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.core.settings import settings
from src.lighthouse.dev_schedule import reset_dev_schedule
from src.lighthouse.seats import reset_seats

with patch("spacy.load", MagicMock()):
    from src.main import app

client = TestClient(app)
TESTER_KEY = "test-key"
TESTER_HEADERS = {"X-Experimental-Api-Key": TESTER_KEY}


@pytest.fixture
def scheduler_token():
    with patch.object(settings, "LIGHTHOUSE_SCHEDULER_TOKEN", "tick-secret"):
        yield "tick-secret"


def test_engine_status_stays_off_hugging_face_until_a_real_session_is_near():
    from src.lighthouse.engine_status import reset_engine_status

    reset_engine_status()
    reset_dev_schedule()
    closed = datetime.fromisoformat("2026-01-05T17:00:00+00:00")
    with (
        patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", False),
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.service.lighthouse_service.get_status") as status,
    ):
        clock.now.return_value = closed
        status.return_value = {"stage": "PAUSED", "hardware": "cpu-basic"}
        asleep = client.get("/api/v1/products/lighthouse/schedule/engine")
        assert asleep.status_code == 200
        assert asleep.json()["step"] == "asleep"
        assert asleep.json()["huggingface"] == "ok"
        assert status.call_count == 1

        clock.now.return_value = datetime.fromisoformat("2026-01-06T22:55:00+00:00")
        status.return_value = {"stage": "APP_STARTING", "hardware": "t4-medium"}
        starting = client.get("/api/v1/products/lighthouse/schedule/engine")
        again = client.get("/api/v1/products/lighthouse/schedule/engine")
        assert starting.json()["step"] == "starting"
        assert starting.json()["huggingface"] == "ok"
        assert again.json()["step"] == "starting"
        assert status.call_count == 2
    reset_engine_status()


def test_a_saved_seat_can_upload_while_the_engine_is_still_starting():
    from src.lighthouse.engine_status import reset_engine_status

    reset_seats()
    reset_dev_schedule()
    reset_engine_status()
    warming = datetime.fromisoformat("2026-01-06T22:55:00+00:00")
    with (
        patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", False),
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.service.lighthouse_service.get_status") as status,
        patch("src.lighthouse.service.lighthouse_service.wake_up") as wake_up,
        patch("src.lighthouse.service.lighthouse_service.parse_pdf", return_value="Ada Lovelace"),
        patch("src.lighthouse.service.lighthouse_service.analyze") as analyze,
    ):
        clock.now.return_value = warming
        status.return_value = {"stage": "PAUSED", "hardware": "cpu-basic"}
        claim = client.post(
            "/api/v1/products/lighthouse/schedule/seats",
            headers=TESTER_HEADERS,
            json={"token": "browser-1", "session": "2026-01-06"},
        )
        assert claim.status_code == 200
        wake_up.assert_called_once_with()
        status_reads_after_claim = status.call_count
        uploaded = client.post(
            "/api/v1/products/lighthouse/schedule/parse",
            headers=TESTER_HEADERS,
            data={"token": "browser-1", "session": "2026-01-06", "sanitize": "false"},
            files={"file": ("resume.pdf", b"%PDF", "application/pdf")},
        )
        assert uploaded.status_code == 200
        assert uploaded.json()["extracted_text"] == "Ada Lovelace"
        stranger = client.post(
            "/api/v1/products/lighthouse/schedule/parse",
            headers=TESTER_HEADERS,
            data={"token": "browser-2", "session": "2026-01-06", "sanitize": "false"},
            files={"file": ("resume.pdf", b"%PDF", "application/pdf")},
        )
        assert stranger.status_code == 403
        assert stranger.json()["detail"] == "A saved seat is required."
        early = client.post(
            "/api/v1/products/lighthouse/schedule/analyze",
            headers=TESTER_HEADERS,
            json={"token": "browser-1", "session": "2026-01-06", "resume_text": "Ada"},
        )
        assert early.status_code == 409
        assert status.call_count == status_reads_after_claim
        analyze.assert_not_called()

        clock.now.return_value = datetime.fromisoformat("2026-01-06T23:30:00+00:00")
        status.return_value = {"stage": "BUILDING", "hardware": "t4-medium"}
        waiting = client.post(
            "/api/v1/products/lighthouse/schedule/analyze",
            headers=TESTER_HEADERS,
            json={"token": "browser-1", "session": "2026-01-06", "resume_text": "Ada"},
        )
        assert waiting.status_code == 409
        analyze.assert_not_called()
        status.return_value = {"stage": "RUNNING", "hardware": "t4-medium"}
        analyze.return_value = {"status": "success", "extracted_skills": ["Python"]}
        ready = client.post(
            "/api/v1/products/lighthouse/schedule/analyze",
            headers=TESTER_HEADERS,
            json={"token": "browser-1", "session": "2026-01-06", "resume_text": "Ada"},
        )
        assert ready.status_code == 200
        analyze.assert_called_once()
    reset_seats()
    reset_engine_status()


def test_schedule_is_public_and_does_not_touch_huggingface():
    fixed = datetime.fromisoformat("2026-01-05T17:00:00+00:00")
    with (
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.service.lighthouse_service.get_status") as status,
    ):
        clock.now.return_value = fixed
        response = client.get("/api/v1/products/lighthouse/schedule")
    assert response.status_code == 200
    body = response.json()
    assert body["server_time"] == "2026-01-05T17:00:00+00:00"
    assert body["phase"] == "closed"
    assert body["countdown_to"] == "2026-01-06T23:00:00+00:00"
    assert body["timezone"] == "America/Detroit"
    status.assert_not_called()


def test_seat_claim_counts_one_browser_once_and_does_not_touch_huggingface():
    reset_seats()
    closed = datetime.fromisoformat("2026-01-05T17:00:00+00:00")
    with (
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.service.lighthouse_service.get_status") as status,
        patch("src.lighthouse.schedule_router.lighthouse_service.wake_up") as wake_up,
    ):
        clock.now.return_value = closed
        before = client.get("/api/v1/products/lighthouse/schedule")
        assert before.status_code == 200
        body = before.json()
        assert body["seat_cap"] == 30
        assert body["seats_taken"] == 0
        session = body["seat_session"]
        assert session
        claim = client.post(
            "/api/v1/products/lighthouse/schedule/seats",
            headers=TESTER_HEADERS,
            json={"token": "browser-1", "session": session},
        )
        assert claim.status_code == 200
        claimed = claim.json()
        assert claimed["accepted"] is True
        assert claimed["seats_taken"] == 1
        again = client.post(
            "/api/v1/products/lighthouse/schedule/seats",
            headers=TESTER_HEADERS,
            json={"token": "browser-1", "session": session},
        )
        assert again.json()["seats_taken"] == 1
        after = client.get("/api/v1/products/lighthouse/schedule")
        assert after.json()["seats"][session] == 1
        assert after.json()["seats_taken"] == 1
        bad = client.post(
            "/api/v1/products/lighthouse/schedule/seats",
            headers=TESTER_HEADERS,
            json={"token": "bad token", "session": session},
        )
        assert bad.status_code == 400
        status.assert_not_called()
        wake_up.assert_not_called()
    reset_seats()


def test_taking_a_seat_is_public_and_using_it_requires_the_team_key():
    reset_seats()
    closed = datetime.fromisoformat("2026-01-05T17:00:00+00:00")
    with (
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.schedule_router.lighthouse_service.wake_up") as wake_up,
    ):
        clock.now.return_value = closed
        schedule = client.get("/api/v1/products/lighthouse/schedule")
        assert schedule.status_code == 200
        session = schedule.json()["seat_session"]
        claimed = client.post(
            "/api/v1/products/lighthouse/schedule/seats",
            json={"token": "browser-open", "session": session},
        )
        assert claimed.status_code == 200
        assert claimed.json()["accepted"] is True
        assert client.get("/api/v1/products/lighthouse/schedule").json()["seats"].get(session, 0) == 1
        released = client.post(
            "/api/v1/products/lighthouse/schedule/seats/release",
            json={"token": "browser-open", "session": session},
        )
        assert released.status_code == 200
        assert released.json()["seats_taken"] == 0
        again = client.post(
            "/api/v1/products/lighthouse/schedule/seats",
            json={"token": "browser-open", "session": session},
        )
        assert again.status_code == 200
        parsed = client.post(
            "/api/v1/products/lighthouse/schedule/parse",
            data={"token": "browser-open", "session": session, "sanitize": "false"},
            files={"file": ("resume.pdf", b"%PDF", "application/pdf")},
        )
        analyzed = client.post(
            "/api/v1/products/lighthouse/schedule/analyze",
            json={"token": "browser-open", "session": session, "resume_text": "Ada"},
        )
        assert parsed.status_code == 403
        assert parsed.json()["detail"] == "A team security key is required for this user test."
        assert analyzed.status_code == 403
        assert analyzed.json()["detail"] == "A team security key is required for this user test."
        wake_up.assert_not_called()
    reset_seats()


def test_using_a_seat_rejects_a_lookalike_team_key():
    reset_seats()
    closed = datetime.fromisoformat("2026-01-05T17:00:00+00:00")
    with (
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.schedule_router.lighthouse_service.wake_up") as wake_up,
        patch("src.lighthouse.service.lighthouse_service.analyze") as analyze,
    ):
        clock.now.return_value = closed
        claimed = client.post(
            "/api/v1/products/lighthouse/schedule/seats",
            json={"token": "browser-lookalike", "session": "2026-01-06"},
        )
        denied = client.post(
            "/api/v1/products/lighthouse/schedule/analyze",
            headers={"X-Experimental-Api-Key": "test-kez"},
            json={"token": "browser-lookalike", "session": "2026-01-06", "resume_text": "Ada"},
        )
        allowed = client.post(
            "/api/v1/products/lighthouse/schedule/analyze",
            headers=TESTER_HEADERS,
            json={"token": "browser-lookalike", "session": "2026-01-06", "resume_text": "Ada"},
        )
    assert claimed.status_code == 200
    assert denied.status_code == 403
    assert denied.json()["detail"] == "A team security key is required for this user test."
    assert TESTER_KEY not in denied.text
    assert allowed.status_code != 403
    analyze.assert_not_called()
    wake_up.assert_not_called()
    reset_seats()


def test_scheduled_resume_and_pdf_are_capped_before_the_seat_check():
    reset_seats()
    with (
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
        patch("src.lighthouse.schedule_router.MAX_RESUME_CHARS", 5),
        patch("src.lighthouse.schedule_router.MAX_PDF_BYTES", 8),
        patch("src.lighthouse.service.lighthouse_service.parse_pdf") as parse_pdf,
        patch("src.lighthouse.service.lighthouse_service.analyze") as analyze,
    ):
        analyzed = client.post(
            "/api/v1/products/lighthouse/schedule/analyze",
            headers=TESTER_HEADERS,
            json={"token": "nobody", "session": "2026-01-06", "resume_text": "too-long"},
        )
        uploaded = client.post(
            "/api/v1/products/lighthouse/schedule/parse",
            headers=TESTER_HEADERS,
            data={"token": "nobody", "session": "2026-01-06", "sanitize": "false"},
            files={"file": ("resume.pdf", b"0123456789", "application/pdf")},
        )
    assert analyzed.status_code == 413
    assert analyzed.json()["detail"] == "Resume text is too long."
    assert uploaded.status_code == 413
    assert uploaded.json()["detail"] == "PDF is too large."
    analyze.assert_not_called()
    parse_pdf.assert_not_called()
    reset_seats()


def test_scheduled_seat_accepts_the_tester_session_cookie():
    reset_seats()
    secure_client = TestClient(app, base_url="https://testserver")
    try:
        closed = datetime.fromisoformat("2026-01-05T17:00:00+00:00")
        with (
            patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
            patch("src.lighthouse.schedule_router.datetime") as clock,
            patch("src.lighthouse.schedule_router.lighthouse_service.wake_up") as wake_up,
        ):
            clock.now.return_value = closed
            opened = secure_client.post(
                "/api/v1/auth/lighthouse-session",
                json={"provider": "hf", "model": "lighthouse", "api_key": TESTER_KEY},
            )
            assert opened.status_code == 200
            schedule = secure_client.get("/api/v1/products/lighthouse/schedule")
            session = schedule.json()["seat_session"]
            csrf = opened.json()["csrf_token"]
            claim = secure_client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers={"X-Lighthouse-CSRF-Token": csrf},
                json={"token": "browser-cookie", "session": session},
            )
            assert claim.status_code == 200
            used = secure_client.post(
                "/api/v1/products/lighthouse/schedule/parse",
                headers={"X-Lighthouse-CSRF-Token": csrf},
                data={
                    "token": "browser-cookie",
                    "session": session,
                    "sanitize": "false",
                },
                files={"file": ("resume.pdf", b"%PDF", "application/pdf")},
            )
            assert used.status_code == 409
            assert used.json()["detail"] == "Resume upload is closed for this session."
            secure_client.cookies.clear()
            public = secure_client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                json={"token": "browser-cookie-2", "session": session},
            )
            assert public.status_code == 200
            denied = secure_client.post(
                "/api/v1/products/lighthouse/schedule/parse",
                data={
                    "token": "browser-cookie-2",
                    "session": session,
                    "sanitize": "false",
                },
                files={"file": ("resume.pdf", b"%PDF", "application/pdf")},
            )
            assert denied.status_code == 403
            assert denied.json()["detail"] == "A team security key is required for this user test."
            wake_up.assert_not_called()
    finally:
        secure_client.cookies.clear()
        reset_seats()


def test_dev_controls_stay_off_unless_the_local_flag_is_set():
    reset_dev_schedule()
    with patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", False):
        hidden = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            json={"preset": "open"},
        )
        assert hidden.status_code == 404
        read = client.get(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
        )
        assert read.status_code == 404
        engine = client.get("/api/v1/products/lighthouse/schedule/dev/engine")
        assert engine.status_code == 404
        body = client.get("/api/v1/products/lighthouse/schedule").json()
        assert "dev" not in body


def test_public_schedule_hides_practice_while_the_flag_is_on():
    reset_dev_schedule()
    fixed = datetime.fromisoformat("2026-01-05T17:00:00+00:00")
    with (
        patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
        patch("src.lighthouse.schedule_router.datetime") as clock,
    ):
        clock.now.return_value = fixed
        opened = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
            json={"preset": "open"},
        )
        assert opened.status_code == 200
        public = client.get("/api/v1/products/lighthouse/schedule").json()
        assert "dev" not in public
        assert "dev_preset" not in public
        assert "dev_date" not in public
        assert "dev_waiting_for_seat" not in public
        assert public["phase"] == "closed"
        anonymous = client.get("/api/v1/products/lighthouse/schedule/dev")
        assert anonymous.status_code == 404
        assert anonymous.json() == {"detail": "Not Found"}
        wrong_key = client.get(
            "/api/v1/products/lighthouse/schedule/dev",
            headers={"X-Experimental-Api-Key": "not-the-team-key"},
        )
        assert wrong_key.status_code == 404
        assert wrong_key.json() == anonymous.json()
        missing = client.get("/api/v1/products/lighthouse/schedule/does-not-exist")
        assert missing.status_code == 404
        assert missing.json() == anonymous.json()
        practice = client.get(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
        )
        assert practice.status_code == 200
        assert practice.json()["dev"] is True
        assert practice.json()["dev_preset"] == "open"
        assert practice.json()["dev_waiting_for_seat"] is True
        hidden_engine = client.get("/api/v1/products/lighthouse/schedule/dev/engine")
        assert hidden_engine.status_code == 404
        assert hidden_engine.json() == {"detail": "Not Found"}
        engine = client.get(
            "/api/v1/products/lighthouse/schedule/dev/engine",
            headers=TESTER_HEADERS,
        )
        assert engine.status_code == 200
        assert "seat" in engine.json()["summary"].lower()
    reset_dev_schedule()


def test_practice_controls_require_the_team_key_when_the_flag_is_on():
    reset_dev_schedule()
    with (
        patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
    ):
        anonymous = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            json={"preset": "soon"},
        )
        assert anonymous.status_code == 404
        assert anonymous.json() == {"detail": "Not Found"}
        allowed = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
            json={"preset": "clear"},
        )
        assert allowed.status_code == 200
        assert allowed.json()["dev_preset"] is None
    reset_dev_schedule()


def test_open_now_wakes_the_gpu_but_the_scheduler_tick_does_not(scheduler_token):
    reset_dev_schedule()
    reset_seats()
    fixed = datetime.fromisoformat("2026-01-06T20:01:00-05:00")
    with (
        patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
        patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.schedule_router.lighthouse_service") as service,
    ):
        clock.now.return_value = fixed
        service.get_status.return_value = {"stage": "PAUSED", "hardware": "cpu-basic"}
        opened = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
            json={"preset": "open"},
        )
        assert opened.status_code == 200
        body = opened.json()
        assert body["dev"] is True
        assert body["dev_preset"] == "open"
        assert body["phase"] == "closed"
        assert body["dev_waiting_for_seat"] is True
        assert body["countdown_to"] is None
        assert body["dev_date"] == "2026-01-06"
        assert body["seats_taken"] == 0
        service.wake_up.assert_not_called()
        with patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY):
            claimed = client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "first-seat", "session": "2026-01-06", "practice": True},
            )
        assert claimed.status_code == 200
        assert claimed.json()["seats_taken"] == 1
        service.wake_up.assert_called_once_with()
        started = client.get(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
        ).json()
        assert started["phase"] == "open"
        assert started["dev_waiting_for_seat"] is False
        end = datetime.fromisoformat(started["countdown_to"])
        local_minute = fixed.astimezone(end.tzinfo).replace(second=0, microsecond=0)
        assert end - local_minute == timedelta(minutes=45)
        tick = client.post(
            "/api/v1/products/lighthouse/schedule/tick",
            headers={"X-Scheduler-Token": scheduler_token},
        )
        assert tick.status_code == 200
        assert tick.json()["action"] == "noop"
        service.wake_up.assert_called_once_with()
        service.stop_space.assert_not_called()
        filled = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
            json={"preset": "fill_seats", "session": "2026-01-06"},
        )
        assert filled.json()["seats"]["2026-01-06"] == 30
        cleared = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
            json={"preset": "reset_seats"},
        )
        assert cleared.json()["seats"].get("2026-01-06", 0) == 0
        restored = client.post(
            "/api/v1/products/lighthouse/schedule/dev",
            headers=TESTER_HEADERS,
            json={"preset": "clear"},
        )
        assert restored.json()["dev_preset"] is None
        assert restored.json()["phase"] == "closed"
        service.stop_space.assert_called_once_with()
    from src.lighthouse.engine_status import clear_startup_timer

    clear_startup_timer()
    reset_dev_schedule()
    reset_seats()


def test_fast_forward_opens_the_practice_session_without_waking_the_gpu():
    reset_dev_schedule()
    reset_seats()
    fixed = datetime.fromisoformat("2026-09-29T20:00:00-04:00")
    try:
        with (
            patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
            patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
            patch("src.lighthouse.schedule_router.datetime") as clock,
            patch("src.lighthouse.schedule_router.lighthouse_service") as service,
        ):
            clock.now.return_value = fixed
            service.get_status.return_value = {"stage": "PAUSED", "hardware": "cpu-basic"}
            soon = client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "soon"}
            )
            assert soon.status_code == 200
            assert soon.json()["phase"] == "pre_warm"
            skipped = client.post(
                "/api/v1/products/lighthouse/schedule/dev",
                headers=TESTER_HEADERS,
                json={"preset": "fast_forward"},
            )
            assert skipped.status_code == 200
            body = skipped.json()
            assert body["phase"] == "open"
            assert body["dev_preset"] == "soon"
            assert body["dev_forwarded"] is True
            service.wake_up.assert_not_called()
            service.stop_space.assert_not_called()
    finally:
        from src.lighthouse.engine_status import clear_startup_timer

        clear_startup_timer()
        reset_dev_schedule()
        reset_seats()


def test_a_filled_practice_house_stays_full_after_the_session_ends():
    reset_dev_schedule()
    reset_seats()
    fixed = datetime.fromisoformat("2026-09-29T20:00:00-04:00")
    try:
        with (
            patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
            patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
            patch("src.lighthouse.schedule_router.datetime") as clock,
        ):
            clock.now.return_value = fixed
            ended = client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "ended"}
            )
            assert ended.status_code == 200
            practice = ended.json()["dev_date"]
            filled = client.post(
                "/api/v1/products/lighthouse/schedule/dev",
                headers=TESTER_HEADERS,
                json={"preset": "fill_seats", "session": practice},
            )
            assert filled.json()["seats"][practice] == 30
            assert filled.json()["seat_session"] == practice
            again = client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "ended"}
            )
            assert again.json()["seats"][practice] == 30
            blocked = client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "late-arrival", "session": practice, "practice": True},
            )
            assert blocked.status_code == 409
            assert blocked.json()["detail"] == "This session has ended."
            assert (
                client.get("/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS).json()["seats"][practice]
                == 30
            )
    finally:
        reset_dev_schedule()
        reset_seats()


def test_draining_refuses_a_new_seat_and_keeps_someone_already_seated():
    reset_dev_schedule()
    reset_seats()
    fixed = datetime.fromisoformat("2026-09-29T20:00:00-04:00")
    try:
        with (
            patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
            patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
            patch("src.lighthouse.schedule_router.datetime") as clock,
        ):
            clock.now.return_value = fixed
            soon = client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "soon"}
            )
            practice = soon.json()["dev_date"]
            seated = client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "already-here", "session": practice, "practice": True},
            )
            assert seated.status_code == 200
            draining = client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "drain"}
            )
            assert draining.json()["phase"] == "drain"
            assert draining.json()["seats"][practice] == 1
            newbie = client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "too-late", "session": practice, "practice": True},
            )
            assert newbie.status_code == 409
            assert "No more new seats" in newbie.json()["detail"]
            still = client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "already-here", "session": practice, "practice": True},
            )
            assert still.status_code == 200
            assert still.json()["accepted"] is True
            assert still.json()["seats_taken"] == 1
    finally:
        reset_dev_schedule()
        reset_seats()


def test_open_now_analysis_runs_once_the_engine_is_ready():
    reset_dev_schedule()
    reset_seats()
    fixed = datetime.fromisoformat("2026-09-29T20:00:00-04:00")
    try:
        with (
            patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
            patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
            patch("src.lighthouse.schedule_router.datetime") as clock,
            patch("src.lighthouse.schedule_router.lighthouse_service") as service,
        ):
            clock.now.return_value = fixed
            service.get_status.return_value = {"stage": "PAUSED", "hardware": "cpu-basic"}
            soon = client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "soon"}
            )
            practice = soon.json()["dev_date"]
            client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "fast_forward"}
            )
            seated = client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "analyst", "session": practice, "practice": True},
            )
            assert seated.status_code == 200
            blocked = client.post(
                "/api/v1/products/lighthouse/schedule/analyze",
                headers=TESTER_HEADERS,
                json={"token": "analyst", "session": practice, "resume_text": "Ada", "practice": True},
            )
            assert blocked.status_code == 409
            assert blocked.json()["detail"] == "This practice session does not start the engine."
            service.get_status.assert_not_called()
            service.analyze.assert_not_called()

            service.get_status.return_value = {"stage": "APP_STARTING", "hardware": "t4-medium"}
            client.post("/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "open"})
            waiting = client.post(
                "/api/v1/products/lighthouse/schedule/analyze",
                headers=TESTER_HEADERS,
                json={"token": "analyst", "session": practice, "resume_text": "Ada", "practice": True},
            )
            assert waiting.status_code == 409
            assert waiting.json()["detail"] == "The engine is still starting."
            service.analyze.assert_not_called()

            service.get_status.return_value = {"stage": "RUNNING", "hardware": "t4-medium"}
            service.analyze.return_value = {"status": "success", "extracted_skills": ["Python"]}
            ready = client.post(
                "/api/v1/products/lighthouse/schedule/analyze",
                headers=TESTER_HEADERS,
                json={"token": "analyst", "session": practice, "resume_text": "Ada", "practice": True},
            )
            assert ready.status_code == 200
            assert ready.json()["extracted_skills"] == ["Python"]
            service.analyze.assert_called_once()
    finally:
        from src.lighthouse.engine_status import clear_startup_timer

        clear_startup_timer()
        reset_dev_schedule()
        reset_seats()


def test_leave_session_returns_the_seat_until_the_session_is_wrapping_up():
    reset_dev_schedule()
    reset_seats()
    fixed = datetime.fromisoformat("2026-09-29T20:00:00-04:00")
    try:
        with (
            patch.object(settings, "LIGHTHOUSE_DEV_SCHEDULE", True),
            patch.object(settings, "EXPERIMENTAL_ACCESS_KEY", TESTER_KEY),
            patch("src.lighthouse.schedule_router.datetime") as clock,
            patch("src.lighthouse.schedule_router.lighthouse_service") as service,
        ):
            clock.now.return_value = fixed
            service.get_status.return_value = {"stage": "PAUSED", "hardware": "cpu-basic"}
            opened = client.post(
                "/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "open"}
            )
            practice = opened.json()["dev_date"]
            service.wake_up.assert_not_called()
            claimed = client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "visitor", "session": practice, "practice": True},
            )
            assert claimed.status_code == 200
            service.wake_up.assert_called_once_with()
            left = client.post(
                "/api/v1/products/lighthouse/schedule/seats/release",
                headers=TESTER_HEADERS,
                json={"token": "visitor", "session": practice, "practice": True},
            )
            assert left.status_code == 200
            assert left.json()["released"] is True
            assert left.json()["seats_taken"] == 0
            client.post(
                "/api/v1/products/lighthouse/schedule/seats",
                headers=TESTER_HEADERS,
                json={"token": "visitor", "session": practice, "practice": True},
            )
            client.post("/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS, json={"preset": "drain"})
            kept = client.post(
                "/api/v1/products/lighthouse/schedule/seats/release",
                headers=TESTER_HEADERS,
                json={"token": "visitor", "session": practice, "practice": True},
            )
            assert kept.status_code == 409
            assert kept.json()["detail"] == "This seat stays until the session is finished."
            assert (
                client.get("/api/v1/products/lighthouse/schedule/dev", headers=TESTER_HEADERS).json()["seats"][practice]
                == 1
            )
    finally:
        from src.lighthouse.engine_status import clear_startup_timer

        clear_startup_timer()
        reset_dev_schedule()
        reset_seats()


def test_practice_page_hides_every_code_except_the_configured_one(tmp_path):
    page = tmp_path / "index.html"
    page.write_text("<!doctype html><title>Lighthouse</title>")
    code = "c" * 32
    with (
        patch("src.lighthouse.practice_routes.PAGE_ROOT", tmp_path),
        patch.object(settings, "LIGHTHOUSE_DEV_PAGE_CODE", code),
    ):
        wrong = client.get(f"/api/v1/products/lighthouse/d/{'d' * 32}")
        assert wrong.status_code == 404
        assert wrong.json() == {"detail": "Not Found"}
        missing = client.get("/api/v1/products/lighthouse/not-a-route")
        assert missing.status_code == 404
        assert missing.json() == wrong.json()
        schema = client.get("/api/v1/products/openapi.json")
        assert schema.status_code == 200
        assert all("/lighthouse/d/" not in path for path in schema.json().get("paths", {}))
        root = client.get(f"/api/v1/products/lighthouse/d/{code}", follow_redirects=False)
        assert root.status_code == 307
        assert root.headers["location"].endswith(f"/lighthouse/d/{code}/")
        body = client.get(f"/api/v1/products/lighthouse/d/{code}/")
        assert body.status_code == 200
        assert "Lighthouse" in body.text
        assert client.get(f"/api/v1/products/lighthouse/d/{code}/missing.js").status_code == 404
    with patch.object(settings, "LIGHTHOUSE_DEV_PAGE_CODE", ""):
        hidden = client.get(f"/api/v1/products/lighthouse/d/{code}/")
        assert hidden.status_code == 404
        assert hidden.json() == {"detail": "Not Found"}


def test_tick_without_token_is_403(scheduler_token):
    response = client.post("/api/v1/products/lighthouse/schedule/tick")
    assert response.status_code == 403


def test_tick_with_wrong_token_is_403(scheduler_token):
    response = client.post(
        "/api/v1/products/lighthouse/schedule/tick",
        headers={"X-Scheduler-Token": "nope"},
    )
    assert response.status_code == 403


def test_tick_when_token_unconfigured_is_503():
    with patch.object(settings, "LIGHTHOUSE_SCHEDULER_TOKEN", None):
        response = client.post(
            "/api/v1/products/lighthouse/schedule/tick",
            headers={"X-Scheduler-Token": "tick-secret"},
        )
    assert response.status_code == 503


def test_tick_with_token_stops_a_live_space_after_hours(scheduler_token):
    fixed = datetime.fromisoformat("2026-01-06T20:01:00-05:00")
    with (
        patch("src.lighthouse.schedule_router.datetime") as clock,
        patch("src.lighthouse.schedule_router.lighthouse_service") as service,
    ):
        clock.now.return_value = fixed
        service.get_status.return_value = {"stage": "RUNNING", "hardware": "t4-medium"}
        response = client.post(
            "/api/v1/products/lighthouse/schedule/tick",
            headers={"X-Scheduler-Token": scheduler_token},
        )
    assert response.status_code == 200
    assert response.json()["action"] == "stop"
    service.stop_space.assert_called_once_with()
    service.wake_up.assert_not_called()


def test_cli_tick_prints_action(capsys):
    from src.lighthouse.cli import main

    with patch("src.lighthouse.cli.run_tick", return_value={"action": "noop", "phase": "closed"}):
        assert main(["tick"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "noop"

    with patch("src.lighthouse.cli.run_tick", return_value={"action": "error", "detail": "down"}):
        assert main(["tick"]) == 1
    assert json.loads(capsys.readouterr().out)["action"] == "error"
