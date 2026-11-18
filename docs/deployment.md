# Deployment

## Processo Python

Installa il pacchetto server e configura il token bearer:

```bash
cd server
cp env.example .env
# Imposta NPG_MCP_AUTH_TOKEN con un valore casuale robusto
uv sync
uv run npg-mcp-server
```

Default: bind su `127.0.0.1:8082`, endpoint MCP `/mcp`. Per eseguire dietro un reverse proxy, imposta `NPG_MCP_HOST=0.0.0.0` nella rete privata del container e pubblica solo tramite gateway HTTPS autenticato.

## Docker

```bash
cd server
docker build -t mcp-npg .
docker run --rm --name mcp-npg --env-file .env -p 127.0.0.1:8082:8082 mcp-npg
```

Il container non richiede credenziali Nexi. Non montare API key gateway nell'immagine o nell'ambiente del servizio.

## Client merchant e UI locale

Esegui la UI sulla macchina che ha accesso all'istanza Ollama desiderata:

```bash
cd client
uv sync
uv run streamlit run app.py
```

Per uso locale mantieni la UI sul loopback. Se la usi su una rete condivisa, aggiungi autenticazione, TLS, regole firewall e isolamento per merchant: Streamlit è una console di test e non implementa un modello di tenancy.

## Checklist prima della pubblicazione

1. Configura un token MCP robusto e TLS sul gateway/reverse proxy.
2. Limita l'accesso per merchant e gli strumenti disponibili; applica rate limiting e log senza segreti.
3. Lascia disabilitati i tool PCI e gli addebiti su contratto salvo deployment dedicati e revisionati.
4. Avvia i test automatici e verifica gli endpoint health/deployment nel proprio ambiente.
5. Prova le integrazioni con credenziali Nexi sandbox del merchant prima di passare alla produzione.

La suite locale usa trasporto simulato e non certifica la raggiungibilità o il comportamento live del gateway Nexi.
