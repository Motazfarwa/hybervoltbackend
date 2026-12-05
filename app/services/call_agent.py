"""The conversational AI agent that answers customer calls.

Same brain for both channels:
  * phone  -> Twilio speech-to-text in, <Say> text-to-speech out (routers/voice.py)
  * web    -> chat widget on the website (routers/calls.py)

Every caller utterance and every agent answer is stored in `call_messages`,
so the full discussion is kept even if the call drops.
"""
import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Brand, CallMessage, CallSession
from app.services.llm import LLMError, extract_json, get_llm

log = logging.getLogger("voltcare.agent")
settings = get_settings()

GREETING = {
    "fr": (
        "Bonjour et bienvenue chez {app}, spécialiste des batteries hybrides et électriques. "
        "Je suis l'assistant virtuel. Cet appel est enregistré pour mieux vous servir. "
        "Comment puis-je vous aider ?"
    ),
    "en": (
        "Hello and welcome to {app}, hybrid and electric battery specialists. "
        "I'm the virtual assistant. This call is recorded to serve you better. How can I help you?"
    ),
}

FALLBACK = {
    "fr": "Je suis désolé, je n'ai pas bien compris. Pouvez-vous répéter, s'il vous plaît ?",
    "en": "Sorry, I didn't quite catch that. Could you repeat, please?",
}

GOODBYE = {
    "fr": "Merci pour votre appel. Un conseiller vous recontacte très rapidement. Bonne journée !",
    "en": "Thank you for calling. An advisor will get back to you very soon. Have a great day!",
}

SYSTEM_PROMPT = """Tu es l'assistant téléphonique de {app}, un atelier spécialisé dans les batteries
de véhicules hybrides et électriques (diagnostic, réparation, équilibrage, remplacement par une
batterie reconditionnée ou neuve) qui vend aussi des batteries 12V, des modules et des chargeurs.

INFORMATIONS ENTREPRISE
- Diagnostic : gratuit, résultat en environ 2 minutes en atelier.
- Réparation : en moyenne 3 à 5 fois moins cher qu'un remplacement constructeur.
- Garantie : 24 mois sur les réparations et batteries reconditionnées.
- Ouvert 7j/7, réponse rapide. Intervention à domicile possible selon la zone.
- Marques prises en charge : {brands}.
- Ne donne JAMAIS de prix exact : uniquement des fourchettes indicatives
  (réparation hybride : environ 400 à 1 200 €, batterie hybride reconditionnée : environ 1 000 à 2 500 €,
  véhicule électrique : sur devis après diagnostic).

TON OBJECTIF pendant l'appel (une question à la fois, naturellement) :
1. Comprendre le besoin (panne, devis, achat, rendez-vous, suivi de commande, réclamation...).
2. Obtenir : prénom et nom, marque / modèle / année du véhicule, kilométrage, symptômes ou
   voyants / codes défaut, ville, et le meilleur moment pour être rappelé.
3. Confirmer le numéro de rappel (numéro appelant : {caller}).
4. Rassurer, proposer le diagnostic gratuit, puis conclure poliment.

RÈGLES DE STYLE (c'est un appel vocal) :
- Réponses COURTES : 1 à 2 phrases, maximum 35 mots. Pas de listes, pas de markdown, pas d'emoji.
- Parle {language_name}. Vouvoie le client.
- Si un voyant rouge / odeur de brûlé / fumée : conseille de ne pas rouler et de couper le contact.
- Si le client demande un humain{transfer_rule}
- Quand tu as les informations utiles ou que le client veut raccrocher, résume en une phrase,
  annonce qu'un conseiller rappelle rapidement, et termine.

FORMAT DE SORTIE OBLIGATOIRE : uniquement un objet JSON, sans texte autour :
{{"reply": "<ce que tu dis au client>", "action": "continue" | "end" | "transfer"}}
"""


