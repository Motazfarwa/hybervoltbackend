"""Rule-based battery health estimator.

Gives the visitor an instant, explainable pre-diagnostic (health score, verdict,
price range). It is NOT a replacement for the in-workshop measurement: the result
page always invites the customer to book the free on-site diagnostic.
"""
from dataclasses import dataclass, field
from datetime import datetime

from app.models import FaultCode, Symptom, VehicleModel

SERVICE_BY_VERDICT = {
    "healthy": "diagnostic",
    "monitor": "equilibrage",
    "repair": "reparation",
    "replace": "remplacement",
}


@dataclass
class DiagnosticResult:
    health_score: int
    verdict: str
    recommended_service: str
    estimate_min: float
    estimate_max: float
    explanation: list[str] = field(default_factory=list)


def evaluate(
    model: VehicleModel | None,
    vehicle_year: int | None,
    mileage_km: int | None,
    symptoms: list[Symptom],
    codes: list[FaultCode],
    unknown_codes: list[str],
) -> DiagnosticResult:
    score = 100.0
    why: list[str] = []

    for s in symptoms:
        penalty = s.severity * 6
        score -= penalty
        why.append(f"Symptôme « {s.title} » (gravité {s.severity}/5) : -{penalty} pts")

    for c in codes:
        penalty = c.severity * 7
        score -= penalty
        why.append(f"Code {c.code} – {c.title} : -{penalty} pts")
        if not c.can_drive:
            why.append(f"⚠ Le code {c.code} indique qu'il est déconseillé de rouler avant contrôle.")

    for code in unknown_codes:
        score -= 10
        why.append(f"Code {code} non répertorié : -10 pts (vérification nécessaire)")

    if vehicle_year:
        age = max(0, datetime.now().year - vehicle_year)
        if age > 3:
            penalty = min(20, round((age - 3) * 1.5))
            score -= penalty
            why.append(f"Âge de la batterie (~{age} ans) : -{penalty} pts")

    if mileage_km and mileage_km > 50_000:
        penalty = min(20, (mileage_km - 50_000) // 10_000)
        if penalty:
            score -= penalty
            why.append(f"Kilométrage ({mileage_km:,} km) : -{penalty} pts".replace(",", " "))

    score = int(max(5, min(100, round(score))))

    if score >= 80:
        verdict = "healthy"
    elif score >= 60:
        verdict = "monitor"
    elif score >= 35:
        verdict = "repair"
    else:
        verdict = "replace"

    kwh = (model.battery_kwh if model and model.battery_kwh else 1.5)
    if verdict == "healthy":
        lo, hi = 0, 0
    elif verdict == "monitor":
        lo, hi = 0, 149 + kwh * 4
    elif verdict == "repair":
        lo, hi = 350 + kwh * 40, 650 + kwh * 70
    else:
        lo, hi = 900 + kwh * 110, 1500 + kwh * 160

    if not why:
        why.append("Aucun symptôme ni code défaut signalé : la batterie semble en bonne santé.")

    return DiagnosticResult(
        health_score=score,
        verdict=verdict,
        recommended_service=SERVICE_BY_VERDICT[verdict],
        estimate_min=round(lo, -1),
        estimate_max=round(hi, -1),
        explanation=why,
    )


CATEGORIES_BY_VERDICT = {
    "healthy": ["battery_12v", "charger"],
    "monitor": ["battery_12v", "hv_module", "charger"],
    "repair": ["hv_module", "hv_pack_reconditioned"],
    "replace": ["hv_pack_reconditioned", "hv_pack_new"],
}
