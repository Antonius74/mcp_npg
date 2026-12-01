"""UCP + AP2 + Nexi S2S flight-booking demonstration portal."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
import uuid
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt
import streamlit as st
from ap2.sdk.generated.checkout_mandate import CheckoutMandate
from ap2.sdk.generated.open_checkout_mandate import (
    AllowedMerchants,
    Item as CheckoutItem,
    LineItemRequirements,
    LineItems,
    OpenCheckoutMandate,
)
from ap2.sdk.generated.open_payment_mandate import (
    AgentRecurrence,
    AllowedPayees,
    AllowedPaymentInstruments,
    AmountRange,
    Budget,
    Frequency,
    OpenPaymentMandate,
)
from ap2.sdk.generated.payment_mandate import PaymentMandate
from ap2.sdk.generated.types.amount import Amount
from ap2.sdk.generated.types.checkout import Checkout
from ap2.sdk.generated.types.merchant import Merchant
from ap2.sdk.generated.types.payment_instrument import PaymentInstrument
from ap2.sdk.mandate import MandateClient
from ap2.sdk.utils import compute_sha256_b64url
from jwcrypto.jwk import JWK

from mcp_runtime import ClientCredentials, call_mcp_tool
from ecommerce_agent import ollama_available_models, run_agent_turn
from run_demo import new_gateway_order_id

UCP_URL = os.getenv("FLIGHT_UCP_URL", "http://127.0.0.1:8083")
MCP_URL = os.getenv("NPG_MCP_URL", "http://127.0.0.1:8082/mcp")
NPG_SVS_BASES = {
    "test": "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
    "staging": "https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
    "production": "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
}


class JsonSerializableOpenPaymentMandate(OpenPaymentMandate):
    """Make AP2 SDK 0.1 serialize nested enums using canonical JSON values."""

    def model_dump(self, *args, **kwargs):
        kwargs["mode"] = "json"
        return super().model_dump(*args, **kwargs)


def _mcp_result_data(result: object) -> dict:
    if getattr(result, "isError", False):
        detail = "\n".join(item.text for item in result.content if getattr(item, "text", None))
        raise RuntimeError(detail or "MCP tool call failed")
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    content = "\n".join(item.text for item in result.content if getattr(item, "text", None))
    data = json.loads(content) if content else {}
    if isinstance(data, dict) and "result" in data and isinstance(data["result"], dict):
        return data["result"]
    return data if isinstance(data, dict) else {"result": data}


def _redact_detail(value, key: str = ""):
    normalized = "".join(character for character in key.lower() if character.isalnum())
    sensitive = {
        "apikey", "xnpgapikey", "authorization", "mcpahttoken",
        "pan", "cvv", "cvc", "expirydate", "nonce", "checkoutjwt",
        "checkoutmandate", "paymentmandate", "checkoutpresentation", "paymentpresentation",
        "paymentreceiptjwt", "threedsauthrequest",
    }
    if normalized in sensitive or normalized.endswith("jwt") or normalized.endswith("privatekey"):
        raw = str(value)
        return {"redacted": True, "bytes": len(raw), "sha256": hashlib.sha256(raw.encode()).hexdigest()[:16]}
    if isinstance(value, dict):
        return {str(k): _redact_detail(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_detail(item, key) for item in value]
    if isinstance(value, str):
        result = value
        for secret_key in (
            "nexi_api_key", "mcp_auth_token", "s2s_pan", "s2s_expiry", "s2s_cvv",
            "openai_api_key", "gemini_api_key",
        ):
            secret = st.session_state.get(secret_key, "")
            if secret:
                result = result.replace(secret, "[redacted]")
        if normalized in {"threedsauthurl", "url"}:
            parsed = urlsplit(result)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}{parsed.path} [query omessa]"
        return result[:6000]
    return value


def add_protocol_event(protocol: str, event: str, details: dict) -> None:
    """Append protocol diagnostics after removing credentials and reusable tokens."""
    history = st.session_state.setdefault("protocol_trace", [])
    history.append({
        "time": datetime.now().astimezone().strftime("%H:%M:%S"),
        "protocol": protocol,
        "event": event,
        "details": _redact_detail(details),
    })
    del history[:-200]


def _format_wallet_pan_input() -> None:
    digits = "".join(character for character in str(st.session_state.get("wallet_input_pan", "")) if character.isdigit())[:19]
    st.session_state.wallet_input_pan = " ".join(digits[index:index + 4] for index in range(0, len(digits), 4))


def _format_wallet_cvv_input() -> None:
    st.session_state.wallet_input_cvv = "".join(
        character for character in str(st.session_state.get("wallet_input_cvv", "")) if character.isdigit()
    )[:3]


def _clear_wallet_cvv_for_selection() -> None:
    st.session_state.wallet_input_cvv = ""
    st.session_state.wallet_payment_cvv = ""
    st.session_state.wallet_cvv_card_id = None


def _selected_demo_wallet_card() -> dict | None:
    cards = st.session_state.get("demo_wallet_instruments", [])
    selected_id = st.session_state.get("demo_wallet_selected_id")
    return next((card for card in cards if card["id"] == selected_id), None)


def _prepare_ap2_mandate_draft(
    arguments: dict,
    flight: dict,
    price_eur: float,
    user_text: str,
) -> dict:
    """Handle an explicit chat request by signing locally or leaving a wallet-dependent draft."""
    if st.session_state.get("mandate") or st.session_state.get("authorization"):
        return {"error": "Esiste già un mandato o un'autorizzazione attiva; completa o annulla il flusso corrente prima di prepararne un altro."}
    try:
        limit_eur = float(arguments.get("max_price_eur"))
    except (TypeError, ValueError):
        return {"error": "Indica una soglia massima in euro prima di preparare il mandato AP2."}
    if not math.isfinite(limit_eur) or not 10 <= limit_eur <= 2500:
        return {"error": "La soglia del mandato AP2 deve essere tra 10 e 2.500 EUR."}
    limit_eur = round(limit_eur, 2)
    explicit_action = re.search(
        r"\b(?:compra|comopra|acquista|prenota|genera|crea|prepara|firma|autorizza)\w*\b",
        user_text,
        re.IGNORECASE,
    )
    threshold_context = re.search(
        r"\b(?:sotto|inferiore|minore|meno di|fino a|massimo|budget|entro|raggiunge|raggiungere)\b",
        user_text,
        re.IGNORECASE,
    )
    requested_values = [
        float(value.replace(",", "."))
        for value in re.findall(r"\d+(?:[.,]\d{1,2})?", user_text)
    ]
    if (
        not explicit_action
        or not threshold_context
        or not any(abs(value - limit_eur) < 0.01 for value in requested_values)
        or re.search(r"\bnon\s+(?:comprare|compra|acquistare|acquista|prenotare|prenota|generare|creare|firmare|autorizzare)\b", user_text, re.IGNORECASE)
    ):
        return {"error": "Per firmare il mandato serve una richiesta esplicita di acquisto con una soglia indicata chiaramente."}
    flight_title = f"{flight['origin']} → {flight['destination']} · {flight['departure']}"
    draft = {
        "max_price_eur": limit_eur,
        "flight_id": flight["id"],
        "flight_title": flight_title,
        "current_price_eur": round(price_eur, 2),
        "created_from": "richiesta esplicita nella chat e-commerce",
    }
    st.session_state.ap2_mandate_draft = draft
    st.session_state.open_mandate_threshold_eur = limit_eur
    st.session_state.open_mandate_consent = False
    card = _selected_demo_wallet_card()
    if card:
        st.session_state.ap2_mandate_request_pending = True
    add_protocol_event("AP2", "Agente → portale · richiesta mandato AP2", {
        "from": "Agente e-commerce · tool prepare_ap2_purchase_mandate",
        "to": "Aero Demo · area revisione AP2",
        "flight_id": flight["id"],
        "flight": flight_title,
        "max_price_eur": limit_eur,
        "currency": "EUR",
        "current_price_eur": round(price_eur, 2),
        "wallet_ready": bool(card),
        "signed": False,
        "payment_started": False,
        "signature_trigger": "richiesta esplicita dell'utente in chat" if card else "wallet non configurato",
        "next_action": "Firma locale del wallet in questa sessione; nessuna richiesta Nexi." if card else "Configura il wallet per poter firmare nel portale.",
    })
    return {
        "status": "signature_requested" if card else "draft_ready_wallet_required",
        "flight": flight_title,
        "max_price_eur": limit_eur,
        "currency": "EUR",
        "current_price_eur": round(price_eur, 2),
        "wallet_ready": bool(card),
        "requires_user_signature": not bool(card),
        "signed": False,
        "payment_started": False,
        "next_step": "Il wallet locale firmerà ora il mandato richiesto; non verrà creato alcun ordine né avviato alcun pagamento." if card else "Configura il wallet, rivedi la bozza AP2 nel portale e premi Firma mandato AP2 di acquisto.",
    }


def _save_demo_wallet_card() -> None:
    """Save a test card; keep CVV only as session memory for its next payment."""
    pan = "".join(character for character in str(st.session_state.get("wallet_input_pan", "")) if character.isdigit())
    cvv = str(st.session_state.get("wallet_input_cvv", ""))
    selected_card = _selected_demo_wallet_card()
    if not pan and selected_card:
        if not cvv.isdigit() or len(cvv) != 3:
            st.session_state.demo_wallet_error = "Inserisci un CVV di test di 3 cifre per la carta selezionata."
            return
        st.session_state.wallet_payment_cvv = cvv
        st.session_state.wallet_cvv_card_id = selected_card["id"]
        st.session_state.wallet_input_cvv = ""
        st.session_state.demo_wallet_error = ""
        st.session_state.demo_wallet_message = f"CVV pronto per il prossimo pagamento della carta •••• {selected_card['last4']}."
        return
    month = str(st.session_state.get("wallet_input_expiry_month", ""))
    year = st.session_state.get("wallet_input_expiry_year")
    if not pan.isdigit() or not 12 <= len(pan) <= 19:
        st.session_state.demo_wallet_error = "Inserisci un PAN di test valido (12–19 cifre)."
        return
    if not cvv.isdigit() or len(cvv) != 3:
        st.session_state.demo_wallet_error = "Inserisci un CVV di test di 3 cifre."
        return
    if month not in {f"{value:02d}" for value in range(1, 13)} or not isinstance(year, int):
        st.session_state.demo_wallet_error = "Seleziona mese e anno di scadenza della carta."
        return
    if (year, int(month)) < (date.today().year, date.today().month):
        st.session_state.demo_wallet_error = "La scadenza selezionata è già passata."
        return
    instrument = {
        "id": f"flight-demo-card-{uuid.uuid4().hex[:12]}",
        "pan": pan,
        "expiry_date": f"{month}{year % 100:02d}",
        "last4": pan[-4:],
    }
    instruments = list(st.session_state.get("demo_wallet_instruments", []))
    instruments.append(instrument)
    st.session_state.demo_wallet_instruments = instruments
    st.session_state.demo_wallet_selected_id = instrument["id"]
    st.session_state.wallet_payment_cvv = cvv
    st.session_state.wallet_cvv_card_id = instrument["id"]
    st.session_state.demo_wallet_error = ""
    st.session_state.demo_wallet_message = f"Carta •••• {instrument['last4']} salvata nel wallet di sessione."
    add_protocol_event("AP2", "Titolare → wallet di test · aggiunta strumento", {
        "from": "Utente / titolare",
        "to": "Wallet di test locale Aero Demo",
        "payment_instrument_id": instrument["id"],
        "displayed_card": f"•••• {instrument['last4']}",
        "fields_received": {"PAN": "[redacted]", "expiryMonth": month, "expiryYear": year},
        "storage": "PAN e scadenza nel wallet della sessione; CVV tenuto temporaneamente in memoria per il prossimo pagamento e mai persistito",
        "model_provider_receives_fields": False,
    })
    st.session_state.wallet_input_pan = ""
    st.session_state.wallet_input_cvv = ""
    st.session_state.wallet_input_expiry_month = "12"
    st.session_state.wallet_input_expiry_year = date.today().year + 3


def _queue_wallet_payment() -> None:
    """Keep CVV only long enough for this one payment request, then clear its UI field."""
    st.session_state.wallet_payment_cvv_pending = str(
        st.session_state.get("wallet_payment_cvv", "")
    )
    st.session_state.wallet_payment_requested = True
    st.session_state.wallet_payment_cvv = ""
    st.session_state.wallet_cvv_card_id = None
    st.session_state.demo_wallet_message = ""


def _simulate_nexi_payment(
    authorization: dict,
    wallet_card: dict,
    processor_scenario: str,
    acquirer_scenario: str,
) -> dict:
    """Record a clearly synthetic UCP/AP2/Nexi conversation without network calls."""
    simulation_id = f"TEST-{uuid.uuid4().hex[:12].upper()}"
    endpoint = f"{NPG_SVS_BASES[authorization['environment']]}/order/init"
    amount = int(authorization["amount"])
    currency = authorization.get("currency", "EUR")
    instrument_id = authorization.get("payment_instrument_id", wallet_card.get("id", "demo-card"))

    add_protocol_event("UCP · test", "Checkout pronto per pagamento", {
        "mode": "staging — test locale; nessuna nuova richiesta Nexi",
        "checkout_id": authorization.get("checkout_id"),
        "order_id": authorization.get("order_id"),
        "checkout_status": "ready_for_complete",
        "total_minor_units": amount,
        "currency": currency,
        "note": "Checkout UCP locale già firmato dal merchant e legato al mandato AP2 della sessione.",
    })
    add_protocol_event("AP2 · test", "PaymentMandate già verificato dal server MCP", {
        "mode": "Riepilogo dell'autorizzazione precedente; nessuna nuova richiesta MCP",
        "authorization_id": authorization.get("authorization_id"),
        "authorization_status": "authorized al termine della verifica AP2",
        "payment_instrument_id": instrument_id,
        "amount_minor_units": amount,
        "currency": currency,
        "gateway_payment_started": False,
    })
    add_protocol_event("Nexi S2S · test", "Client/server → Nexi · POST /order/init", {
        "mode": "staging — test locale; il server MCP non contatta Nexi",
        "from": "Merchant Aero Demo → server MCP mcp_npg → gateway test locale",
        "to": "Nexi NPG (destinazione rappresentata, non contattata)",
        "endpoint_as_configured": endpoint,
        "headers": {"X-Api-Key": "[omessa]", "Correlation-Id": simulation_id},
        "request_body": {
            "card": {"pan": f"[redacted] •••• {wallet_card['last4']}", "expiryDate": "[redacted]", "cvv": "[redacted]"},
            "order": {"orderId": authorization.get("order_id"), "amount": str(amount), "currency": currency},
            "paymentSession": {"action": "PAY", "amount": str(amount), "capture": "IMPLICIT"},
        },
        "routing_labels": {
            "processor": processor_scenario,
            "acquirer": acquirer_scenario,
            "sent_to_gateway": False,
        },
    })
    add_protocol_event("Nexi S2S · test", "Risposta init di test", {
        "mode": "staging — test locale",
        "http_status": 200,
        "operation_id": simulation_id,
        "operationResult": "THREEDS_IN_PROGRESS",
        "threeDSAuthUrl": "[ACS di test; nessuna navigazione avviata]",
        "note": "Esito generato localmente; non proviene dal gateway Nexi staging.",
    })
    add_protocol_event("3DS · test", "ACS issuer di test → merchant", {
        "mode": "staging — test locale",
        "cardholder_authentication": "SUCCESS (test locale)",
        "issuer": "non contattato",
        "note": "Nessun redirect browser e nessuna autenticazione 3DS reale.",
    })
    add_protocol_event("Nexi S2S · test", "Server MCP → Nexi · POST /operation/{id}/pay", {
        "mode": "staging — test locale; nessuna richiesta HTTP inviata",
        "operation_id": simulation_id,
        "request_body": None,
        "Idempotency-Key": f"test-{simulation_id.lower()}",
    })
    add_protocol_event("Nexi S2S · test", "Risposta pagamento di test", {
        "mode": "staging — test locale",
        "http_status": 200,
        "operation_id": simulation_id,
        "operationResult": "EXECUTED",
        "amount_minor_units": amount,
        "currency": currency,
        "issuer_or_scheme": "non contattati; nessun esito reale",
    })
    add_protocol_event("AP2 · test", "Payment Receipt rappresentativa", {
        "mode": "staging — test locale; non è una ricevuta AP2 firmata",
        "status": "Success (test locale)",
        "psp_confirmation_id": simulation_id,
        "signed_jwt": False,
        "issuer": "nessun processore reale ha emesso la ricevuta",
    })
    return {
        "mode": "test",
        "status": "Success",
        "gateway_status": "TEST_EXECUTED",
        "operation_id": simulation_id,
        "payment_receipt": {
            "status": "Success (test locale)",
            "psp_confirmation_id": simulation_id,
            "signed": False,
        },
    }


def _exception_summary(exc: Exception, *secrets: str) -> str:
    """Unwrap TaskGroup/ExceptionGroup errors into actionable leaf messages."""
    children = getattr(exc, "exceptions", None)
    if children:
        message = "; ".join(
            part for part in (_exception_summary(child, *secrets) for child in children) if part
        )
    else:
        message = str(exc) or type(exc).__name__
    for secret in secrets:
        if secret:
            message = message.replace(secret, "[redacted]")
    return message


def _call(credentials: ClientCredentials, tool: str, args: dict) -> dict:
    add_protocol_event("AP2", f"MCP request · {tool}", {
        "from": "Merchant · client MCP Aero Demo",
        "to": "mcp_npg · server MCP",
        "transport": "MCP Streamable HTTP",
        "endpoint": credentials.mcp_url,
        "authentication": "Authorization: Bearer [redacted]",
        "tool": tool,
        "arguments": args,
    })
    try:
        result = _mcp_result_data(asyncio.run(call_mcp_tool(credentials, tool, args)))
    except Exception as exc:
        add_protocol_event("AP2", f"MCP error · {tool}", {
            "from": "mcp_npg · server MCP",
            "to": "Merchant · client MCP Aero Demo",
            "error": str(exc),
        })
        raise
    add_protocol_event("AP2", f"MCP response · {tool}", {
        "from": "mcp_npg · server MCP",
        "to": "Merchant · client MCP Aero Demo",
        "tool": tool,
        "result": result,
    })
    return result


@st.cache_data(ttl=15, show_spinner=False)
def ollama_models(base_url: str) -> tuple[list[str], str]:
    try:
        return ollama_available_models(base_url), ""
    except Exception as exc:
        return [], str(exc)


def ucp_request(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    idempotency: bool = False,
    track: bool = True,
) -> tuple[dict, int]:
    url = f"{UCP_URL.rstrip('/')}{path}"
    headers = {"UCP-Agent": f'profile="{UCP_URL.rstrip("/")}/.well-known/ucp"'}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if method.upper() != "GET":
        headers["Request-Id"] = str(uuid.uuid4())
    if idempotency:
        headers["Idempotency-Key"] = str(uuid.uuid4())
    request_details = {"method": method.upper(), "url": url, "headers": headers}
    if body is not None:
        request_details["body"] = body
    if track:
        add_protocol_event("UCP", f"{method.upper()} {path}", {
            "from": "Merchant · client Aero Demo",
            "to": "Merchant backend · UCP REST",
            "transport": "HTTP REST",
            "request": request_details,
        })
    with httpx.Client(timeout=10) as client:
        response = client.request(method.upper(), url, headers=headers, json=body)
    try:
        data = response.json()
    except ValueError:
        data = {"response_text": response.text[:3000]}
    if track:
        add_protocol_event("UCP", f"{method.upper()} {path} · response", {
            "from": "Merchant backend · UCP REST",
            "to": "Merchant · client Aero Demo",
            "status": response.status_code,
            "body": data,
        })
    response.raise_for_status()
    return data, response.status_code


def _make_checkout_jwt(ucp_checkout: dict) -> tuple[str, Checkout, str]:
    checkout = Checkout.model_validate(ucp_checkout)
    order_id = new_gateway_order_id()
    now = int(time.time())
    claims = {
        **checkout.model_dump(mode="json"),
        "ucp": ucp_checkout.get("ucp", {}),
        "iss": UCP_URL,
        "aud": MCP_URL,
        "iat": now,
        "exp": now + 300,
        "jti": str(uuid.uuid4()),
        "npg_order_id": order_id,
    }
    key = Path(os.environ["FLIGHT_UCP_CHECKOUT_PRIVATE_KEY"]).read_bytes()
    token = jwt.encode(
        claims,
        key,
        algorithm="ES256",
        headers={"kid": os.environ["FLIGHT_UCP_CHECKOUT_KID"], "typ": "JWT"},
    )
    return token, checkout, order_id


def _card_network_from_pan(pan: str) -> str:
    """Return a display-only scheme label; never retain or trace the PAN."""
    digits = "".join(character for character in pan if character.isdigit())
    if digits.startswith("4"):
        return "Visa (ricavato dal prefisso della carta di test)"
    if digits[:2].isdigit() and 51 <= int(digits[:2]) <= 55:
        return "Mastercard (ricavato dal prefisso della carta di test)"
    if len(digits) >= 4 and 2221 <= int(digits[:4]) <= 2720:
        return "Mastercard (ricavato dal prefisso della carta di test)"
    return "Circuito non riconosciuto dal client; lo determina il gateway sulla carta"


st.set_page_config(page_title="Aero Demo · UCP AP2 Nexi", page_icon="✈️", layout="centered")
st.title("✈️ Aero Demo")
st.caption("Prenotazione volo con UCP Checkout, mandato AP2 a soglia e pagamento Nexi NPG.")
st.info(
    "Demo locale: il prezzo del volo è simulato. Il mandato firmato limita l'acquisto alla soglia che imposti. "
    "La carta passa dal client al server MCP e da lì a Nexi; provider LLM, chat e tool di catalogo non ricevono i dati carta."
)

with st.expander("Ruoli, confini e percorso del pagamento", expanded=True):
    st.markdown(
        """
        | Componente | Ruolo preciso in questa demo |
        |---|---|
        | **Utente / titolare** | Scrive una richiesta esplicita con la soglia d'acquisto; configura il wallet demo e completa l'eventuale verifica 3-D Secure prima del pagamento. |
        | **Agente e-commerce** | Interpreta la richiesta con il provider LLM e consulta il catalogo UCP. Su richiesta esplicita con soglia, inoltra al wallet locale la firma dei mandate AP2; non ha accesso alle chiavi, non crea ordini e non avvia pagamenti. |
        | **Provider LLM** | Il daemon Ollama gira sul computer indicato. I modelli locali elaborano lì; i modelli Ollama `:cloud` / `-cloud` elaborano sui server Ollama e ricevono prompt, cronologia e risultati UCP. Anche OpenAI e Gemini sono remoti. Credenziali e dati carta non sono inviati ai provider LLM. Anthropic non è configurato in questa demo. |
        | **Merchant: Aero Demo** | È il venditore. Espone catalogo e checkout UCP, determina prezzo/ordine, raccoglie il consenso e orchestra il client MCP. L'inventario voli è simulato. |
        | **Client MCP del merchant** | Traduce le azioni esplicite del portale in chiamate MCP e trasporta le credenziali gateway per il solo flusso S2S. |
        | **Server MCP: mcp_npg** | Verifica token MCP, challenge e vincoli AP2, blocca i replay e chiama l'API Nexi. Non è merchant, circuito o banca. |
        | **Nexi NPG / XPay** | È il gateway/API di pagamento chiamato dal server. Riceve richieste S2S e restituisce identificativo operazione, passaggio 3DS ed esito. |
        | **Payment processor / piattaforma di elaborazione** | Riceve/elabora la richiesta tecnica di pagamento e coordina le integrazioni di acquiring, rischio e autorizzazione secondo il prodotto/contratto. Può essere Nexi o un partner; in alcune offerte il ruolo si sovrappone al gateway. Qui non è un endpoint separato osservabile. |
        | **Acquirer / banca acquiring** | Soggetto che acquisisce i pagamenti per il merchant e regola il rapporto di acquiring. Può essere Nexi oppure una banca come Intesa Sanpaolo, secondo contratto e profilo terminale. Non è la banca emittente della carta. |
        | **Circuito: Visa / Mastercard** | Rete che instrada messaggi tra acquirer e banca emittente secondo carta e routing. Non è il gateway né la banca che approva. Il dettaglio non è esposto dal mock. |
        | **Issuer / banca emittente** | Banca che ha emesso la carta e decide l'autorizzazione. La componente ACS può chiedere l'autenticazione 3DS; il merchant vede solo gli esiti restituiti dal gateway. |
        | **UCP / AP2** | UCP descrive discovery, catalogo e checkout merchant; AP2 trasporta mandate e vincoli firmati. Non sono circuiti di carte e non sostituiscono Nexi. |
        """
    )
    st.caption(
        "Percorso chat: utente → chat merchant → provider LLM → ricerca UCP o bozza mandato AP2 → portale merchant. "
        "Percorso acquisto: consenso → mandate AP2 → client/server MCP → Nexi NPG → processor/acquirer configurato → circuito → issuer; l'esito torna verso merchant e utente. "
        "Processor e acquirer possono appartenere allo stesso gruppo oppure essere soggetti distinti. La tratta interna gateway/processor/acquirer/circuito/issuer è spiegata ma non intercettata."
    )

for key, default in (
    ("mandate", None),
    ("authorization", None),
    ("ap2_mandate_draft", None),
    ("payment_init", None),
    ("payment_result", None),
    ("ucp_completion", None),
    ("payment_outcome_logged", False),
    ("ecom_chat", []),
    ("protocol_trace", []),
):
    if key not in st.session_state:
        st.session_state[key] = default

# Convenient, non-production values for the local demo. The CVV remains only
# in Streamlit session memory and _save_demo_wallet_card moves/clears it using
# the same one-payment lifecycle as a manually entered value.
if not st.session_state.get("wallet_defaults_initialized"):
    if not st.session_state.get("demo_wallet_instruments") and not st.session_state.get("mandate"):
        st.session_state.wallet_input_pan = "4111 1111 1111 1111"
        st.session_state.wallet_input_expiry_month = "12"
        st.session_state.wallet_input_expiry_year = date.today().year + 3
    if not st.session_state.get("payment_init") and not st.session_state.get("payment_result"):
        st.session_state.wallet_input_cvv = "123"
    st.session_state.wallet_defaults_initialized = True

try:
    first_load = not st.session_state.get("ucp_bootstrap_logged", False)
    profile_data, _ = ucp_request("GET", "/.well-known/ucp", track=first_load)
    flight, _ = ucp_request("GET", "/demo/flight", track=first_load)
    st.session_state.ucp_bootstrap_logged = True
except Exception as exc:
    st.error(f"Merchant UCP non raggiungibile ({UCP_URL}). Avvia il runner dalla guida. Dettaglio: {exc}")
    st.stop()

st.markdown("### Roma → Londra")
st.write(f"**Volo {flight['id']}** · {flight['departure']} · 1 passeggero")
price_eur = flight["price"] / 100
if "open_mandate_threshold_eur" not in st.session_state:
    st.session_state.open_mandate_threshold_eur = min(199.0, max(10.0, price_eur - 1))
st.metric("Prezzo attuale", f"€ {price_eur:,.2f}")
st.caption(f"Profilo UCP rilevato · versione {profile_data['ucp']['version']} · Checkout REST {UCP_URL}/ucp/v1")

with st.container(border=True):
    st.subheader("Wallet di test · configura la carta Nexi staging")
    st.caption(
        "Aggiungi una carta Nexi di test al wallet locale. PAN e scadenza restano nella sessione Streamlit; il CVV è tenuto solo temporaneamente in memoria per il prossimo pagamento e non viene mai scritto su disco."
    )
    wallet_cards = st.session_state.get("demo_wallet_instruments", [])
    wallet_card = _selected_demo_wallet_card()
    wallet_locked = bool(st.session_state.get("mandate") or st.session_state.get("authorization"))
    wallet_can_supply_cvv = not (st.session_state.get("payment_init") or st.session_state.get("payment_result"))
    if wallet_cards:
        st.selectbox(
            "Carta selezionata nel wallet",
            options=[card["id"] for card in wallet_cards],
            key="demo_wallet_selected_id",
            on_change=_clear_wallet_cvv_for_selection,
            format_func=lambda card_id: next(
                f"Carta •••• {card['last4']} · scade {card['expiry_date'][:2]}/{card['expiry_date'][2:]}"
                for card in wallet_cards if card["id"] == card_id
            ),
            disabled=wallet_locked,
        )
        wallet_card = _selected_demo_wallet_card()
        st.success(f"Carta test selezionata · •••• {wallet_card['last4']}")
    else:
        st.warning("Nessuna carta configurata. Inserisci qui i dati di test Nexi staging prima di firmare il mandato.")
    st.text_input(
        "Numero carta di test",
        max_chars=23,
        placeholder="1234 5678 9012 3456",
        key="wallet_input_pan",
        on_change=_format_wallet_pan_input,
        disabled=wallet_locked,
    )
    wallet_expiry_month_col, wallet_expiry_year_col, wallet_cvv_col = st.columns([1.2, 1, 0.8])
    today = date.today()
    italian_months = [
        "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
        "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre",
    ]
    with wallet_expiry_month_col:
        month_options = [f"{month:02d}" for month in range(1, 13)]
        st.selectbox(
            "Mese (MM)",
            options=month_options,
            format_func=lambda month: f"{italian_months[int(month) - 1]} ({month})",
            key="wallet_input_expiry_month",
            disabled=wallet_locked,
        )
    with wallet_expiry_year_col:
        st.selectbox(
            "Anno (AAAA)",
            options=list(range(today.year, today.year + 16)),
            format_func=lambda year: f"{year} · {year % 100:02d}",
            key="wallet_input_expiry_year",
            disabled=wallet_locked,
        )
    with wallet_cvv_col:
        st.text_input(
            "CVV",
            type="password",
            max_chars=3,
            placeholder="•••",
            key="wallet_input_cvv",
            on_change=_format_wallet_cvv_input,
            disabled=wallet_locked and not (wallet_card and wallet_can_supply_cvv),
            help="Tre cifre. Usato solo per il prossimo pagamento e non salvato nella carta.",
        )
    st.button(
        "Usa CVV per la carta selezionata" if wallet_card and not st.session_state.get("wallet_input_pan") else "Salva carta nel wallet",
        on_click=_save_demo_wallet_card,
        type="primary",
        disabled=(wallet_locked and not (wallet_card and wallet_can_supply_cvv))
        or (not st.session_state.get("wallet_input_pan") and not wallet_card),
    )
    if wallet_locked:
        st.caption("Carta bloccata per questa autorizzazione AP2; termina o annulla il flusso prima di configurare un altro strumento.")
    if st.session_state.get("demo_wallet_error"):
        st.error(st.session_state.demo_wallet_error)
    if st.session_state.get("demo_wallet_message"):
        st.success(st.session_state.demo_wallet_message)
    st.caption(
        "Il numero carta viene formattato a gruppi di 4 cifre. La scadenza richiede solo mese e anno (nessun giorno), in formato MMYY. "
        "Per una carta già nel wallet inserisci di nuovo il CVV e premi ‘Usa CVV’; viene cancellato dopo il tentativo di pagamento. "
        "Simulazione didattica, non tokenizzazione: usa solo carte di test."
    )

chat_col, detail_col = st.columns([1.1, 1])
with chat_col:
    st.subheader("Assistente e-commerce · provider LLM")
    if st.button("Nuova chat", key="clear_ecom_chat", disabled=not st.session_state.ecom_chat):
        st.session_state.ecom_chat.clear()
        st.rerun()
    provider_label = st.selectbox(
        "Provider del modello",
        ["Ollama locale o cloud", "OpenAI API", "Google Gemini API"],
        key="flight_llm_provider",
    )
    provider = {
        "Ollama locale o cloud": "ollama",
        "OpenAI API": "openai",
        "Google Gemini API": "gemini",
    }[provider_label]
    ollama_url = os.getenv("OLLAMA_URL", "http://localhost:11434")
    api_key = ""
    if provider == "ollama":
        ollama_url = st.text_input("Endpoint Ollama", value=ollama_url, key="flight_ollama_url")
        model_col, refresh_col = st.columns([4, 1])
        models, ollama_error = ollama_models(ollama_url.strip())
        with refresh_col:
            if st.button("↻", key="refresh_flight_models", help="Aggiorna i modelli disponibili nell'istanza Ollama"):
                ollama_models.clear()
                st.rerun()
        with model_col:
            model = st.selectbox(
                "Modello Ollama",
                models,
                index=0 if models else None,
                disabled=not models,
                key="flight_ollama_model",
                format_func=lambda name: (
                    f"{name} · cloud Ollama"
                    if name.endswith((":cloud", "-cloud"))
                    else f"{name} · locale"
                ),
                placeholder="Avvia Ollama e aggiorna l'elenco",
            )
        if model and model.endswith((":cloud", "-cloud")):
            st.warning(
                "Modello Ollama Cloud: l'inferenza e i messaggi della chat/catalogo sono elaborati da Ollama online. "
                "Accedi con `ollama signin`. Nessun dato carta o credenziale Nexi viene passato al modello."
            )
        if ollama_error:
            st.caption(f"Ollama non raggiungibile: {ollama_error}")
        elif not models:
            st.caption("Nessun modello restituito dall'istanza Ollama. Verifica endpoint e accesso, poi aggiorna l'elenco.")
    elif provider == "openai":
        model = st.text_input("Modello OpenAI", value="gpt-4.1-mini", key="flight_openai_model")
        api_key = st.text_input(
            "OpenAI API key",
            value=os.getenv("OPENAI_API_KEY", ""),
            type="password",
            key="openai_api_key",
        )
        st.warning("Provider remoto: il prompt, la cronologia chat, il tool `search_flights` e i risultati UCP vengono inviati a OpenAI. Chiave tenuta solo in memoria UI; nessun dato carta o chiave Nexi viene incluso.")
    else:
        model = st.text_input("Modello Gemini", value="gemini-3.8-flash", key="flight_gemini_model")
        api_key = st.text_input(
            "Google AI Studio API key",
            value=os.getenv("GEMINI_API_KEY", ""),
            type="password",
            key="gemini_api_key",
        )
        st.warning("Provider remoto: il prompt, la cronologia chat, il tool `search_flights` e i risultati UCP vengono inviati a Google Gemini. Chiave tenuta solo in memoria UI; nessun dato carta o chiave Nexi viene incluso.")
    st.caption("L'agente cerca nel catalogo UCP. Su richiesta esplicita con soglia, il wallet locale firma il mandato AP2 se è configurato; altrimenti prepara una bozza da firmare nel portale. Il pagamento Nexi resta un passaggio separato.")
    for message in st.session_state.ecom_chat:
        if message.get("role") not in {"user", "assistant"}:
            continue
        content = message.get("content", "")
        if not content:
            continue
        with st.chat_message(message["role"]):
            st.markdown(content)
    chat_ready = bool(model) and (provider == "ollama" or bool(api_key.strip()))
    chat_prompt = st.chat_input("Chiedi un volo, un prezzo o una tratta…", disabled=not chat_ready, key="flight_chat_input")
    if chat_prompt and chat_ready:
        try:
            with st.spinner(f"{model} sta interrogando il catalogo UCP…"):
                history, _answer = run_agent_turn(
                    st.session_state.ecom_chat,
                    chat_prompt,
                    model=model,
                    ollama_url=ollama_url.strip(),
                    provider=provider,
                    api_key=api_key,
                    ucp_url=UCP_URL,
                    trace=add_protocol_event,
                    prepare_ap2_mandate=lambda arguments: _prepare_ap2_mandate_draft(
                        arguments, flight, price_eur, chat_prompt
                    ),
                )
            st.session_state.ecom_chat = history
        except Exception as exc:
            safe_error = str(exc).replace(api_key, "[redacted]") if api_key else str(exc)
            st.session_state.ecom_chat.append({"role": "assistant", "content": f"Errore provider {provider_label}: {safe_error}"})
        st.rerun()

with detail_col:
    st.subheader("Messaggi applicativi tra componenti")
    filter_col, clear_col = st.columns([3, 1])
    with filter_col:
        trace_filter = st.selectbox("Componente / protocollo", ["Tutti", "LLM", "UCP", "AP2", "Nexi S2S", "3DS", "Circuito"], key="protocol_trace_filter")
    with clear_col:
        if st.button("Svuota", key="clear_protocol_trace", disabled=not st.session_state.protocol_trace):
            st.session_state.protocol_trace.clear()
            st.rerun()
    visible_trace = [
        item for item in st.session_state.protocol_trace
        if trace_filter == "Tutti" or item["protocol"] == trace_filter
    ]
    if not visible_trace:
        st.caption("Ogni espansione mostra mittente, destinatario, trasporto, messaggio e risposta; i passaggi interni della rete di pagamento sono indicati come non osservabili dal merchant.")
    for item in reversed(visible_trace):
        with st.expander(f"{item['time']} · {item['protocol']} · {item['event']}"):
            st.json(item["details"], expanded=False)

with st.container(border=True):
    st.subheader("1. Imposta l'avviso e firma il mandato")
    signed_notice = st.session_state.pop("ap2_mandate_success_notice", None)
    if signed_notice:
        st.success(signed_notice)
    ap2_draft = st.session_state.get("ap2_mandate_draft")
    sign_requested_by_chat = bool(st.session_state.get("ap2_mandate_request_pending"))
    if ap2_draft:
        if sign_requested_by_chat:
            st.info(
                f"Richiesta ricevuta in chat: il wallet locale sta firmando il mandato AP2 per "
                f"{ap2_draft['flight_title']} fino a € {ap2_draft['max_price_eur']:,.2f}. "
                "Nessun ordine o pagamento Nexi viene avviato."
            )
        else:
            st.info(
                f"Bozza AP2 preparata dalla chat per {ap2_draft['flight_title']}: "
                f"massimo € {ap2_draft['max_price_eur']:,.2f}. Controlla i vincoli qui sotto; "
                "la bozza non è ancora firmata né autorizza un pagamento."
            )
        if not _selected_demo_wallet_card():
            st.warning("Configura prima la carta nel wallet di test; poi potrai confermare e firmare il mandato.")
    active_mandate = bool(st.session_state.get("mandate"))
    threshold_eur = st.number_input(
        "Acquista automaticamente se il prezzo scende sotto o raggiunge (EUR)",
        min_value=10.0,
        max_value=2500.0,
        step=5.0,
        format="%.2f",
        key="open_mandate_threshold_eur",
        disabled=active_mandate or sign_requested_by_chat,
    )
    if sign_requested_by_chat:
        consent = False
        st.caption("Firma richiesta dall'utente nella chat; il wallet resta locale e Nexi non viene contattata.")
    else:
        consent = st.checkbox(
            (
                f"Ho verificato la bozza AP2 e confermo il mandato fino a € {threshold_eur:,.2f}; "
                "il titolare completerà la verifica 3DS Nexi."
                if ap2_draft else
                f"Autorizzo l'agente a comprare questo volo fino a € {threshold_eur:,.2f}; il titolare completerà la verifica 3DS Nexi."
            ),
            key="open_mandate_consent",
            disabled=active_mandate,
        )
    st.caption("Il mandato AP2 open resta valido 30 giorni nel wallet locale del demo. Ogni ordine ha una challenge monouso e un importo bloccato dal checkout UCP.")
    manual_sign_clicked = st.button(
        "Firma mandato AP2 di acquisto",
        type="primary",
        disabled=active_mandate or not consent or not _selected_demo_wallet_card(),
    )
    if manual_sign_clicked or sign_requested_by_chat:
        st.session_state.ap2_mandate_request_pending = False
        try:
            buyer = JWK.from_pem(Path(os.environ["FLIGHT_AP2_BUYER_PRIVATE_KEY"]).read_bytes())
            agent = JWK.from_pem(Path(os.environ["FLIGHT_AP2_AGENT_PRIVATE_KEY"]).read_bytes())
            # PEM does not preserve JWK metadata such as kid. Restore the configured
            # identifiers so the server can match the mandate issuer to its trust map.
            buyer.kid = os.getenv("FLIGHT_AP2_BUYER_KID", "demo-buyer-wallet")
            agent.kid = os.getenv("FLIGHT_AP2_AGENT_KID", "demo-shopping-agent")
            cnf = {"jwk": json.loads(agent.export_public())}
            now = int(time.time())
            ttl = now + 30 * 24 * 60 * 60
            ap2 = MandateClient()
            merchant = Merchant(id="flight-demo", name="Aero Demo")
            flight_title = f"{flight['origin']} → {flight['destination']} · {flight['departure']}"
            open_checkout = ap2.create(
                payloads=[OpenCheckoutMandate(
                    constraints=[
                        AllowedMerchants(allowed=[merchant]),
                        LineItems(items=[LineItemRequirements(
                            id="flight-az100",
                            acceptable_items=[CheckoutItem(id=flight["id"], title=flight_title)],
                            quantity=1,
                        )]),
                    ],
                    cnf=cnf,
                    iat=now,
                    exp=ttl,
                )],
                issuer_key=buyer,
            )
            open_payment = ap2.create(
                payloads=[JsonSerializableOpenPaymentMandate(
                    constraints=[
                        AmountRange(currency="EUR", max=int(round(threshold_eur * 100))),
                        Budget(max=round(threshold_eur, 2), currency="EUR"),
                        AllowedPayees(allowed=[merchant]),
                        AllowedPaymentInstruments(allowed=[PaymentInstrument(
                            id=_selected_demo_wallet_card()["id"],
                            type="card",
                            description="Carta test custodita dal wallet locale della demo",
                        )]),
                        AgentRecurrence(frequency=Frequency.ON_DEMAND, max_occurrences=1),
                    ],
                    cnf=cnf,
                    iat=now,
                    exp=ttl,
                )],
                issuer_key=buyer,
            )
            st.session_state.mandate = {
                "checkout": open_checkout,
                "payment": open_payment,
                "max_amount": int(round(threshold_eur * 100)),
                "expires": ttl,
                "flight_id": flight["id"],
                "flight_title": flight_title,
                "merchant": merchant.name,
                "payment_instrument_id": _selected_demo_wallet_card()["id"],
            }
            add_protocol_event("AP2", "Utente → wallet demo · firma Open Mandates", {
                "from": "Richiesta esplicita in chat → wallet locale" if sign_requested_by_chat else "Utente · trusted surface Aero Demo",
                "to": "Wallet AP2 locale della demo",
                "operation": "firma locale dopo richiesta esplicita in chat" if sign_requested_by_chat else "firma locale dopo consenso esplicito",
                "checkout_constraints": {
                    "merchant": merchant.name,
                    "flight_id": flight["id"],
                    "quantity": 1,
                },
                "payment_constraints": {
                    "currency": "EUR",
                    "max_amount_minor_units": int(round(threshold_eur * 100)),
                    "payment_instrument_id": _selected_demo_wallet_card()["id"],
                    "max_occurrences": 1,
                    "expires_at": ttl,
                },
                "result": "Open Checkout Mandate e Open Payment Mandate firmate; non è ancora stata eseguita alcuna richiesta a Nexi.",
            })
            st.session_state.authorization = None
            st.session_state.ap2_mandate_draft = None
            st.session_state.payment_init = None
            st.session_state.payment_result = None
            st.session_state.ucp_completion = None
            st.session_state.payment_outcome_logged = False
            st.session_state.ap2_mandate_success_notice = (
                "Mandato AP2 generato e firmato su tua richiesta in chat. Nessun pagamento Nexi è stato avviato."
                if sign_requested_by_chat else
                "Mandato firmato. Il server verificherà firma e limite sul checkout."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Impossibile firmare il mandato AP2: {exc}")

if st.session_state.mandate:
    mandate = st.session_state.mandate
    with st.container(border=True):
        st.subheader("Mandato di acquisto AP2 firmato")
        st.success("Mandato attivo · pronto per il monitoraggio prezzo")
        st.write(f"**Volo:** {mandate['flight_title']} · un passeggero")
        st.write(f"**Venditore autorizzato:** {mandate['merchant']}")
        st.write(f"**Limite di spesa:** € {mandate['max_amount'] / 100:,.2f} (importo massimo, EUR)")
        st.write("**Pagamento:** una sola transazione · carta Nexi di test · autenticazione 3DS")
        st.write(f"**Valido fino al:** {time.strftime('%d/%m/%Y %H:%M UTC', time.gmtime(mandate['expires']))}")
        st.caption("La chiave wallet ha firmato due mandate AP2: una limita venditore e volo; l'altra limita beneficiario, strumento, importo e numero di acquisti.")
        with st.expander("Mandate AP2 firmate (SD-JWT)"):
            st.markdown("**Open Checkout Mandate**")
            st.code(mandate["checkout"], language="text")
            st.markdown("**Open Payment Mandate**")
            st.code(mandate["payment"], language="text")
    with st.expander("Simulazione monitoraggio prezzo"):
        st.write(f"Prezzo corrente: € {price_eur:,.2f}. Il feed è mock, non interroga compagnie aeree.")
        if st.button("Simula calo del prezzo sotto soglia"):
            try:
                ucp_request(
                    "POST",
                    "/demo/flight/simulate-price-drop",
                    body={"target_amount": mandate["max_amount"]},
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Simulazione non riuscita: {exc}")

    if flight["price"] <= mandate["max_amount"] and not st.session_state.authorization:
        st.success("Prezzo entro la soglia firmata. Checkout e autorizzazione AP2 disponibili.")
        nexi_environment = st.selectbox(
            "Ambiente Nexi",
            options=["staging", "test"],
            format_func=lambda value: {
                "staging": "Staging Nexi · stg-ta.nexigroup.com",
                "test": "Sandbox Nexi · xpaysandbox.nexigroup.com",
            }[value],
            key="flight_nexi_environment",
            help="La X-Api-Key deve appartenere allo stesso ambiente selezionato.",
        )
        api_key = st.text_input(
            "Chiave API Nexi · X-Api-Key",
            type="password",
            key="nexi_api_key",
            help="Puoi incollare la chiave anche con il prefisso ‘STG:’; il client lo rimuove prima di creare l'header.",
        )
        mcp_token = st.text_input(
            "Token del server MCP locale",
            value=os.getenv("NPG_MCP_AUTH_TOKEN", ""),
            type="password",
            key="mcp_auth_token",
        )
        st.caption("Credenziali inserite nel client e non incluse nei prompt.")
        if st.button("Crea UCP checkout e autorizza con AP2", type="primary", disabled=not (api_key and mcp_token)):
            normalized_api_key = ""
            normalized_mcp_token = ""
            try:
                credentials = ClientCredentials(MCP_URL, api_key, mcp_token, nexi_environment)
                api_key = credentials.gateway_api_key
                normalized_api_key = credentials.gateway_api_key
                normalized_mcp_token = credentials.mcp_auth_token
                checkout_data, _ = ucp_request(
                    "POST",
                    "/ucp/v1/checkout-sessions",
                    body={"line_items": [{"item": {"id": flight["id"]}, "quantity": 1}]},
                    idempotency=True,
                )
                checkout_jwt, checkout, order_id = _make_checkout_jwt(checkout_data)
                add_protocol_event("AP2", "Merchant → agent · firma Checkout JWT", {
                    "from": "Merchant backend · Aero Demo",
                    "to": "Shopping agent / server MCP come evidenza ordine",
                    "operation": "firma ES256 del checkout UCP finale",
                    "claims_visibili": {
                        "iss": UCP_URL,
                        "aud": MCP_URL,
                        "merchant": checkout.merchant.model_dump(mode="json"),
                        "total_minor_units": next(item.amount for item in checkout.totals if item.type == "total"),
                        "currency": checkout.currency,
                        "order_id": order_id,
                        "expires_in_seconds": 300,
                    },
                    "checkout_jwt": checkout_jwt,
                })
                amount = next(item.amount for item in checkout.totals if item.type == "total")
                if amount > mandate["max_amount"]:
                    raise ValueError("Il prezzo è cambiato e supera il limite AP2: mandato rifiutato.")
                instrument_id = mandate["payment_instrument_id"]
                challenge = _call(credentials, "npg_ap2_create_challenge", {
                    "checkout_jwt": checkout_jwt,
                    "order_id": order_id,
                    "payment_instrument_id": instrument_id,
                    "environment": nexi_environment,
                })
                now = int(time.time())
                checkout_hash = compute_sha256_b64url(checkout_jwt)
                closed_checkout = CheckoutMandate(
                    checkout_jwt=checkout_jwt,
                    checkout_hash=checkout_hash,
                    iat=now,
                    exp=now + 240,
                )
                closed_payment = PaymentMandate(
                    transaction_id=checkout_hash,
                    payee=checkout.merchant,
                    payment_amount=Amount(amount=amount, currency=checkout.currency),
                    payment_instrument=PaymentInstrument(id=instrument_id, type="card"),
                    iat=now,
                    exp=now + 240,
                )
                agent_key = JWK.from_pem(Path(os.environ["FLIGHT_AP2_AGENT_PRIVATE_KEY"]).read_bytes())
                agent_key.kid = os.getenv("FLIGHT_AP2_AGENT_KID", "demo-shopping-agent")
                ap2 = MandateClient()
                checkout_presentation = ap2.present(
                    holder_key=agent_key,
                    mandate_token=mandate["checkout"],
                    payloads=[closed_checkout],
                    aud=challenge["audience"],
                    nonce=challenge["nonce"],
                )
                payment_presentation = ap2.present(
                    holder_key=agent_key,
                    mandate_token=mandate["payment"],
                    payloads=[closed_payment],
                    aud=challenge["audience"],
                    nonce=challenge["nonce"],
                )
                add_protocol_event("AP2", "Agente → server MCP · presentazione mandate delegate", {
                    "from": "Shopping agent / wallet della demo",
                    "to": "mcp_npg · Merchant Payment Processor",
                    "operation": "presenta Checkout Mandate e Payment Mandate con proof-of-possession",
                    "challenge_id": challenge["challenge_id"],
                    "audience": challenge["audience"],
                    "nonce": challenge["nonce"],
                    "checkout_mandate": checkout_presentation,
                    "payment_mandate": payment_presentation,
                    "checkout_jwt": checkout_jwt,
                })
                authorization = _call(credentials, "npg_ap2_authorize_payment", {
                    "challenge_id": challenge["challenge_id"],
                    "checkout_jwt": checkout_jwt,
                    "checkout_mandate": checkout_presentation,
                    "payment_mandate": payment_presentation,
                })
                if authorization.get("status") != "authorized":
                    raise RuntimeError(authorization.get("reason", "AP2 authorization rejected"))
                add_protocol_event("AP2", "Server MCP · vincoli verificati e autorizzazione emessa", {
                    "from": "mcp_npg · verificatore AP2",
                    "to": "Merchant backend Aero Demo",
                    "checks": [
                        "firma e issuer trusted",
                        "audience e nonce della challenge monouso",
                        "merchant, flight item e importo del checkout firmato",
                        "strumento pagamento e numero massimo di transazioni",
                        "scadenza e protezione replay",
                    ],
                    "status": authorization.get("status"),
                    "authorization_id": authorization.get("authorization_id"),
                    "payment_receipt_jwt": authorization.get("payment_receipt_jwt"),
                    "meaning": "AP2 ha autorizzato il pagamento entro i vincoli; la richiesta finanziaria S2S non è ancora stata inviata.",
                })
                st.session_state.authorization = {
                    **authorization,
                    "checkout_id": checkout_data["id"],
                    "order_id": order_id,
                    "amount": amount,
                    "mcp_token": mcp_token,
                    "api_key": api_key,
                    "environment": nexi_environment,
                }
                st.success(f"Mandate AP2 accettate. Importo autorizzato: € {amount / 100:,.2f}.")
                st.rerun()
            except Exception as exc:
                detail = _exception_summary(
                    exc, api_key, normalized_api_key, mcp_token, normalized_mcp_token
                )
                if "environment must be 'test' or 'production'" in detail:
                    st.error(
                        "Il server MCP sulla porta 8082 è una versione precedente e non supporta staging. "
                        "Arresta tutti i processi del vecchio demo con Ctrl+C nel terminale che lo avvia, "
                        "poi riavvia l'intero runner da questa copia del repository."
                    )
                else:
                    st.error(f"Checkout/AP2 non completato: {detail}")

if st.session_state.authorization:
    auth = st.session_state.authorization
    st.markdown("### 2. Pagamento Nexi S2S")
    st.write(f"Ordine `{auth['order_id']}` · € {auth['amount'] / 100:,.2f} · mandato AP2 accettato")
    st.caption(f"Ambiente Nexi vincolato a questo checkout: `{auth['environment']}`")
    if not st.session_state.payment_init and not st.session_state.payment_result:
        if st.button("Annulla e ricrea checkout per scegliere l'ambiente Nexi", key="restart_ap2_checkout"):
            st.session_state.authorization = None
            st.session_state.payment_init = None
            st.session_state.payment_result = None
            st.session_state.payment_context = None
            st.rerun()
        wallet_card = _selected_demo_wallet_card()
        if wallet_card:
            st.success(f"Wallet pronto · carta test •••• {wallet_card['last4']}")
        else:
            st.warning("Configura prima una carta di test nella sezione ‘Wallet di test’ in alto.")
        if wallet_card and st.session_state.get("wallet_cvv_card_id") == wallet_card["id"]:
            st.caption("CVV disponibile solo in memoria per il pagamento della carta selezionata.")
        processor_scenario = st.selectbox(
            "Payment processor da mostrare nella spiegazione",
            [
                "Non indicato: determinato dal contratto merchant",
                "Scenario illustrativo: elaborazione Nexi",
                "Scenario illustrativo: processor partner del merchant",
            ],
            key="processor_scenario",
        )
        acquirer_scenario = st.selectbox(
            "Acquirer / banca acquiring da mostrare nella spiegazione",
            [
                "Non indicato: determinato dal contratto merchant",
                "Scenario illustrativo: acquiring Nexi",
                "Scenario illustrativo: banca acquirer Intesa Sanpaolo",
                "Scenario illustrativo: altro acquirer",
            ],
            key="acquirer_scenario",
        )
        st.caption("Etichette didattiche soltanto: non sono inviate a Nexi e non modificano il routing. In produzione processor/acquirer e terminale attivo dipendono dal contratto merchant e dalle credenziali fornite.")
        st.button(
            "Paga con la carta del wallet · Nexi S2S",
            type="primary",
            disabled=(
                not wallet_card
                or st.session_state.get("wallet_cvv_card_id") != (wallet_card or {}).get("id")
                or len(str(st.session_state.get("wallet_payment_cvv", ""))) != 3
            ),
            on_click=_queue_wallet_payment,
        )
        if st.button(
            "Chiama AP2 Nexi Payments Gateway",
            key="simulate_nexi_payment",
            disabled=not wallet_card,
            help="Aggiunge messaggi UCP, AP2, Nexi e 3DS di test alla traccia. Non invia carta, mandato o richieste a Nexi.",
        ):
            with st.spinner("Attesa della risposta di test del gateway…"):
                time.sleep(3)
                simulated = _simulate_nexi_payment(
                    auth,
                    wallet_card,
                    processor_scenario,
                    acquirer_scenario,
                )
            st.session_state.payment_result = simulated
            st.session_state.payment_outcome_logged = False
            st.session_state.ucp_completion = None
            st.rerun()
        if st.session_state.pop("wallet_payment_requested", False):
            try:
                pan = wallet_card["pan"]
                expiry = wallet_card["expiry_date"]
                cvv = st.session_state.get("wallet_payment_cvv_pending", "")
                card_network = _card_network_from_pan(pan)
                environment = auth["environment"]
                credentials = ClientCredentials(MCP_URL, auth["api_key"], auth["mcp_token"], environment)
                endpoint = f"{NPG_SVS_BASES[environment]}/order/init"
                add_protocol_event("Nexi S2S", "Merchant → gateway · POST /order/init", {
                    "from": "Utente → wallet di test locale → client merchant → server MCP mcp_npg",
                    "to": "Nexi NPG / XPay · gateway API",
                    "transport": "HTTPS REST, invocato dal server MCP dopo autorizzazione AP2",
                    "endpoint": endpoint,
                    "headers": {
                        "X-Api-Key": "[redacted]",
                        "Correlation-Id": "generato da mcp_npg; valore non restituito al client",
                    },
                    "request_body": {
                        "card": {"pan": "[redacted]", "expiryDate": "[redacted]", "cvv": "[redacted]"},
                        "order": {
                            "orderId": auth["order_id"],
                            "amount": str(auth["amount"]),
                            "currency": "EUR",
                        },
                        "paymentSession": {"action": "PAY", "amount": str(auth["amount"]), "capture": "IMPLICIT"},
                    },
                    "routing_context": {
                        "card_network_label": card_network,
                        "payment_processor_scenario": processor_scenario,
                        "acquirer_scenario": acquirer_scenario,
                        "scenario_is_sent_to_nexi": False,
                    },
                })
                result = _call(credentials, "npg_ap2_s2s_init", {
                    "authorization_id": auth["authorization_id"],
                    "pan": pan,
                    "expiry_date": expiry,
                    "cvv": cvv,
                    "capture_type": "IMPLICIT",
                })
                if result.get("status") == "Error":
                    raise RuntimeError(result.get("error", "Nexi payment initialization failed"))
                add_protocol_event("Nexi S2S", "Gateway → server MCP → merchant · risposta init", {
                    "from": "Nexi NPG / XPay",
                    "to": "mcp_npg → client MCP Aero Demo",
                    "status": result.get("status"),
                    "operation_id": result.get("operation_id"),
                    "three_ds_required": result.get("three_ds_required"),
                    "three_ds_auth_url": result.get("three_ds_auth_url"),
                    "three_ds_auth_request": result.get("three_ds_auth_request"),
                    "card_network_returned_by_gateway": result.get("card_network"),
                    "processor_acquirer_returned_by_gateway": result.get("acquirer"),
                    "note": "Se questi campi non sono restituiti da NPG, il client non deduce issuer o acquirer dalla sola risposta.",
                })
                add_protocol_event("Circuito", "Routing carta · confine gateway/acquirer", {
                    "from": "Nexi gateway/acquiring stack",
                    "to": "Circuito carta → issuer",
                    "card_network_label": card_network,
                    "payment_processor_scenario": processor_scenario,
                    "acquirer_scenario": acquirer_scenario,
                    "observability": "passaggio didattico, non messaggio reale osservato dalla demo",
                    "explanation": "In una transazione reale l'acquirer/processor instrada sul circuito associato alla carta; il circuito inoltra la richiesta alla banca emittente. L'issuer approva o rifiuta e la risposta torna verso il merchant attraverso il percorso di acquiring/gateway.",
                })
                if result.get("three_ds_auth_url"):
                    add_protocol_event("3DS", "Nexi → browser del titolare · handoff ACS", {
                        "from": "Nexi NPG / XPay",
                        "to": "Browser titolare → servizio 3-D Secure / ACS emittente",
                        "three_ds_auth_url": result.get("three_ds_auth_url"),
                        "three_ds_auth_request": result.get("three_ds_auth_request"),
                        "meaning": "Il titolare completa l'autenticazione. Il ritorno 3DS autentica il titolare; non è ancora da solo la conferma finale dell'addebito.",
                    })
                st.session_state.payment_init = result
                st.session_state.payment_context = {
                    "card_network": card_network,
                    "processor_scenario": processor_scenario,
                    "acquirer_scenario": acquirer_scenario,
                }
                st.rerun()
            except Exception as exc:
                st.error(f"Nexi non ha inizializzato il pagamento: {exc}")
            finally:
                st.session_state.pop("wallet_payment_cvv_pending", None)

if st.session_state.payment_init and not st.session_state.payment_result:
    init = st.session_state.payment_init
    st.markdown("### 3. Verifica titolare / 3-D Secure")
    st.write(f"Stato Nexi: `{init.get('status', 'INITIATED')}`")
    st.caption("Ruoli nel passaggio: Nexi restituisce l'URL/parametri del flusso 3DS; il browser del titolare apre la pagina dell'ACS dell'emittente. L'issuer autentica il titolare. Poi il merchant chiede a Nexi di completare la transazione e attende l'esito gateway.")
    if init.get("three_ds_auth_url"):
        st.link_button("Apri il passaggio di autenticazione Nexi", init["three_ds_auth_url"], type="primary")
        st.caption("Completa il flusso nel browser Nexi e torna qui. Poi il client controlla l'esito via server MCP.")
    if st.button("Ho completato il 3DS · verifica pagamento", type="primary"):
        try:
            auth = st.session_state.authorization
            environment = auth["environment"]
            credentials = ClientCredentials(MCP_URL, auth["api_key"], auth["mcp_token"], environment)
            operation_id = init.get("operation_id", "[operation-id]")
            endpoint = f"{NPG_SVS_BASES[environment]}/operation/{operation_id}/pay"
            add_protocol_event("3DS", "Titolare → merchant · conferma ritorno browser", {
                "from": "Utente / browser titolare",
                "to": "Merchant Aero Demo",
                "message": "Ho completato il 3DS",
                "meaning": "Segnale UI per iniziare la verifica server-side; non viene considerato da solo prova di pagamento riuscito.",
            })
            add_protocol_event("Nexi S2S", "Server MCP → gateway · POST /operation/{id}/pay", {
                "from": "mcp_npg · server MCP",
                "to": "Nexi NPG / XPay · gateway API",
                "transport": "HTTPS REST dopo il ritorno 3DS",
                "endpoint": endpoint,
                "headers": {
                    "X-Api-Key": "[redacted]",
                    "Correlation-Id": "generato da mcp_npg",
                    "Idempotency-Key": "[redacted]",
                },
                "request_body": None,
                "operation_id": operation_id,
            })
            result = _call(credentials, "npg_ap2_s2s_pay", {"authorization_id": auth["authorization_id"]})
            add_protocol_event("Nexi S2S", "Gateway → server MCP → merchant · esito finale", {
                "from": "Nexi NPG / XPay",
                "to": "mcp_npg → Merchant Aero Demo",
                "status": result.get("status"),
                "gateway_status": result.get("gateway_status"),
                "operation_id": result.get("operation_id"),
                "issuer_or_scheme_fields": "mostrati solo se presenti nell'esito gateway; la demo non li inventa",
                "result": result,
            })
            st.session_state.payment_result = result
            st.session_state.payment_outcome_logged = False
            st.rerun()
        except Exception as exc:
            st.error(f"Verifica pagamento non riuscita: {exc}")

if st.session_state.payment_result:
    result = st.session_state.payment_result
    if result.get("status") == "Success":
        if not st.session_state.payment_outcome_logged:
            simulated = result.get("mode") == "test"
            add_protocol_event("Nexi S2S" if not simulated else "Nexi S2S · test", "Merchant → utente · esito ordine", {
                "from": "Merchant Aero Demo",
                "to": "Utente / titolare",
                "status": "success",
                "amount_minor_units": st.session_state.authorization["amount"],
                "currency": "EUR",
                "mode": "staging — test locale; nessuna richiesta Nexi e nessun addebito" if simulated else "REAL",
                "source_of_payment_result": "motore test locale; nessun esito gateway reale" if simulated else "risposta finale Nexi NPG tramite mcp_npg; non la conferma UI del ritorno 3DS",
            })
            st.session_state.payment_outcome_logged = True
        if result.get("mode") == "test":
            st.success("Test locale completato · nessuna richiesta Nexi e nessun addebito")
        else:
            st.success(f"Pagamento Nexi completato · {result.get('gateway_status', 'Success')}")
        if st.session_state.ucp_completion is None:
            try:
                checkout_id = st.session_state.authorization["checkout_id"]
                completed, _ = ucp_request(
                    "POST",
                    f"/ucp/v1/checkout-sessions/{checkout_id}/complete",
                    body={},
                    idempotency=True,
                )
                st.session_state.ucp_completion = {"status": completed.get("status"), "order": completed.get("order")}
            except Exception as exc:
                st.session_state.ucp_completion = {"reconciliation_error": str(exc)}
        if "reconciliation_error" in st.session_state.ucp_completion:
            st.warning(f"Pagamento riuscito; ordine UCP da riconciliare: {st.session_state.ucp_completion['reconciliation_error']}")
        else:
            st.json(st.session_state.ucp_completion)
        if result.get("mode") == "test":
            with st.expander("Ricevuta AP2 rappresentativa · non firmata"):
                st.json(result.get("payment_receipt", {}))
                st.caption("Artefatto dimostrativo non firmato; non è una Payment Receipt AP2 valida e non prova un pagamento reale.")
        else:
            with st.expander("AP2 Payment Receipt firmata"):
                st.code(result.get("payment_receipt_jwt", ""), language="text")
    else:
        if not st.session_state.payment_outcome_logged:
            add_protocol_event("Nexi S2S", "Merchant → utente · esito ordine", {
                "from": "Merchant Aero Demo",
                "to": "Utente / titolare",
                "status": "failed or pending",
                "gateway_status": result.get("gateway_status", result.get("status")),
                "source_of_payment_result": "risposta finale Nexi NPG tramite mcp_npg",
            })
            st.session_state.payment_outcome_logged = True
        st.error(f"Pagamento non completato: {result.get('gateway_status', result.get('status'))}")
        with st.expander("Ricevuta AP2 firmata"):
            st.code(result.get("payment_receipt_jwt", ""), language="text")

with st.expander("Componenti dell'esempio"):
    st.markdown(
        """
        - **UCP**: discovery `/.well-known/ucp` e checkout REST create/get/update/complete/cancel.
        - **AP2**: Checkout JWT merchant, challenge monouso, Checkout e Payment Mandate delegate, limite massimo e ricevute firmate.
        - **Nexi NPG**: S2S staging; il titolare inserisce una carta di test e completa il 3DS. Il server produce la Payment Receipt dopo l'esito Nexi.
        - **Wallet locale della demo**: mantiene PAN e scadenza MMYY solo nella memoria della sessione, mostra soltanto le ultime quattro cifre e non salva il CVV. Il CVV si inserisce solo al pagamento e viene cancellato dopo il tentativo. Non crea un token di rete né è un Credential Provider AP2 reale; usa solo carte di test.
        - **Solo demo**: prezzo volo simulato, chiavi wallet temporanee, servizi in loopback. Per produzione collegare GDS, wallet/CP, callback e chiavi reali.
        """
    )
