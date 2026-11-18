# Nexi NPG MCP Server

Guida merchant per integrare i servizi Nexi NPG/XPay tramite Model Context Protocol. Il repository separa il servizio MCP, che inoltra le operazioni al gateway, dal client merchant, che mantiene le credenziali e collega i modelli LLM agli strumenti.

> **Pagamento e dati carta:** usa l'ambiente test durante l'integrazione. Non inserire PAN o CVV nei prompt, nei tool call dei modelli o negli endpoint REST generici. La raccolta carta ospitata da Nexi è il percorso consigliato. Gli strumenti S2S con dati carta sono disabilitati per default e richiedono un'applicazione merchant inclusa nel perimetro PCI; Nexi richiede PCI DSS SAQ D per l'uso S2S in produzione.

## Struttura del repository

```text
mcp_npg/
├── server/                 # servizio MCP e adapter Nexi
├── client/                 # runtime MCP, CLI, UI Ollama ed esempi Python LLM
├── docs/                   # architettura, sicurezza, deployment e troubleshooting
└── README.md               # guida d'integrazione e indice
```

- [Server MCP](server/README.md): installazione, configurazione, container e test.
- [Client merchant](client/README.md): CLI, console di test Ollama e integrazioni personalizzate.
- [Esempi Python per i client LLM](client/python-examples.md): OpenAI, Gemini, Anthropic e Ollama.
- [Riferimento strumenti e integrazione Nexi](server/docs/integration.md): catalogo MCP, parametri ed esempi.
- [Architettura](docs/architecture.md) · [Sicurezza e credenziali](docs/security.md) · [Deployment](docs/deployment.md) · [Troubleshooting](docs/troubleshooting.md).

## Servizi disponibili

Il server pubblica strumenti MCP per API REST v1 NPG/XPay, pagamenti ospitati, Pay-by-Link, Build e servizi legacy selezionati. Le operazioni dipendono dalle abilitazioni del contratto merchant Nexi.

| Strumento | Servizio | Effetto |
|---|---|---|
| `npg_get_order`, `npg_get_operation` | Ordini e operazioni | Lettura |
| `npg_list_payment_methods`, `npg_get_paybylink` | Metodi di pagamento e Pay-by-Link | Lettura |
| `npg_rest_call` | API REST v1 documentate | Dipende da metodo e percorso; include capture, refund e cancel se abilitati |
| `npg_create_hpp_order` | Hosted Payment Page | Crea un ordine con checkout ospitato Nexi |
| `npg_create_paybylink` | Pay-by-Link | Crea una richiesta di pagamento |
| `npg_create_build_order` | XPay Build | Crea una sessione con raccolta carta negli iframe Nexi |
| `npg_legacy_simple_payment` | Simple Payment legacy | Prepara i campi per un form browser verso il checkout Nexi |
| `npg_legacy_backoffice` | Back Office legacy | Lettura, capture, annullo o rimborso |
| `npg_legacy_notification_mac` | Notifiche legacy | Calcola il MAC atteso per la verifica |
| `npg_s2s_init`, `npg_s2s_pay` | SVS Server-to-Server v2 | Inizializza e completa un flusso S2S; opt-in PCI |
| `npg_legacy_contract_payment` | Addebito contratto legacy | Addebita una carta memorizzata; opt-in |

Gli ultimi tre strumenti sono esclusi per default. Vedi [riferimento strumenti](server/docs/integration.md) per i dettagli e [sicurezza](docs/security.md) per i limiti di esposizione.

## Requisiti

