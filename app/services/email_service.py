"""Builds and sends the call report email to the manager (SMTP, e.g. Gmail)."""
import html
import logging
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from app.config import get_settings
from app.models import CallReport, CallSession

log = logging.getLogger("voltcare.email")
settings = get_settings()
OUTBOX = Path(__file__).resolve().parents[2] / "outbox"


class EmailNotConfigured(RuntimeError):
    pass


INTENT_LABELS = {
    "diagnostic": "Diagnostic batterie",
    "reparation": "Réparation",
    "remplacement": "Remplacement batterie",
    "achat_batterie": "Achat de batterie",
    "devis": "Demande de devis",
    "rendez_vous": "Prise de rendez-vous",
    "suivi_commande": "Suivi de commande",
    "reclamation": "Réclamation",
    "information": "Demande d'information",
    "autre": "Autre",
}
SENTIMENT = {"positive": ("Positif", "#059669"), "neutral": ("Neutre", "#64748b"), "negative": ("Négatif", "#dc2626")}
URGENCY = {"low": ("Faible", "#64748b"), "medium": ("Moyenne", "#d97706"), "high": ("Haute", "#dc2626")}


def _fmt_duration(seconds: int | None) -> str:
    if not seconds:
        return "—"
    return f"{seconds // 60} min {seconds % 60:02d} s"


def _pill(label: str, color: str) -> str:
    return (
        f'<span style="display:inline-block;padding:3px 10px;border-radius:999px;'
        f'background:{color}1a;color:{color};font-weight:600;font-size:12px">{html.escape(label)}</span>'
    )


