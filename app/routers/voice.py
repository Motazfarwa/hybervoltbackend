"""Twilio Voice webhooks: the AI agent answers every incoming call.

Call flow
---------
1. Customer dials the Twilio number  -> POST /api/voice/incoming
   We create a CallSession, greet, and <Gather input="speech"> what the caller says.
2. Twilio transcribes speech         -> POST /api/voice/respond  (SpeechResult)
   We store the caller text, ask the LLM, store the answer, <Say> it, <Gather> again.
   (loop until the agent decides to end / transfer, or the caller hangs up)
3. Call is over                      -> POST /api/voice/status  (CallStatus=completed)
   We close the session and, in the background, analyse the discussion,
   save the report and EMAIL IT TO THE MANAGER.
4. Recording ready (optional)        -> POST /api/voice/recording
"""
import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import Gather, VoiceResponse

from app.config import get_settings
from app.database import get_db
from app.models import CallSession
from app.services import call_agent
from app.services.call_analyzer import process_finished_call

log = logging.getLogger("voltcare.voice")
settings = get_settings()
router = APIRouter(prefix="/api/voice", tags=["voice (Twilio)"])


# ------------------------------------------------------------------ helpers
async def twilio_form(request: Request) -> dict:
    """Read Twilio's form body and verify the X-Twilio-Signature header."""
    form = dict(await request.form())
    if settings.TWILIO_VALIDATE_SIGNATURE and settings.TWILIO_AUTH_TOKEN:
        url = settings.PUBLIC_BASE_URL.rstrip("/") + request.url.path
        if request.url.query:
            url += "?" + request.url.query
        signature = request.headers.get("X-Twilio-Signature", "")
        if not RequestValidator(settings.TWILIO_AUTH_TOKEN).validate(url, form, signature):
            log.warning("Invalid Twilio signature for %s", url)
            raise HTTPException(403, "Invalid Twilio signature")
    return form


def twiml(resp: VoiceResponse) -> Response:
    return Response(content=str(resp), media_type="application/xml")


def _url(path: str) -> str:
    return settings.PUBLIC_BASE_URL.rstrip("/") + path


def _say(target, text: str) -> None:
    target.say(text, voice=settings.AGENT_VOICE, language=settings.twilio_language)


def _gather(resp: VoiceResponse, prompt: str | None = None) -> None:
    g = Gather(
        input="speech",
        action=_url("/api/voice/respond"),
        method="POST",
        language=settings.twilio_language,
        speech_timeout="auto",
        action_on_empty_result=False,
    )
    if prompt:
        _say(g, prompt)
    resp.append(g)
    # Reached only if the caller says nothing
    resp.redirect(_url("/api/voice/no-input?attempt=1"), method="POST")


def _get_call(db: Session, sid: str) -> CallSession | None:
    return db.scalar(select(CallSession).where(CallSession.call_sid == sid))


def _start_recording(call_sid: str) -> None:
    """Ask Twilio to record the whole call (both sides). Runs in the background."""
    if not (settings.RECORD_CALLS and settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN):
        return
    from twilio.rest import Client

    time.sleep(2)  # the call must be in-progress before a recording can start
    try:
        Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN).calls(call_sid).recordings.create(
            recording_channels="dual",
            recording_status_callback=_url("/api/voice/recording"),
            recording_status_callback_event=["completed"],
        )
    except Exception:
        log.exception("Could not start recording for %s", call_sid)


def _finish(db: Session, call: CallSession, status: str = "completed", duration: int | None = None) -> None:
    if call.ended_at is None:
        call.ended_at = datetime.now(timezone.utc)
    call.status = status
    if duration is not None:
        call.duration_seconds = duration
    elif call.started_at:
        started = call.started_at if call.started_at.tzinfo else call.started_at.replace(tzinfo=timezone.utc)
        call.duration_seconds = int((call.ended_at - started).total_seconds())
    db.commit()


# ------------------------------------------------------------------ webhooks
@router.post("/incoming")
async def incoming_call(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    form = await twilio_form(request)
    sid = form.get("CallSid", "")
    call = _get_call(db, sid)
    if not call:
        call = CallSession(
            call_sid=sid, channel="phone", from_number=form.get("From", ""), to_number=form.get("To", "")
        )
        db.add(call)
        db.commit()
        db.refresh(call)
        greeting = call_agent.greeting()
        call_agent.save_message(db, call, "agent", greeting)
        background.add_task(_start_recording, sid)
    else:
        greeting = call_agent.greeting()

    resp = VoiceResponse()
    _gather(resp, greeting)
    return twiml(resp)


@router.post("/respond")
async def respond(request: Request, db: Session = Depends(get_db)):
    form = await twilio_form(request)
    call = _get_call(db, form.get("CallSid", ""))
    resp = VoiceResponse()
    if not call:
        _say(resp, call_agent.goodbye())
        resp.hangup()
        return twiml(resp)

    turn = call_agent.next_turn(db, call, form.get("SpeechResult", ""))

    if turn.action == "transfer" and settings.HUMAN_TRANSFER_NUMBER:
        _say(resp, turn.reply)
        call.status = "transferred"
        db.commit()
        resp.dial(settings.HUMAN_TRANSFER_NUMBER, caller_id=settings.TWILIO_PHONE_NUMBER or None)
    elif turn.action == "end":
        _say(resp, turn.reply)
        resp.hangup()
    else:
        _gather(resp, turn.reply)
    return twiml(resp)


@router.post("/no-input")
async def no_input(request: Request, attempt: int = 1, db: Session = Depends(get_db)):
    await twilio_form(request)
    resp = VoiceResponse()
    if attempt >= 2:
        _say(resp, call_agent.goodbye())
        resp.hangup()
        return twiml(resp)
    g = Gather(
        input="speech",
        action=_url("/api/voice/respond"),
        method="POST",
        language=settings.twilio_language,
        speech_timeout="auto",
    )
    _say(g, "Êtes-vous toujours là ? Je vous écoute." if settings.AGENT_LANGUAGE == "fr" else "Are you still there? I'm listening.")
    resp.append(g)
    resp.redirect(_url(f"/api/voice/no-input?attempt={attempt + 1}"), method="POST")
    return twiml(resp)


@router.post("/status")
async def call_status(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Configure this URL as 'Call status changes' callback on the Twilio number."""
    form = await twilio_form(request)
    call = _get_call(db, form.get("CallSid", ""))
    status = form.get("CallStatus", "")
    if call and status in ("completed", "busy", "failed", "no-answer", "canceled"):
        duration = int(form["CallDuration"]) if form.get("CallDuration", "").isdigit() else None
        final = call.status if call.status == "transferred" else ("completed" if status == "completed" else "failed")
        _finish(db, call, final, duration)
        background.add_task(process_finished_call, call.id)  # analyse + store + email the manager
    return Response(status_code=204)


@router.post("/recording")
async def recording_ready(request: Request, db: Session = Depends(get_db)):
    form = await twilio_form(request)
    call = _get_call(db, form.get("CallSid", ""))
    if call and form.get("RecordingUrl"):
        call.recording_url = form["RecordingUrl"] + ".mp3"
        db.commit()
    return Response(status_code=204)
