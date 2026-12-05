from twilio.request_validator import RequestValidator

from app.config import get_settings

BASE = "https://example.test"


def twilio_post(client, path, data):
    """POST like Twilio does, with a valid X-Twilio-Signature."""
    sig = RequestValidator("test-token").compute_signature(BASE + path, data)
    return client.post(path, data=data, headers={"X-Twilio-Signature": sig})


def test_catalog(client):
    stats = client.get("/api/stats").json()
    assert stats["brands"] >= 10 and stats["models"] >= 40
    brands = client.get("/api/brands").json()
    toyota = next(b for b in brands if b["slug"] == "toyota")
    models = client.get(f"/api/brands/{toyota['slug']}/models").json()
    assert any(m["name"] == "Prius III" for m in models)
    assert client.get("/api/fault-codes?q=P0A80").json()[0]["code"] == "P0A80"
    assert len(client.get("/api/symptoms").json()) == 10
    guides = client.get("/api/guides").json()
    assert client.get(f"/api/guides/{guides[0]['slug']}").json()["content"]


def test_diagnostic_and_products(client):
    prius = client.get("/api/models/toyota-prius-iii").json()
    symptoms = client.get("/api/symptoms").json()
    r = client.post("/api/diagnostics", json={
        "vehicle_model_id": prius["id"], "vehicle_year": 2011, "mileage_km": 210000,
        "symptom_ids": [symptoms[0]["id"], symptoms[1]["id"]], "fault_codes": ["p0a80", "X1234"],
    })
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["verdict"] in ("repair", "replace") and d["health_score"] < 60
    assert d["recommended_products"]
    r = client.post(f"/api/diagnostics/{d['reference']}/contact",
                    json={"customer_name": "Client Test", "email": "client@example.com", "phone": "0600000001"})
    assert r.json()["customer_name"] == "Client Test"

    products = client.get(f"/api/products?model_id={prius['id']}").json()
    assert products
    p = products[0]
    stock = p["stock"]
    r = client.post("/api/orders", json={
        "customer_name": "Client Test", "email": "client@example.com", "phone": "0600000001",
        "address": "1 rue Exemple", "city": "Ville", "items": [{"product_id": p["id"], "quantity": 1}],
    })
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["total"] == p["price"] + 89
    assert client.get(f"/api/products/{p['slug']}").json()["stock"] == stock - 1
    assert client.get(f"/api/orders/{order['reference']}?email=CLIENT@EXAMPLE.COM").status_code == 200


def test_contact(client):
    r = client.post("/api/contact", json={"name": "Client Test", "email": "client@example.com",
                                          "phone": "0600000001", "message": "Devis"})
    assert r.status_code == 201


def test_twilio_call_flow_reports_to_manager(client, admin_headers, fake_smtp):
    sid = "CA_test_123"
    # signature is enforced
    assert client.post("/api/voice/incoming", data={"CallSid": sid}).status_code == 403

    r = twilio_post(client, "/api/voice/incoming", {"CallSid": sid, "From": "+33600000001", "To": "+33100000000"})
    assert r.status_code == 200 and "<Gather" in r.text and "Bonjour" in r.text

    for said in ["Mon voyant système hybride est allumé, je voudrais un devis",
                 "Une Toyota Prius de 2012", "180000 km et code P0A80",
                 "Client Test, ville de test"]:
        r = twilio_post(client, "/api/voice/respond", {"CallSid": sid, "SpeechResult": said})
        assert r.status_code == 200 and "<Say" in r.text

    r = twilio_post(client, "/api/voice/status", {"CallSid": sid, "CallStatus": "completed", "CallDuration": "95"})
    assert r.status_code == 204

    # the background task has run: report stored + emailed to the manager
    assert len(fake_smtp.sent) == 1
    msg = fake_smtp.sent[0]
    assert msg["To"] == get_settings().MANAGER_EMAIL
    assert "Rapport" in msg.get_body(("html",)).get_content()

    calls = client.get("/api/admin/calls", headers=admin_headers).json()
    call = next(c for c in calls if c["call_sid"] == sid)
    detail = client.get(f"/api/admin/calls/{call['id']}", headers=admin_headers).json()
    assert detail["duration_seconds"] == 95
    assert len([m for m in detail["messages"] if m["role"] == "caller"]) == 4
    assert detail["report"]["email_sent"] is True
    assert detail["report"]["caller_intent"] == "devis"

    # duplicate status callback does not send twice
    twilio_post(client, "/api/voice/status", {"CallSid": sid, "CallStatus": "completed", "CallDuration": "95"})
    assert len(fake_smtp.sent) == 1

    # manual re-send from the dashboard
    r = client.post(f"/api/admin/calls/{call['id']}/reprocess", headers=admin_headers)
    assert r.status_code == 200 and len(fake_smtp.sent) == 2


def test_web_assistant_flow(client, fake_smtp):
    start = client.post("/api/calls/web/start", json={}).json()
    sid = start["call_sid"]
    r = client.post(f"/api/calls/web/{sid}/message", json={"message": "Bonjour, je veux acheter une batterie 12V"})
    assert r.status_code == 200 and not r.json()["ended"]
    assert client.post(f"/api/calls/web/{sid}/end").status_code == 204
    assert len(fake_smtp.sent) == 1
    assert client.post(f"/api/calls/web/{sid}/message", json={"message": "encore"}).status_code == 409


def test_admin_protected(client, admin_headers):
    assert client.get("/api/admin/stats").status_code == 401
    s = client.get("/api/admin/stats", headers=admin_headers).json()
    assert s["calls_total"] >= 1 and s["orders_total"] >= 1