def build_report_email(call: CallSession, report: CallReport) -> tuple[str, str, str]:
    """Return (subject, html_body, text_body)."""
    e = html.escape
    intent = INTENT_LABELS.get(report.caller_intent, report.caller_intent or "Autre")
    sent_label, sent_color = SENTIMENT.get(report.sentiment, SENTIMENT["neutral"])
    urg_label, urg_color = URGENCY.get(report.urgency, URGENCY["medium"])
    who = report.customer_name or call.from_number or "Client inconnu"
    hot = "🔥 " if report.lead_score >= 70 or report.urgency == "high" else ""
    channel = "Appel téléphonique" if call.channel == "phone" else "Assistant web"
    subject = f"{hot}[{settings.APP_NAME}] {channel} – {who} – {intent} (score {report.lead_score}/100)"

    started = call.started_at.strftime("%d/%m/%Y %H:%M") if call.started_at else "—"
    score_color = "#059669" if report.lead_score >= 70 else "#d97706" if report.lead_score >= 40 else "#64748b"

    def li(items: list[str]) -> str:
        if not items:
            return "<p style='color:#64748b;margin:0'>—</p>"
        return "<ul style='margin:0;padding-left:18px'>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ul>"

    transcript_rows = "".join(
        f"<tr><td style='vertical-align:top;padding:6px 10px;font-weight:600;white-space:nowrap;"
        f"color:{'#0f766e' if m.role == 'agent' else '#0f172a'}'>"
        f"{'Agent IA' if m.role == 'agent' else 'Client'}</td>"
        f"<td style='padding:6px 10px'>{e(m.content)}</td></tr>"
        for m in call.messages
    ) or "<tr><td style='padding:6px 10px;color:#64748b'>Aucun échange enregistré.</td></tr>"

    recording = (
        f"<p style='margin:12px 0 0'><a href='{e(call.recording_url)}'>🎧 Écouter l'enregistrement</a></p>"
        if call.recording_url
        else ""
    )

    body_html = f"""\
<div style="font-family:Inter,Segoe UI,Arial,sans-serif;background:#f1f5f9;padding:24px;color:#0f172a">
 <div style="max-width:680px;margin:auto;background:#fff;border-radius:16px;overflow:hidden;border:1px solid #e2e8f0">
  <div style="background:linear-gradient(90deg,#0e6a8f,#10b981);padding:20px 24px;color:#fff">
    <div style="font-size:13px;opacity:.85">{e(settings.APP_NAME)} · Rapport d'appel IA</div>
    <div style="font-size:22px;font-weight:700;margin-top:4px">{e(who)}</div>
    <div style="font-size:13px;opacity:.9;margin-top:4px">{e(channel)} · {started} · Durée {_fmt_duration(call.duration_seconds)}</div>
  </div>
  <div style="padding:24px">
    <table style="width:100%;border-collapse:collapse;font-size:14px;margin-bottom:18px">
      <tr><td style="padding:4px 0;color:#64748b;width:180px">Score du prospect</td>
          <td><b style="color:{score_color};font-size:18px">{report.lead_score}/100</b></td></tr>
      <tr><td style="padding:4px 0;color:#64748b">Intention</td><td>{_pill(intent, '#0e6a8f')}</td></tr>
      <tr><td style="padding:4px 0;color:#64748b">Urgence</td><td>{_pill(urg_label, urg_color)}</td></tr>
      <tr><td style="padding:4px 0;color:#64748b">Sentiment</td><td>{_pill(sent_label, sent_color)}</td></tr>
      <tr><td style="padding:4px 0;color:#64748b">Numéro à rappeler</td><td><b>{e(report.callback_number or (call.from_number if call.channel == 'phone' else '') or '—')}</b></td></tr>
      <tr><td style="padding:4px 0;color:#64748b">Véhicule</td><td>{e(report.vehicle or '—')}</td></tr>
    </table>
    <h3 style="font-size:15px;margin:0 0 6px">Résumé</h3>
    <p style="margin:0 0 18px;line-height:1.55">{e(report.summary or '—')}</p>
    <h3 style="font-size:15px;margin:0 0 6px">Symptômes signalés</h3>
    <div style="margin-bottom:18px">{li(report.symptoms)}</div>
    <h3 style="font-size:15px;margin:0 0 6px">Actions recommandées</h3>
    <div style="margin-bottom:18px">{li(report.action_items)}</div>
    <h3 style="font-size:15px;margin:0 0 6px">Transcription complète</h3>
    <table style="width:100%;border-collapse:collapse;font-size:13px;background:#f8fafc;border-radius:10px">{transcript_rows}</table>
    {recording}
  </div>
  <div style="padding:14px 24px;background:#f8fafc;color:#64748b;font-size:12px">
    Rapport généré automatiquement par l'agent IA · Appel #{call.id} · {e(call.call_sid)}
  </div>
 </div>
</div>"""

    lines = [
        f"{settings.APP_NAME} – Rapport d'appel IA",
        f"Client : {who}",
        f"Canal : {channel} | Début : {started} | Durée : {_fmt_duration(call.duration_seconds)}",
        f"Score : {report.lead_score}/100 | Intention : {intent} | Urgence : {urg_label} | Sentiment : {sent_label}",
        f"Rappeler : {report.callback_number or (call.from_number if call.channel == 'phone' else '') or '—'}",
        f"Véhicule : {report.vehicle or '—'}",
        "",
        "RÉSUMÉ",
        report.summary or "—",
        "",
        "SYMPTÔMES",
        *[f"- {s}" for s in report.symptoms],
        "",
        "ACTIONS",
        *[f"- {a}" for a in report.action_items],
        "",
        "TRANSCRIPTION",
        *[f"{'Agent' if m.role == 'agent' else 'Client'} : {m.content}" for m in call.messages],
    ]
    if call.recording_url:
        lines += ["", f"Enregistrement : {call.recording_url}"]
    return subject, body_html, "\n".join(lines)


def send_email(to: str, subject: str, html_body: str, text_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.SMTP_FROM if "@" in settings.SMTP_FROM else settings.SMTP_USER
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain="voltcare.local")
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if not (settings.SMTP_HOST and settings.SMTP_USER and settings.SMTP_PASSWORD):
        # Dev mode: keep a copy on disk so you can open it, then report the misconfiguration.
        OUTBOX.mkdir(exist_ok=True)
        path = OUTBOX / f"{datetime.now():%Y%m%d-%H%M%S}-report.eml"
        path.write_bytes(bytes(msg))
        log.warning("SMTP not configured – email saved to %s", path)
        raise EmailNotConfigured(f"SMTP non configuré – email enregistré dans {path.name}")

    context = ssl.create_default_context()
    if settings.SMTP_PORT == 465:
        with smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, context=context, timeout=20) as s:
            s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            s.send_message(msg)
    else:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as s:
            if settings.SMTP_USE_TLS:
                s.starttls(context=context)
            s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            s.send_message(msg)
    log.info("Report email sent to %s", to)
