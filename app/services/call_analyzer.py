"""After a call ends: analyse the stored discussion, save a report, email it to the manager.

Runs as a FastAPI BackgroundTask (it opens its own DB session), so Twilio gets its
HTTP 200 immediately and the caller never waits for the analysis.
"""
import logging
import re
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models import CallReport, CallSession
from app.services.email_service import EmailNotConfigured, build_report_email, send_email
from app.services.llm import LLMError, extract_json, get_llm

log = logging.getLogger("voltcare.analyzer")
settings = get_settings()

INTENTS = [
    "diagnostic", "reparation", "remplacement", "achat_batterie", "devis",
    "rendez_vous", "suivi_commande", "reclamation", "information", "autre",
]

ANALYSIS_PROMPT = """Tu es un analyste commercial pour {app}, atelier de batteries hybrides/électriques.
Analyse la transcription d'un échange entre un client et l'agent IA, puis réponds UNIQUEMENT
avec un objet JSON valide (aucun texte autour) ayant exactement ces clés :

{{
  "summary": "résumé factuel en 3 à 5 phrases, en {lang}",
  "caller_intent": "une valeur parmi {intents}",
  "sentiment": "positive | neutral | negative",
  "urgency": "low | medium | high  (high = véhicule immobilisé, voyant rouge, sécurité, client mécontent)",
  "lead_score": entier 0-100 (probabilité que le client devienne une vente / un rendez-vous),
  "customer_name": "nom du client si mentionné, sinon chaîne vide",
  "callback_number": "numéro de rappel mentionné, sinon chaîne vide",
  "vehicle": "marque modèle année kilométrage si mentionnés, sinon chaîne vide",
  "symptoms": ["symptômes / voyants / codes défaut cités"],
  "action_items": ["actions concrètes pour le manager, ex: Rappeler avant 18h pour fixer le diagnostic"]
}}

N'invente rien qui ne figure pas dans la transcription.
Numéro appelant (identifiant d'appel) : {caller}
"""


def _transcript(call: CallSession) -> str:
    return "\n".join(f"{'AGENT' if m.role == 'agent' else 'CLIENT'}: {m.content}" for m in call.messages)


def _heuristic_analysis(call: CallSession) -> dict:
    """Offline fallback (no LLM key, or LLM error): simple keyword analysis."""
    text = " ".join(m.content for m in call.messages if m.role == "caller").lower()
    intent = "information"
    for kw, val in [
        ("rendez", "rendez_vous"), ("devis", "devis"), ("prix", "devis"), ("acheter", "achat_batterie"),
        ("commande", "suivi_commande"), ("remplac", "remplacement"), ("répar", "reparation"),
        ("repar", "reparation"), ("diagnost", "diagnostic"), ("voyant", "diagnostic"), ("plainte", "reclamation"),
    ]:
        if kw in text:
            intent = val
            break
    urgent = any(k in text for k in ("rouge", "fumée", "brûl", "bloqué", "immobilis", "ne démarre"))
    negative = any(k in text for k in ("inadmissible", "furieux", "pas content", "arnaque", "plainte"))
    symptoms = [k for k in ("voyant", "autonomie", "perte de puissance", "ventilateur", "ne démarre pas", "charge") if k in text]
    phone = re.search(r"(\+?\d[\d .-]{7,}\d)", text)
    n_caller = sum(1 for m in call.messages if m.role == "caller")
    score = min(95, 20 + n_caller * 10 + (15 if intent in ("rendez_vous", "devis", "achat_batterie") else 0))
    summary = (
        f"Échange de {n_caller} intervention(s) du client. Intention détectée : {intent}. "
        + (f"Propos du client : « {text[:240]} »." if text else "Le client n'a rien dit (appel silencieux ou raccroché).")
    )
    return {
        "summary": summary,
        "caller_intent": intent,
        "sentiment": "negative" if negative else "neutral",
        "urgency": "high" if urgent else "medium" if n_caller else "low",
        "lead_score": score if n_caller else 5,
        "customer_name": "",
        "callback_number": phone.group(1) if phone else "",
        "vehicle": "",
        "symptoms": symptoms,
        "action_items": ["Rappeler le client pour qualifier le besoin et proposer le diagnostic gratuit."]
        if n_caller
        else ["Rappeler le numéro : appel sans échange (possible appel manqué)."],
    }


def _clean(data: dict, call: CallSession) -> dict:
    def as_list(v):
        if isinstance(v, list):
            return [str(x) for x in v if str(x).strip()][:12]
        return [str(v)] if v else []

    try:
        score = int(data.get("lead_score", 0))
    except (TypeError, ValueError):
        score = 0
    return {
        "summary": str(data.get("summary", ""))[:4000],
        "caller_intent": data.get("caller_intent") if data.get("caller_intent") in INTENTS else "autre",
        "sentiment": data.get("sentiment") if data.get("sentiment") in ("positive", "neutral", "negative") else "neutral",
        "urgency": data.get("urgency") if data.get("urgency") in ("low", "medium", "high") else "medium",
        "lead_score": max(0, min(100, score)),
        "customer_name": str(data.get("customer_name", ""))[:255],
        "callback_number": str(data.get("callback_number", "") or (call.from_number if call.channel == "phone" else ""))[:50],
        "vehicle": str(data.get("vehicle", ""))[:255],
        "symptoms": as_list(data.get("symptoms")),
        "action_items": as_list(data.get("action_items")),
    }


def analyze_call(db: Session, call: CallSession) -> CallReport:
    llm = get_llm()
    has_dialogue = any(m.role == "caller" for m in call.messages)
    data = None
    if has_dialogue and not llm.is_mock:
        try:
            prompt = ANALYSIS_PROMPT.format(
                app=settings.APP_NAME,
                lang="français" if settings.AGENT_LANGUAGE == "fr" else "anglais",
                intents=" | ".join(INTENTS),
                caller=call.from_number or "inconnu",
            )
            raw = llm.complete(prompt, [{"role": "user", "content": _transcript(call)}], kind="analysis", max_tokens=1200)
            data = extract_json(raw)
        except LLMError:
            data = None
    if not data:
        data = _heuristic_analysis(call)

    fields = _clean(data, call)
    report = call.report or CallReport(call_id=call.id)
    for k, v in fields.items():
        setattr(report, k, v)
    report.raw = data
    db.add(report)
    db.commit()
    db.refresh(report)
    db.refresh(call)
    return report


def email_report(db: Session, call: CallSession, report: CallReport) -> CallReport:
    subject, html_body, text_body = build_report_email(call, report)
    try:
        send_email(settings.MANAGER_EMAIL, subject, html_body, text_body)
        report.email_sent = True
        report.email_sent_at = datetime.now(timezone.utc)
        report.email_error = None
    except EmailNotConfigured as exc:
        report.email_sent = False
        report.email_error = str(exc)
    except Exception as exc:  # SMTP auth error, network...
        log.exception("Could not send report email")
        report.email_sent = False
        report.email_error = f"{type(exc).__name__}: {exc}"[:1000]
    db.commit()
    return report


def process_finished_call(call_id: int) -> None:
    """Background entry point: analyse + store + email. Safe to call more than once."""
    db = SessionLocal()
    try:
        call = db.get(CallSession, call_id)
        if not call:
            return
        if call.report and call.report.email_sent:
            return  # already done (Twilio can send several status callbacks)
        report = analyze_call(db, call)
        email_report(db, call, report)
        log.info("Call %s processed (lead score %s, email sent=%s)", call.id, report.lead_score, report.email_sent)
    except Exception:
        log.exception("Failed to process call %s", call_id)
    finally:
        db.close()