- Python 3.10 o superiore e [uv](https://docs.astral.sh/uv/) per installare e avviare i pacchetti.
- Docker opzionale per eseguire il server in container.
- Credenziali Nexi test per provare le operazioni gateway; le credenziali sono inserite dal client.
- Ollama e un modello locale sono opzionali e servono solo per la console di test inclusa.

## Avvio locale

### Avvia il server MCP

```bash
cd server
cp env.example .env
# Imposta NPG_MCP_AUTH_TOKEN in .env
uv sync
uv run npg-mcp-server
```

Endpoint MCP: `http://127.0.0.1:8082/mcp`.

### Avvia la console client con Ollama

In un secondo terminale sulla macchina dove Ollama è raggiungibile:

```bash
cd client
uv sync
uv run streamlit run app.py
```

Apri l'indirizzo mostrato da Streamlit. Inserisci endpoint MCP, token MCP, chiave Nexi e ambiente nei campi client; la UI rileva i modelli Ollama dall'istanza configurata. Le operazioni che modificano lo stato richiedono approvazione nella UI. I tool PCI e gli addebiti su contratto non vengono esposti dalla console LLM.

## Collega un client MCP

Il trasporto è MCP Streamable HTTP. Configura il client con URL `/mcp` e token bearer del servizio. Il client Python incluso chiede le credenziali gateway in prompt nascosti:

```bash
cd client
uv sync
uv run npg-mcp-client --help
uv run npg-mcp-client
```

Per una chiamata automatizzata, usa [mcp_runtime.py](client/mcp_runtime.py) e carica i segreti dal tuo vault o dalla UI. Non passare chiavi come argomenti shell: possono restare nella cronologia o comparire nell'elenco processi.

## Integra i provider LLM

Il codice merchant legge il catalogo MCP, espone al modello gli schemi delle funzioni e invoca il tool dopo l'approvazione applicativa. La chiave Nexi resta nel client e viene trasmessa al server nell'header `X-NPG-API-Key`; non entra nei prompt o negli argomenti visibili al modello.

Gli esempi Python completi e gli snippet sono disponibili in [Python client examples](client/python-examples.md):

- OpenAI Responses API
- Gemini Interactions API
- Anthropic Messages API
- Ollama con modello locale

## Test e verifica

I test server sono eseguibili da `server/`:

```bash
uv run python -m unittest discover -s tests -v
```

I test S2S usano transport HTTP simulato e dati sintetici. Verificano costruzione delle richieste, autenticazione MCP, validazione e redazione senza inviare transazioni al gateway Nexi. Per il setup e i limiti dei test vedi [server README](server/README.md).

## Configurazione

| Variabile | Dove | Uso |
|---|---|---|
| `NPG_MCP_HOST` | Server | Interfaccia di bind; default `127.0.0.1` |
| `NPG_MCP_PORT` | Server | Porta HTTP; default `8082` |
| `NPG_MCP_AUTH_TOKEN` | Server | Token bearer obbligatorio per il client |
| `NPG_ENABLE_PCI_TOOLS` | Server | Abilita S2S PAN/CVV; default `false` |
| `NPG_ENABLE_LEGACY_CONTRACT_CHARGES` | Server | Abilita addebito contratto; default `false` |
| `NPG_MCP_URL` | Client | Endpoint MCP usato dalla CLI e dagli esempi |
| `OLLAMA_URL`, `OLLAMA_MODEL` | Client | Istanza e modello Ollama per UI/esempio |

Le chiavi Nexi non sono variabili di configurazione server. Sono inserite nel client e passate per richiesta. Vedi [configurazione dettagliata e sicurezza](docs/security.md).

## Guide operative

- [Deployment server e reverse proxy HTTPS](docs/deployment.md)
- [Sicurezza, flusso credenziali e requisiti PCI](docs/security.md)
- [Problemi comuni e diagnosi](docs/troubleshooting.md)
- [Integrazione e tool Nexi](server/docs/integration.md)

## Riferimenti Nexi

- [Portale sviluppatori Nexi](https://developer.nexi.it/en)
- [Creazione ordine Hosted Payment Page](https://developer.nexi.it/en/api/post-orders-hpp)
- [Creazione ordine Pay-by-Link](https://developer.nexi.it/en/api/post-orders-paybylink)
- [Creazione ordine Build](https://developer.nexi.it/en/api/post-orders-build)
- [Nexi S2S init](https://developer.nexi.it/en/api/post-v2-svs-order-init) e [pay](https://developer.nexi.it/en/api/post-v2-svs-operation-operationId-pay)