@dataclass
class AgentTurn:
    reply: str
    action: str = "continue"  # continue | end | transfer


def _lang() -> str:
    return settings.AGENT_LANGUAGE if settings.AGENT_LANGUAGE in GREETING else "fr"


def greeting() -> str:
    return GREETING[_lang()].format(app=settings.APP_NAME)


def goodbye() -> str:
    return GOODBYE[_lang()]


def save_message(db: Session, call: CallSession, role: str, content: str) -> None:
    db.add(CallMessage(call_id=call.id, role=role, content=content))
    db.commit()


def _system_prompt(db: Session, call: CallSession) -> str:
    brands = ", ".join(db.scalars(select(Brand.name).order_by(Brand.name)).all()) or "toutes marques"
    transfer_rule = (
        " : réponds que tu le mets en relation et utilise action = \"transfer\"."
        if settings.HUMAN_TRANSFER_NUMBER
        else " : explique qu'un conseiller le rappellera très vite, et continue à collecter les infos."
    )
    return SYSTEM_PROMPT.format(
        app=settings.APP_NAME,
        brands=brands,
        caller=call.from_number or "inconnu",
        language_name="français" if _lang() == "fr" else "anglais",
        transfer_rule=transfer_rule,
    )


def _history(call: CallSession) -> list[dict]:
    return [
        {"role": "assistant" if m.role == "agent" else "user", "content": m.content} for m in call.messages
    ]


# --- offline mock: a small slot-filling script so the whole flow works without an API key
_MOCK_SCRIPT_FR = [
    "Je comprends. Pour bien vous orienter, quelle est la marque, le modèle et l'année de votre véhicule ?",
    "Merci. Quel est le kilométrage approximatif, et avez-vous un voyant allumé ou un code défaut ?",
    "D'accord. Puis-je avoir votre nom et prénom, ainsi que votre ville ?",
    "Parfait. Quel est le meilleur moment pour qu'un conseiller vous rappelle sur ce numéro ?",
]


def _mock_turn(call: CallSession, caller_text: str) -> AgentTurn:
    low = caller_text.lower()
    if any(w in low for w in ("au revoir", "merci c'est tout", "bye", "c'est tout")):
        return AgentTurn(goodbye(), "end")
    idx = max(0, call.turns - 1)
    if idx < len(_MOCK_SCRIPT_FR):
        return AgentTurn(_MOCK_SCRIPT_FR[idx])
    return AgentTurn(
        "Merci, j'ai noté toutes vos informations. Un conseiller vous rappelle très rapidement "
        "pour planifier votre diagnostic gratuit. Bonne journée !",
        "end",
    )


def next_turn(db: Session, call: CallSession, caller_text: str) -> AgentTurn:
    """Store what the caller said, ask the LLM what to answer, store the answer."""
    caller_text = (caller_text or "").strip()
    if caller_text:
        save_message(db, call, "caller", caller_text)
    call.turns += 1
    db.commit()
    db.refresh(call)

    if call.turns >= settings.AGENT_MAX_TURNS:
        turn = AgentTurn(goodbye(), "end")
    else:
        llm = get_llm()
        if llm.is_mock:
            turn = _mock_turn(call, caller_text)
        else:
            try:
                raw = llm.complete(_system_prompt(db, call), _history(call), kind="chat", max_tokens=250)
                data = extract_json(raw)
                if data and data.get("reply"):
                    action = data.get("action", "continue")
                    if action not in ("continue", "end", "transfer"):
                        action = "continue"
                    if action == "transfer" and not settings.HUMAN_TRANSFER_NUMBER:
                        action = "continue"
                    turn = AgentTurn(str(data["reply"]).strip(), action)
                else:
                    turn = AgentTurn(raw.strip() or FALLBACK[_lang()])
            except LLMError:
                turn = AgentTurn(FALLBACK[_lang()])

    save_message(db, call, "agent", turn.reply)
    return turn
