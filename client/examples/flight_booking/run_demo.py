"""Generate disposable AP2 demo keys and start the MCP, UCP and UI services."""

from __future__ import annotations

import errno
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec
from jwcrypto.jwk import JWK

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "server"
EXAMPLE = Path(__file__).resolve().parent
DEMO_PORTS = (8081, 8082, 8083)


def new_gateway_order_id() -> str:
    """Use Nexi's recommended <=18-character orderId length."""
    return f"FL{uuid.uuid4().hex[:16].upper()}"


def ensure_demo_ports_available(ports: tuple[int, ...] = DEMO_PORTS) -> None:
    """Prevent a new UI from silently connecting to an older MCP/UCP process."""
    occupied = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            result = probe.connect_ex(("127.0.0.1", port))
            if result == 0:
                occupied.append(port)
            elif result not in {errno.ECONNREFUSED, errno.EACCES, errno.EPERM}:
                raise SystemExit(f"Impossibile verificare la porta {port} (errno {result}).")
    if occupied:
        ports_text = ", ".join(str(port) for port in occupied)
        raise SystemExit(
            f"Porte del demo già occupate: {ports_text}. "
            "Arresta il vecchio runner con Ctrl+C nel terminale che lo avvia, "
            "poi ripeti il comando uv run. Questo controllo evita di mescolare "
            "UI e server MCP/UCP di versioni diverse."
        )


def create_key(kid: str, directory: Path) -> tuple[JWK, Path]:
    key = JWK.from_pyca(ec.generate_private_key(ec.SECP256R1()))
    key.kid = kid
    path = directory / f"{kid}.pem"
    path.write_bytes(key.export_to_pem(private_key=True, password=None))
    path.chmod(0o600)
    return key, path


def main() -> None:
    if sys.version_info < (3, 11):
        raise SystemExit("Il demo AP2 richiede Python 3.11 o superiore.")
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("Installa uv e riprova: https://docs.astral.sh/uv/getting-started/installation/")
    ensure_demo_ports_available()
    temp = Path(tempfile.mkdtemp(prefix="mcp-npg-flight-demo-"))
    checkout_key, checkout_pem = create_key("demo-merchant", temp)
    buyer_key, buyer_pem = create_key("demo-buyer-wallet", temp)
    agent_key, agent_pem = create_key("demo-shopping-agent", temp)
    receipt_key, receipt_pem = create_key("demo-processor-receipt", temp)
    token = secrets.token_urlsafe(32)
    checkout_public = json.loads(checkout_key.export_public())
    buyer_public = json.loads(buyer_key.export_public())
    agent_public = json.loads(agent_key.export_public())
    issuer = "http://127.0.0.1:8083"
    audience = "http://127.0.0.1:8082/mcp"

    server_env = os.environ.copy()
    server_env.update({
        "NPG_MCP_HOST": "127.0.0.1",
        "NPG_MCP_PORT": "8082",
        "NPG_MCP_AUTH_TOKEN": token,
        "NPG_ENABLE_AP2_TOOLS": "true",
        "NPG_ENABLE_PCI_TOOLS": "true",
        "NPG_AP2_REQUIRED": "true",
        "NPG_AP2_AUDIENCE": audience,
        "NPG_AP2_MERCHANT_ID": "flight-demo",
        "NPG_AP2_MERCHANT_ISSUER": issuer,
        "NPG_AP2_PROCESSOR_ISSUER": "http://127.0.0.1:8082",
        "NPG_AP2_RECEIPT_KID": "demo-processor-receipt",
        "NPG_AP2_RECEIPT_PRIVATE_KEY_FILE": str(receipt_pem),
        "NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON": json.dumps({"demo-merchant": checkout_public}),
        "NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON": json.dumps({
            "demo-buyer-wallet": {"jwk": buyer_public}
        }),
        "NPG_AP2_DATABASE_PATH": str(temp / "ap2.sqlite3"),
        "NPG_ENABLE_LEGACY_CONTRACT_CHARGES": "false",
    })
    client_env = os.environ.copy()
    client_env.update({
        "NPG_MCP_URL": f"{audience}",
        "NPG_MCP_AUTH_TOKEN": token,
        "FLIGHT_UCP_URL": issuer,
        "FLIGHT_UCP_CHECKOUT_PRIVATE_KEY": str(checkout_pem),
        "FLIGHT_UCP_CHECKOUT_KID": "demo-merchant",
        "FLIGHT_AP2_BUYER_PRIVATE_KEY": str(buyer_pem),
        "FLIGHT_AP2_BUYER_KID": "demo-buyer-wallet",
        "FLIGHT_AP2_AGENT_PRIVATE_KEY": str(agent_pem),
        "FLIGHT_AP2_AGENT_KID": "demo-shopping-agent",
        "FLIGHT_AP2_AGENT_PUBLIC_JWK": json.dumps(agent_public),
        "FLIGHT_DEMO_TEMP_DIR": str(temp),
    })
    processes: list[subprocess.Popen] = []
    try:
        processes.append(subprocess.Popen([uv, "run", "--project", str(SERVER), "npg-mcp-server"], env=server_env))
        processes.append(subprocess.Popen([sys.executable, str(EXAMPLE / "ucp_server.py")], env=client_env))
        processes.append(subprocess.Popen([
            sys.executable, "-m", "streamlit", "run", str(EXAMPLE / "app.py"),
            "--server.address", "127.0.0.1", "--server.port", "8081",
        ], env=client_env, cwd=ROOT / "client"))
        print("Portale volo: http://127.0.0.1:8081")
        print("UCP merchant: http://127.0.0.1:8083/.well-known/ucp")
        print("Server MCP:   http://127.0.0.1:8082/mcp")
        print("Chiavi demo temporanee in:", temp)
        print("Usa credenziali Nexi dell'ambiente selezionato nella UI. Ctrl+C arresta i servizi e rimuove le chiavi.")
        while all(process.poll() is None for process in processes):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    main()
