# Nexi NPG MCP Server

Guida merchant per integrare i servizi Nexi NPG/XPay tramite Model Context Protocol. Il repository separa il servizio MCP, che inoltra le operazioni al gateway, dal client merchant, che mantiene le credenziali e collega i modelli LLM agli strumenti.

> **Pagamento e dati carta:** usa l'ambiente test durante l'integrazione. Non inserire PAN o CVV nei prompt, nei tool call dei modelli o negli endpoint REST generici. La raccolta carta ospitata da Nexi è il percorso consigliato. Gli strumenti S2S con dati carta sono disabilitati per default e richiedono un'applicazione merchant inclusa nel perimetro PCI; Nexi richiede PCI DSS SAQ D per l'uso S2S in produzione.

## Struttura del repository

```text
mcp_npg/
├── server/                 # servizio MCP e adapter Nexi
├── client/                 # runtime MCP, CLI, UI Ollama ed esempi Python LLM
└── README.md               # guida completa d'integrazione e indice
```

- [Server MCP](server/README.md): installazione, configurazione, container e test.
- [Client merchant](client/README.md): CLI, console di test Ollama e integrazioni personalizzate.
- [Esempi Python per i client LLM](#esempi-python-per-provider-llm): OpenAI, Gemini, Anthropic e Ollama.
- [Riferimento strumenti e integrazione Nexi](#riferimento-dettagliato-strumenti-e-integrazione-merchant): catalogo MCP, parametri ed esempi.
- [Architettura](#architettura) · [Sicurezza e credenziali](#sicurezza-e-credenziali) · [Deployment](#deployment) · [Troubleshooting](#troubleshooting).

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
| `npg_ap2_create_challenge` | AP2 v0.2 | Verifica Checkout JWT firmato dal merchant e crea challenge audience/nonce monouso |
| `npg_ap2_authorize_payment` | AP2 v0.2 | Verifica Checkout/Payment Mandate, catene delegate, vincoli e replay; produce ricevute firmate |
| `npg_ap2_s2s_init`, `npg_ap2_s2s_pay` | AP2 + Nexi S2S | Flusso carta legato all'autorizzazione AP2; opt-in PCI |

Gli strumenti S2S e l'addebito su contratto sono esclusi per default. Vedi [riferimento strumenti](#riferimento-dettagliato-strumenti-e-integrazione-merchant) per i dettagli e [sicurezza](#sicurezza-e-credenziali) per i limiti di esposizione.

## Autenticazione Nexi e autenticazione MCP

Per le API Nexi correnti usate da questo progetto (REST v1 e S2S v2), la credenziale gateway è la sola `X-Api-Key`. Nexi richiede anche header di protocollo come `Correlation-Id`; alcuni endpoint usano `Idempotency-Key`. Questi identificano/tracciano le richieste e non sono credenziali aggiuntive. Il server MCP riceve la chiave dal client in `X-NPG-API-Key` e la inoltra a Nexi come `X-Api-Key`.

`NPG_MCP_AUTH_TOKEN` è invece una protezione aggiunta da questo progetto per l'endpoint `/mcp`: il client lo invia in `Authorization: Bearer ...` per autenticarsi al nostro server. Non è richiesto da Nexi e non sostituisce la chiave API gateway.

La modalità `Legacy · terminali esistenti` riguarda protocolli distinti delle specifiche precedenti, che usano terminale, alias e MAC key. Nexi le marca come deprecate, mantiene la relativa documentazione in sola lettura e dichiara che non attiva nuovi terminali con tali specifiche. Usala solo per terminali già abilitati; per una nuova integrazione seleziona REST/API Key. Le operazioni legacy non sono intercambiabili con le transazioni delle API correnti. Vedi [introduzione API Nexi](https://developer.nexi.it/en/api/introduzione) e [specifiche precedenti](https://developer.nexi.it/en/altro-/specifiche-precedenti).

## Requisiti

- Python 3.11 o superiore e [uv](https://docs.astral.sh/uv/) per il server (SDK AP2); Python 3.10 o superiore per i client merchant.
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
uv run streamlit run app.py --server.address 127.0.0.1 --server.port 8081
```

Apri [http://127.0.0.1:8081](http://127.0.0.1:8081). Inserisci endpoint MCP, token MCP, chiave Nexi e ambiente nei campi client; la UI rileva i modelli Ollama dall'istanza configurata. Le operazioni che modificano lo stato richiedono approvazione nella UI. I tool PCI raw e gli addebiti su contratto non vengono esposti a Ollama.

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

Gli esempi Python completi e gli snippet sono disponibili in [Python client examples](#esempi-python-per-provider-llm):

- OpenAI Responses API
- Gemini Interactions API
- Anthropic Messages API
- Ollama con modello locale

## Test e verifica

I test del client e della demo UCP/Ollama/OpenAI/Gemini si eseguono da `client/`:

```bash
uv sync --extra flight-demo
uv run pytest -q tests
```

I provider OpenAI/Gemini sono verificati tramite fixture HTTP simulate, senza usare o addebitare chiavi API reali. I test controllano il formato tool-call, la risposta UCP e che le chiavi non compaiano nel trace.

I test server sono eseguibili da `server/`:

```bash
cd server
uv run pytest -q
uv run ruff check src tests
```

I test AP2 usano chiavi sintetiche per Checkout JWT, mandate dirette e catene delegate, rifiuto importi non corrispondenti, challenge one-shot, ricevute firmate e ciclo Nexi S2S simulato. Non inviano transazioni reali a Nexi; per una prova gateway servono credenziali e sandbox merchant abilitati. Vedi [server README](server/README.md).

Per provare il flusso completo e le funzioni MCP con configurazione generata automaticamente:

```bash
cd server
uv sync
uv run python scripts/smoke_ap2.py
```

Lo script imposta tutte le variabili AP2 in memoria, crea chiavi e checkout temporanei, registra gli strumenti MCP, prova mandate dirette e autonome, replay, vincoli, ricevute e il ciclo S2S con risposte Nexi simulate. Non avvia un listener HTTP, non richiede `.env` o credenziali reali e non contatta Nexi; cancella chiavi e database temporanei alla fine.

## Configurazione

| Variabile | Dove | Uso |
|---|---|---|
| `NPG_MCP_HOST` | Server | Interfaccia di bind; default `127.0.0.1` |
| `NPG_MCP_PORT` | Server | Porta HTTP; default `8082` |
| `NPG_MCP_AUTH_TOKEN` | Server | Token bearer obbligatorio per autenticare il client all'endpoint MCP; non è una credenziale Nexi |
| `NPG_ENABLE_PCI_TOOLS` | Server | Abilita S2S PAN/CVV; default `false` |
| `NPG_ENABLE_LEGACY_CONTRACT_CHARGES` | Server | Abilita addebito contratto; default `false` |
| `NPG_ENABLE_AP2_TOOLS` | Server | Pubblica gli strumenti AP2; default `false` |
| `NPG_AP2_REQUIRED` | Server | Blocca le mutazioni non AP2; default `false` |
| `NPG_AP2_AUDIENCE`, `NPG_AP2_MERCHANT_ID` | Server | Identità MCP e merchant verificate nel flusso AP2 |
| `NPG_AP2_MERCHANT_ISSUER`, `NPG_AP2_PROCESSOR_ISSUER` | Server | Issuer checkout atteso e issuer delle ricevute |
| `NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON` | Server | Chiavi pubbliche ES256 del Checkout JWT per `kid` |
| `NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON` | Server | Trust store JWK pubblico delle radici mandate per `kid` |
| `NPG_AP2_RECEIPT_PRIVATE_KEY_FILE`, `NPG_AP2_RECEIPT_KID` | Server | Secret ES256 P-256 e `kid` per ricevute firmate |
| `NPG_AP2_DATABASE_PATH` | Server | SQLite persistente per challenge, replay e stato S2S; default `/data/ap2.sqlite3` |
| `NPG_MCP_URL` | Client | Endpoint MCP usato dalla CLI e dagli esempi |
| `OLLAMA_URL`, `OLLAMA_MODEL` | Client | Istanza e modello Ollama per UI/esempio |

Le chiavi Nexi non sono variabili di configurazione server. Sono inserite nel client e passate per richiesta. Vedi [configurazione dettagliata e sicurezza](#sicurezza-e-credenziali).

## Integrazione AP2 per agenti ecommerce

Il server implementa la verifica Merchant e parte del flusso Merchant Payment Processor di [AP2 v0.2](https://github.com/google-agentic-commerce/AP2/blob/main/docs/ap2/specification.md), usando l'SDK Python ufficiale fissato alla release. Verifica Checkout JWT merchant e Checkout/Payment Mandate dirette o in catena autonoma, firma, tipo, scadenza, vincoli, binding al checkout e replay; emette Checkout e Payment Receipt firmate. AP2 non definisce catalogo, ricerca prodotti o checkout: il merchant deve esporre una sessione checkout, qui rappresentata dal checkout UCP firmato. Integrare anche il protocollo commerce scelto, per esempio [UCP](https://ucp.dev/).

### Ruoli e responsabilità

| Ruolo | Responsabilità |
|---|---|
| Merchant / backend checkout | Crea checkout UCP finale, verifica prezzo e disponibilità, firma il Checkout JWT ES256 e associa ordine, challenge e credenziale. |
| Shopping Agent | Presenta Checkout e Payment Mandate all'audience corretta; nelle deleghe usa la chiave agente e audience/nonce ricevuti. |
| Trusted Surface / utente | Mostra merchant, articoli, importo e metodo; raccoglie consenso prima di emettere la mandate o delegare. mcp_npg non sostituisce questa UX. |
| Credential Provider / issuer | Emette o custodisce la credenziale, pubblica/ruota le chiavi mandate e applica le proprie policy. Non è implementato qui. |
| mcp_npg | Verifica Checkout JWT, mandate e vincoli, impedisce riuso, emette ricevute e orchestra NPG S2S dopo l'autorizzazione. |
| Nexi NPG/XPay | Elabora il pagamento e l'eventuale autenticazione 3DS secondo il contratto merchant. |

`payment_instrument_id` deve provenire dalla sessione merchant fidata. Il server lo confronta con l'identificativo nella Payment Mandate; il merchant deve anche mappare quell'ID alla credenziale effettiva del CP. La mandate AP2 non è una credenziale Nexi, non produce una API key e non trasforma un token CP in un token NPG. Il merchant deve implementare e verificare questa mappatura con CP/Nexi prima della produzione.

### Requisiti d'integrazione

1. Server HTTPS raggiungibile da merchant e agent, autenticazione MCP `NPG_MCP_AUTH_TOKEN`, rate limit, log senza payload sensibili e volume `/data` persistente.
2. Checkout JWT firmato dal backend merchant con ES256/P-256 e claim `kid`, `iss`, `aud`, `iat`, `exp`, `jti`, più l'estensione merchant `npg_order_id` firmata. Il checkout UCP deve essere valido e in stato `ready_for_complete`; merchant, totale, valuta e l'`order_id` MCP devono corrispondere all'estensione firmata.
3. Trust store verificato fuori banda per chiavi pubbliche ES256. Distribuire solo JWK pubbliche, configurare `issuer` per le chiavi mandate quando il claim JWT `iss` è presente, e predisporre rotazione/revoca senza interrompere le transazioni in corso.
4. Chiave privata ES256 P-256 del processor, montata come secret non versionato; distribuire la chiave pubblica e `kid` ai sistemi che verificano le ricevute.
5. Database SQLite persistente per challenge e anti-replay. Non condividere il file fra host non coordinati; per repliche multiple usare archivio transazionale condiviso con lock atomici.
6. Per `npg_ap2_s2s_init`, abilitare `NPG_ENABLE_PCI_TOOLS=true` e passare l'API key Nexi solo dal backend fidato. PAN/CVV attraversano perimetro PCI: non collegare questi tool a LLM o agent autonomi. Produzione richiede verifica PCI DSS/SAQ D, abilitazione Nexi e disegno credenziale approvato dal CP.

Esempi della forma dei trust store; sostituire le coordinate fittizie con chiavi pubbliche reali:

```json
{"merchant-checkout-2026":{"kty":"EC","crv":"P-256","x":"<base64url-x>","y":"<base64url-y>"}}
```

```json
{"issuer-key-2026":{"issuer":"https://issuer.example","jwk":{"kty":"EC","crv":"P-256","x":"<base64url-x>","y":"<base64url-y>"}}}
```

Il primo oggetto configura `NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON`; il secondo `NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON`. `issuer` per le mandate è opzionale, ma se impostato deve coincidere col claim `iss` della chiave radice. Una `kid` sconosciuta viene rifiutata. Non usare discovery non autenticata come trust root.

Impostare i seguenti parametri tramite secret manager o env file escluso da Git:

```dotenv
NPG_ENABLE_AP2_TOOLS=true
NPG_AP2_REQUIRED=true
NPG_AP2_AUDIENCE=https://merchant.example/mcp-npg
NPG_AP2_MERCHANT_ID=merchant-123
NPG_AP2_MERCHANT_ISSUER=https://merchant.example
NPG_AP2_PROCESSOR_ISSUER=https://processor.example
NPG_AP2_RECEIPT_KID=processor-receipt-2026
NPG_AP2_RECEIPT_PRIVATE_KEY_FILE=/run/secrets/ap2-receipt-private.pem
NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON='{"merchant-checkout-2026":{"kty":"EC","crv":"P-256","x":"...","y":"..."}}'
NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON='{"issuer-key-2026":{"issuer":"https://issuer.example","jwk":{"kty":"EC","crv":"P-256","x":"...","y":"..."}}}'
NPG_AP2_DATABASE_PATH=/data/ap2.sqlite3
```

Montare il secret della chiave privata in sola lettura; non copiarlo nell'immagine. `NPG_AP2_REQUIRED=true` rifiuta mutazioni REST generiche, HPP/Build/Pay-by-Link e flussi legacy checkout/capture/refund. Le operazioni di lettura restano disponibili.

### Sequenza MCP dal backend merchant

1. Il backend crea e firma il checkout finale, includendo `npg_order_id` nell'header/claims del Checkout JWT: l'LLM non deve inventare prezzi, merchant, stato del checkout o ID Nexi.
2. Il backend chiama `npg_ap2_create_challenge` con Checkout JWT, ID ordine, ID strumento pagamento dalla sessione fidata e ambiente `test`, `staging` o `production`. Ottiene challenge monouso, audience, nonce e scadenza di 5 minuti. L'`orderId` demo resta entro 18 caratteri, come fortemente raccomandato da Nexi per la compatibilità con i circuiti.
3. Wallet/Shopping Agent raccoglie consenso ed emette o presenta le mandate AP2 v0.2. Per deleghe autonome vincola la presentazione a audience e nonce; il server valuta le open mandate sul checkout/pagamento finale.
4. Dopo il consenso, il client chiama `npg_ap2_authorize_payment` con challenge, lo stesso Checkout JWT, Checkout Mandate e Payment Mandate. Verifica `status == "authorized"` e conserva le ricevute firmate.
5. Il backend mappa l'instrument ID alla credenziale CP. Solo se il flusso S2S PCI è autorizzato, chiama `npg_ap2_s2s_init` da codice backend fidato. Il tool restituisce `operation_id`, `three_ds_auth_url` e, quando Nexi la fornisce, `three_ds_auth_request`: il merchant deve completare nel browser il redirect/form e la callback secondo la [documentazione S2S Nexi](https://developer.nexi.it/en/api/post-v2-svs-order-init), verificare il ritorno e solo allora invocare `npg_ap2_s2s_pay`. Il repository non ospita la callback merchant. Conservare la Payment Receipt finale.

### Esempio completo: portale voli UCP + mandato AP2 + Nexi

Il repository include un portale dimostrativo che simula un volo Roma–Londra e collega UCP, AP2 e Nexi S2S. Il feed voli è fittizio. La UI mostra ruoli distinti, messaggi applicativi e confini di responsabilità, evitando di presentare il circuito o la banca emittente come parte dell'API gateway.

Per avviare il demo, da `client/`:

```bash
uv sync --extra flight-demo
uv run --extra flight-demo python examples/flight_booking/run_demo.py
```

Apri [http://127.0.0.1:8081](http://127.0.0.1:8081). Il runner genera chiavi AP2 effimere e un token MCP temporaneo, avvia server MCP, merchant UCP e UI sulle porte `8082`, `8083` e `8081`, quindi rimuove chiavi e database temporanei all'uscita.

Nella sezione **Wallet di test** puoi aggiungere più carte di test. La scadenza si imposta con i soli selettori mese/anno (formato inviato MMYY); non viene richiesto il giorno. Le carte restano in memoria nella sessione Streamlit attiva, non sono salvate su disco e scompaiono quando la sessione termina. Il CVV è presente nel form carta, ma viene tenuto solo temporaneamente nella memoria della sessione per il prossimo pagamento, non viene scritto nel wallet persistente o su disco, e viene cancellato dopo il tentativo. Se selezioni una carta già salvata, reinserisci il CVV con il pulsante dedicato. Riavvia l'intero runner dopo aver aggiornato codice o server MCP, perché il solo refresh della pagina non riavvia il processo MCP.

### Provider del modello nella chat

La chat usa **Ollama locale o cloud** come scelta iniziale e rileva i modelli esposti dall'istanza configurata. I modelli `:cloud` / `-cloud` sono elaborati sui server Ollama e richiedono `ollama signin`; l'interfaccia li indica e avvisa che prompt e risultati UCP sono inviati a Ollama Cloud. Se non appare un modello, verifica l'endpoint e aggiorna l'elenco.

Dal selettore puoi configurare anche **OpenAI API** o **Google Gemini API**, indicando modello e chiave nell'interfaccia. La chiave viene usata solo dalla UI per la richiesta al provider selezionato, non inserita nel prompt e non registrata nel pannello. Con OpenAI o Gemini, prompt, cronologia chat, definizione del tool e risultato UCP vengono trasmessi al provider cloud scelto. Carta, CVV, chiave Nexi, token MCP e mandate firmate non vengono inviati a nessun provider LLM. Anthropic è rappresentato nella mappa dei ruoli come provider LLM equivalente, ma il selettore della demo al momento non lo integra.

La chat espone `search_flights` per la ricerca read-only nel catalogo UCP e `prepare_ap2_purchase_mandate` per una richiesta di acquisto esplicita con soglia. Se il wallet locale è configurato, il client chiede al wallet demo di firmare i mandate AP2 con la chiave locale; senza wallet viene mostrata una bozza da firmare nel portale. Il tool LLM non riceve le chiavi, non crea checkout/ordini e non avvia pagamenti Nexi. Un'autorizzazione S2S resta un'azione separata nel portale.

### Ruoli e percorso dei messaggi

| Ruolo | Cosa fa e cosa non significa |
|---|---|
| Utente / titolare | Scrive la richiesta, decide se firmare il mandato, inserisce la carta di test e completa il passaggio 3DS. |
| Provider LLM | Ollama, OpenAI o Gemini generano testo e una possibile tool-call. Non autenticano il pagamento e non sono il gateway. Anthropic è un altro provider dello stesso livello. |
| Agente e-commerce | Coordina il dialogo e la sola ricerca catalogo. La response alla tool-call viene elaborata dal client merchant. |
| Merchant Aero Demo | È il venditore: gestisce catalogo, prezzo, checkout UCP, ordine e interfaccia di consenso. |
| Client MCP merchant | Invia le tool-call MCP esplicite al server con token bearer. Le credenziali gateway restano nel percorso server/client PCI, fuori dal prompt. |
| Server MCP `mcp_npg` | Verifica autenticazione MCP e AP2, challenge, vincoli e replay; poi chiama il gateway per le operazioni S2S. |
| Nexi NPG / XPay | Gateway/API che riceve richieste S2S come `/order/init` e `/operation/{id}/pay`; restituisce un identificativo e gli esiti disponibili per il merchant. |
| Payment processor / piattaforma di elaborazione | Elabora la richiesta tecnica e integra acquiring, rischio e autorizzazione secondo prodotto e contratto. Può essere Nexi o un partner; in alcune offerte questo ruolo si sovrappone a gateway/acquirer. La demo non osserva un processor come endpoint distinto. |
| Acquirer / banca acquiring | Acquisisce i pagamenti per il merchant e regola il rapporto di acquiring. Può essere Nexi oppure una banca come Intesa Sanpaolo, in base al contratto e al profilo terminale. Non è l'issuer della carta. |
| Circuito Visa / Mastercard | Rete che instrada la richiesta fra acquirer e issuer. Non è il gateway e non decide in quanto banca emittente. |
| Issuer / banca emittente | Ha emesso la carta e decide l'autorizzazione. Il suo ACS, o quello designato per 3DS, gestisce l'autenticazione del titolare. |

I selettori illustrativi di **processor** e **acquirer** durante il pagamento sono etichette separate per spiegare i ruoli: non vengono trasmessi a Nexi e non cambiano il routing reale. Il circuito viene indicato dal prefisso della carta di test soltanto a scopo didattico. La risposta NPG non dà alla UI ogni messaggio proprietario scambiato fra processor, acquirer, circuito e issuer; la demo dichiara questi passaggi come non osservati, senza inventare identificativi o decisioni.

Il riquadro **Messaggi applicativi tra componenti** è la timeline end-to-end. Espandi ogni evento per vedere mittente, destinatario, trasporto, request, response e significato: chat→provider, provider→tool, client→merchant UCP, client MCP→`mcp_npg`, server→Nexi, handoff browser→ACS 3DS e risultato. Le chiavi, PAN, CVV, mandate/token e valori di autenticazione 3DS sono oscurati. Le richieste/risposte interne dei circuiti non sono intercettate dalla demo.

### Architettura AP2: fatti definiti e decisioni aperte

AP2 definisce i ruoli, i mandati firmati e le verifiche di autorizzazione. Non assegna un wallet specifico, non sceglie l'acquirer del merchant e non definisce il processo di clearing/settlement. Queste scelte appartengono all'integrazione commerciale e tecnica. La [specifica AP2](https://github.com/google-agentic-commerce/AP2/blob/main/docs/ap2/specification.md) distingue Shopping Agent, Credential Provider, Merchant, Merchant Payment Processor e Network.

#### Ruoli e confini

| Soggetto | Ruolo nel protocollo o nei pagamenti | Stato in questa integrazione |
|---|---|---|
| **Utente / titolare** | Decide l'acquisto e autorizza il mandato. È la persona a cui appartiene la carta o il conto. | Nella demo conferma il mandato e inserisce una carta sintetica/test. |
| **Trusted Surface** | Interfaccia fidata che mostra checkout, importo e limiti e raccoglie il consenso. La firma deve essere attribuibile al titolare. | Simulata dal portale Streamlit e da chiavi temporanee; non è un wallet o un'autenticazione forte di produzione. |
| **Shopping Agent** | Cerca prodotti, prepara checkout e mandate, presenta le prove ai verificatori. | La chat cerca voli e, su richiesta esplicita con soglia, inoltra al wallet demo la firma locale dei mandate AP2. Checkout e pagamento restano separati. |
| **Provider del modello** | Genera testo e richieste di tool; non autentica la carta, non firma il consenso e non instrada pagamenti. | Ollama locale oppure OpenAI/Gemini configurati; dati carta e chiavi non entrano nei prompt. |
| **Merchant / venditore** | Fornisce e completa il checkout, firma il checkout, verifica il Checkout Mandate e conserva ordine e prove. È il soggetto con il contratto commerciale per la vendita. | Aero Demo gestisce UCP, prezzo e ordine simulati. In produzione occorrono merchant of record, catalogo, fulfillment, policy di annullo/rimborso e backend reali. |
| **Credential Provider (CP) / wallet** | Origine della credenziale di pagamento. Verifica che il Payment Mandate autorizzi quell'uso e restituisce una credenziale adeguatamente limitata. Può essere una banca, un wallet o un provider terzo. | Non esiste un CP reale. Il wallet della demo è una struttura locale in memoria per la sessione; conserva PAN/scadenza MMYY e trattiene temporaneamente il CVV per il prossimo pagamento, senza persisterlo o tokenizzare. |
| **Merchant Payment Processor** | Riceve dal merchant la Payment Credential, verifica che sia vincolata al checkout e invia la transazione al gateway/acquiring stack. | `mcp_npg` verifica mandate e orchestra chiamate; per il percorso S2S inoltra dati carta al gateway. Non è un processor di circuito indipendente. |
| **Nexi NPG / XPay** | Gateway API che accetta la richiesta del merchant, gestisce la fase S2S e restituisce identificativi, passaggi 3DS e risultati disponibili. | La demo chiama Nexi sull'ambiente selezionato. La risposta NPG è l'unica fonte per lo stato del pagamento mostrato dalla UI. |
| **Processor** | Traduce/gestisce messaggi tecnici, controlli antifrode e routing. Può essere fornito da Nexi, dall'acquirer o da un terzo. | Il soggetto e il ruolo esatto dipendono dal contratto e dal terminale; le etichette UI sono didattiche e non cambiano il routing. |
| **Acquirer / banca acquiring** | Ha il rapporto di acquiring con il merchant; riceve transazioni, le presenta al circuito e regola il payout al merchant secondo contratto, commissioni e riserve. | Non determinabile dalla sola API. Va confermato nel contratto Nexi/acquirer del merchant. Nexi può coprire più ruoli; non presumere che gateway, processor e acquirer siano sempre entità diverse o sempre la stessa. |
| **Circuito / Network (Visa, Mastercard)** | Applica le regole del circuito e instrada messaggi tra acquiring side e issuer. Fornisce anche servizi di clearing/netting secondo il circuito. Non è la banca che ha emesso la carta. | Non è un endpoint visibile nella demo. Il circuito non è dedotto con certezza dal solo prefisso e non vengono intercettati messaggi di rete. |
| **Issuer / banca emittente** | Ha emesso la carta e gestisce il conto del titolare. Decide o delega la decisione di autorizzazione; può fornire l'ACS per 3-D Secure. | Non identificabile dalla demo. L'ACS autentica il titolare: il risultato 3DS non equivale da solo all'approvazione finanziaria della transazione. |
| **Issuer del mandato AP2** | `iss`/chiave che firma il mandato AP2 per conto dell'utente o del wallet. | Nella demo è la chiave temporanea `demo-buyer-wallet`. **Non è l'issuer della carta**: i due termini indicano soggetti diversi. |

#### Flusso di autorizzazione

La sequenza seguente separa l'autorizzazione AP2 dal pagamento con carta. La consegna della Payment Credential da un CP vero è prevista dall'architettura AP2; la demo non la implementa.

```mermaid
sequenceDiagram
    autonumber
    actor U as Utente / titolare
    participant TS as Trusted Surface / wallet
    participant A as Shopping Agent
    participant M as Merchant / UCP
    participant CP as Credential Provider
    participant N as Nexi NPG
    participant P as Processor / acquirer
    participant S as Circuito
    participant I as Issuer / ACS

    M->>A: Checkout UCP finale firmato
    A->>TS: Richiesta di autorizzazione e limiti AP2
    TS->>U: Mostra merchant, articoli, importo, strumento e durata
    U->>TS: Consenso e firma del mandato
    TS-->>A: Checkout Mandate e Payment Mandate firmati
    A->>M: Checkout Mandate
    M->>M: Verifica firma, checkout, importo e vincoli
    A->>CP: Payment Mandate e richiesta di credenziale
    CP->>CP: Verifica firma, strumento, importo, payee e limiti
    CP-->>M: Payment Credential limitata (formato da concordare)
    M->>N: S2S order/init con credenziale e ordine
    N-->>M: operationId e possibile challenge 3DS
    M->>U: Apre il challenge 3DS se richiesto
    U->>I: Autenticazione titolare presso ACS
    I-->>M: Esito/ritorno 3DS tramite flusso Nexi
    M->>N: S2S operation/{id}/pay
    N->>P: Richiesta di autorizzazione finanziaria
    P->>S: Instradamento secondo carta e acquiring
    S->>I: Richiesta di autorizzazione
    I-->>S: Approvata / rifiutata (o risposta delegata secondo regole)
    S-->>P: Risposta circuito
    P-->>N: Risposta processor/acquirer
    N-->>M: Esito gateway e identificativo operazione
    M-->>A: Payment Receipt e Checkout Receipt AP2
```

**Flusso effettivamente dimostrato qui:** il wallet locale firma i mandate AP2 e conserva più carte di test (PAN e scadenza MMYY) solo nella memoria della sessione Streamlit; ogni carta ha un ID AP2 distinto. Il CVV si raccoglie nel form del wallet e resta solo temporaneamente nella memoria di sessione per un pagamento; passa al client e al server MCP per la singola richiesta S2S, poi viene eliminato. Non viene scritto nel record persistente della carta o su disco. Dopo la verifica AP2 il client passa PAN/scadenza/CVV a `mcp_npg`, che invia a Nexi `POST /api/v2/svs/order/init`, poi gestisce il passaggio 3DS e `POST /operation/{id}/pay`. Non c'è un CP che emette un token. Questo esempio serve a mostrare i confini e non dimostra una integrazione wallet/AP2 di produzione.

#### Clearing, settlement e accredito

L'autorizzazione approva o rifiuta l'uso della carta per la transazione. Non equivale all'accredito definitivo sul conto del merchant. Dopo l'autorizzazione e l'eventuale capture, i dettagli finanziari passano nei processi di clearing e settlement previsti da circuito, acquirer e contratto. Lo schema è generale: netting, settlement banks e tempi precisi cambiano per circuito e mercato.

```mermaid
flowchart LR
    M[Merchant] -->|capture / presentment| A[Acquirer / processor]
    A -->|record di clearing| N[Circuito]
    N -->|posizioni e regolamento| I[Issuer]
    I -->|regolamento netto tramite i canali previsti| N
    N -->|regolamento verso acquiring side| A
    A -->|payout netto secondo contratto| M
    I -->|addebito su estratto conto| H[Titolare carta]
```

Visa descrive il clearing come scambio dei dettagli dopo l'autorizzazione e il settlement come regolamento tra issuer e acquirer; Mastercard descrive i propri sistemi di clearing e calcolo delle posizioni nette. In ogni integrazione vanno però confermati i flussi e le tempistiche effettive del circuito e dell'acquirer. [Visa: authorization, clearing e settlement](https://corporate.visa.com/en/solutions/visa-protect/insights/3d-secure.html), [Mastercard Switching](https://www.mastercard.com/eea/switching-services/our-technology/transaction.html).

Nel demo il server attende l'esito della chiamata Nexi e la ricevuta AP2. Il valore `EXECUTED`/ricevuta `Success` indica l'esito riportato dal gateway secondo l'adapter; **non prova che il payout sia già arrivato al conto bancario del merchant**. La demo usa `capture=IMPLICIT`; capture esplicita, rendicontazione, payout, commissioni, storni, rimborsi e chargeback non sono integrati. Per il flusso S2S Nexi restituisce il passaggio 3DS e l'operatore deve completare il redirect/ritorno previsto. La [guida S2S Nexi](https://developer.nexigroup.com/xpayintesa/en-EU/docs/server-to-server/) descrive questa autenticazione e richiede SAQ D per S2S in produzione.

#### Requisiti da soddisfare prima di un'integrazione reale

- **Merchant e contratto:** identificare il merchant of record, paese, valuta, MCC, terminale Nexi, acquirer contrattuale, processor coinvolto e responsabilità per fulfillment, rimborsi, dispute e assistenza.
- **Checkout UCP:** collegare catalogo, prezzo definitivo, inventario, ordine, idempotenza, scadenze e firma del Checkout JWT; il checkout firmato deve essere la fonte deterministica per importo/payee/item.
- **Trusted Surface e chiavi AP2:** scegliere chi raccoglie il consenso e firma le mandate; definire custodia HSM/secure enclave, issuer/key IDs fidati, pubblicazione JWKS, rotazione/revoca, audience, nonce, durata, ricevute e conservazione delle prove.
- **Wallet / CP:** selezionare il wallet del titolare o il Credential Provider, stabilire chi lo gestisce e dove è ospitato (dispositivo, app wallet, banca o servizio remoto), come viene registrato lo strumento e come il CP verifica Payment Mandate e vincoli prima di fornire una credential.
- **Formato credential:** concordare con CP e Nexi se il pagamento userà network token/cryptogram, token Nexi, credential cifrata o PAN raccolto in un form PCI. Verificare che il formato sia supportato dall'endpoint scelto. Il mandato AP2 contiene un riferimento allo strumento, non la carta.
- **Nexi e ambiente:** l'adapter S2S usa `POST /v2/svs/order/init` e `POST /v2/svs/operation/{operationId}/pay`, con i campi `card`, `order` e `paymentSession` documentati da Nexi. La pagina [Specifiche di utilizzo del servizio](https://developer.nexi.it/it/api/specifiche-di-utilizzo-del-servizio) pubblica le basi v1 per produzione (`xpay.nexigroup.com`) e test (`xpaysandbox.nexigroup.com`); le schede S2S v2 pubblicano anch'esse solo PROD e TEST. La UI include anche `staging` (`stg-ta.nexigroup.com`), ambiente dedicato già fornito per questo progetto, ma il relativo base URL S2S v2 non compare nella specifica pubblica. Prima di attribuire un errore 400 a payload o terminale, Nexi deve confermare che `https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs` sia abilitato per la specifica X-Api-Key e il terminale merchant. In caso di `GW0001: An internal error occurred`, conservare l'ID di correlazione mostrato e chiedere a Nexi di tracciare la richiesta; il messaggio da solo non identifica il campo rifiutato. [API S2S init](https://developer.nexi.it/it/api/post-v2-svs-order-init), [API S2S pay](https://developer.nexi.it/it/api/post-v2-svs-operation-operationId-pay).
- **3-D Secure:** definire chi gestisce return URL, callback server-to-server, verifica del risultato, timeout, retry e abbandono del titolare. Un click di ritorno nel browser non è prova sufficiente dell'esito del pagamento.
- **PCI e protezione dati:** mappare i sistemi che vedono PAN/CVV, classificare il perimetro PCI, retention e cancellazione. Nexi indica SAQ D per produzione S2S con carta; una credential tokenizzata/hosted può cambiare il perimetro, ma va confermato con acquirer e responsabile PCI.
- **Autorizzazione e contabilità:** decidere capture implicita/esplicita, void, refund, partial capture, payout, fees/reserve, valute, riconciliazione, estratti conto, dispute/chargeback e relativo owner operativo.
- **Circuiti e issuer:** confermare circuiti accettati, routing, eventuale stand-in authorization, servizi 3DS/ACS, network token supportato e quali dati/eventi sono consultabili da merchant e acquirer.
- **Operatività:** concordare idempotency, chiavi e rate limits, webhook/notifiche Nexi, polling e riconciliazione, osservabilità senza PAN/CVV, recovery e supporto su operazioni pendenti.

#### Decisioni ancora aperte e responsabile da coinvolgere

| Punto aperto | Domanda da chiudere | Chi deve confermarlo |
|---|---|---|
| **Di chi è il wallet e dove risiede?** | È wallet bancario dell'utente, wallet di terza parte, wallet merchant o Credential Provider indipendente? Gira su dispositivo, browser o backend? Chi fa enrollment, recovery, revoca e supporto? | Merchant e wallet/CP scelto |
| **Qual è la payment credential?** | L'ID carta locale generato dal wallet demo va mappato a network token, token Nexi, cryptogram o PAN? Chi lo emette, limita al merchant/importo e lo consegna a NPG? Quale API Nexi lo accetta? | CP, Nexi e acquirer |
| **Chi firma per l'utente?** | Quale Trusted Surface raccoglie il consenso, quale issuer AP2 firma la mandate, dove sono le chiavi e come si gestiscono revoca/rotazione? | Merchant, wallet/CP e team sicurezza |
| **Chi è processor e chi acquirer?** | Nexi agisce solo da gateway o anche da processor/acquirer? Esiste un partner (es. banca acquiring) e qual è il terminale/MID? | Nexi e acquiring bank/partner |
| **Chi decide l'autorizzazione?** | Quale issuer emette la carta? Quale ACS gestisce 3DS? Il circuito o un provider autorizzato può fare stand-in? Quali esiti arrivano a Nexi e al merchant? | Issuer, circuito, Nexi e acquirer |
| **Qual è il flusso di clearing e payout?** | Quale soggetto presenta la capture, quando avviene il clearing, su quale conto e con quale calendario il merchant riceve i fondi? Quali commissioni, riserve, valute e report? | Acquirer e merchant finance |
| **Come si prova e riconcilia l'esito?** | Quali webhook Nexi sono attivi, come si autenticavano, quali stati sono finali, come gestire timeout e duplicati, e quale ID collega ordine/AP2/NPG/estratto conto? | Merchant backend, Nexi e acquirer |
| **Quali prove AP2 si conservano?** | Dove si archiviano mandate e receipt, per quanto tempo, come si reperiscono per contestazioni e chi può presentarle? | Merchant, CP, processor e legale/compliance |

Questi punti non vanno riempiti con supposizioni: registrarli come decisioni del progetto con owner, risposta, fonte contrattuale/API e data di conferma. Finché wallet/CP, credential, acquirer e settlement non sono scelti, il portale resta una demo locale e non una reference integration end-to-end.

### Esecuzione del flusso

1. Scrivi una tratta nella chat per cercare voli oppure chiedi esplicitamente di acquistare il volo mostrato entro una soglia, ad esempio “compra quando il prezzo scende sotto 200 euro”.
2. Per la richiesta d'acquisto, il modello invoca `prepare_ap2_purchase_mandate`; con il wallet configurato, la trusted surface demo firma localmente Open Checkout/Payment Mandate AP2 e mostra il mandato. Se manca il wallet, configura la carta e firma la bozza nel portale. Nessuna richiesta Nexi è ancora partita.
3. Premi **Simula calo del prezzo sotto soglia**. Il feed di disponibilità è simulato e aggiorna il merchant UCP.
4. Premi **Crea UCP checkout e autorizza con AP2**: Aero Demo crea il checkout UCP, firma il Checkout JWT, `mcp_npg` produce challenge e verifica le mandate delegate.
5. Seleziona **Staging Nexi** (o Sandbox solo se la chiave appartiene a quell'ambiente), inserisci la carta di test e inizializza S2S. La timeline mostra il payload Nexi `order/init` con campi carta oscurati, l'eventuale URL/parametri 3DS e il ritorno del gateway.
6. Il browser del titolare apre il passaggio 3DS. Dopo il ritorno, premi **Ho completato il 3DS · verifica pagamento**: `mcp_npg` invia `operation/{id}/pay` a Nexi e attende l'esito autorevole del gateway.
7. Solo con esito Nexi positivo il merchant completa il checkout UCP e mostra la Payment Receipt AP2 firmata.

1. Interroga il catalogo dalla chat e controlla nel pannello accanto la richiesta/risposta UCP.
2. Imposta il prezzo massimo e firma il mandato AP2 nel portale.
3. Premi **Simula calo del prezzo sotto soglia**; il feed voli è una simulazione locale.
4. Premi **Crea UCP checkout e autorizza con AP2** per verificare i mandate con il server MCP; controlla challenge, nonce e risultato nel pannello dettagli.
5. Seleziona l'ambiente Nexi associato alla chiave, inserisci una carta di test, avvia S2S, completa il challenge 3DS nel browser e premi **Ho completato il 3DS**.
6. Il portale finalizza il checkout UCP solo quando Nexi restituisce un esito positivo.

Il mock UCP implementa i profili e le rotte Checkout REST necessarie all'esempio, non un servizio voli né un wallet/credential provider reali. Il portale non simula né intercetta le autorizzazioni ISO 8583/reti private fra Nexi, processor, circuito e issuer; per Nexi S2S rinvia alle [specifiche ufficiali Nexi](https://developer.nexigroup.com/xpayintesa/en-EU/docs/server-to-server/). Il ruolo di circuito e issuer è descritto secondo le guide di [Mastercard](https://www.mastercard.com/eea/switching-services/our-technology/transaction.html) e [Visa](https://corporate.visa.com/en/solutions/visa-protect/insights/3d-secure.html). Il feed non interroga un GDS; il portale non implementa autenticazione UCP di piattaforma né firme HTTP di produzione. Il runner abilita i tool PCI solo sul server demo loopback: eseguilo esclusivamente in locale, in ambiente di test/staging, con carte di test. Per un merchant reale occorrono feed e prenotazione GDS, un Trusted Surface/wallet e Credential Provider effettivi, firma/verifica HTTP UCP, endpoint HTTPS, gestione callback e trattamento carta nel perimetro PCI approvato. La [specifica UCP Checkout REST](https://ucp.dev/latest/specification/shopping/checkout/rest/) documenta discovery, header, idempotenza e requisiti di trasporto; le [specifiche AP2](https://github.com/google-agentic-commerce/AP2/blob/main/docs/ap2/specification.md) descrivono mandate dirette e autonome.

Esempio delle chiamate MCP dal client Python incluso in [`client/mcp_runtime.py`](client/mcp_runtime.py):

```python
from mcp_runtime import ClientCredentials, call_mcp_tool

merchant = ClientCredentials(
    mcp_url="https://mcp.merchant.example/mcp",
    mcp_auth_token=token_mcp,
    gateway_api_key=api_key_nexi,  # solo backend/client, mai nel prompt
    environment="test",
)
challenge_result = await call_mcp_tool(merchant, "npg_ap2_create_challenge", {
    "checkout_jwt": checkout_jwt_firmato,
    "order_id": "ORDER-123",
    "payment_instrument_id": "wallet-token-abc",
    "environment": "test",
})
# `call_mcp_tool` restituisce `CallToolResult`; leggere structuredContent.
challenge = challenge_result.structuredContent
# Consegnare challenge audience/nonce all'agent o wallet tramite canale fidato.
authorization_result = await call_mcp_tool(merchant, "npg_ap2_authorize_payment", {
    "challenge_id": challenge["challenge_id"],
    "checkout_jwt": checkout_jwt_firmato,
    "checkout_mandate": checkout_mandate_sd_jwt,
    "payment_mandate": payment_mandate_sd_jwt,
})
authorization = authorization_result.structuredContent
assert authorization["status"] == "authorized", authorization
```

Il client SDK MCP può avvolgere il risultato tool in `CallToolResult`; estrarre il contenuto strutturato/testuale secondo la versione SDK prima dell'assert. I client inclusi escludono `npg_ap2_s2s_init` e `npg_ap2_s2s_pay` dal catalogo LLM. Se possibile, passare le mandate direttamente dal wallet al backend invece di inserirle nel contesto LLM.

Il wallet Python usa l'SDK AP2 ufficiale, fissato allo stesso commit del server (`MandateClient`, `CheckoutMandate`, `PaymentMandate` e modelli `Open*`). In un ambiente wallet isolato installarlo con `pip install "ap2 @ git+https://github.com/google-agentic-commerce/AP2.git@b4587ac1d055888a73b4b21750973cffba961793"`. Conserva le chiavi private solo lato utente/agente. Esempio di presentazione con delega:

```python
from ap2.sdk.mandate import MandateClient

agent_presentation = MandateClient().present(
    holder_key=chiave_privata_agente,
    mandate_token=open_mandate_firmata,
    payloads=[mandate_closed_ap2],
    aud=challenge["audience"],
    nonce=challenge["nonce"],
)
```

Per mandate diretta, l'issuer firma la mandate chiusa e il merchant configura la sua chiave fidata. Per delega autonoma, la catena deve risalire a una radice fidata, vincolare l'agente e contenere audience/nonce challenge. Riferimenti: [agent authorization](https://github.com/google-agentic-commerce/AP2/blob/main/docs/ap2/agent_authorization.md), [flussi AP2](https://ap2-protocol.org/ap2/flows/), [sicurezza](https://ap2-protocol.org/ap2/security_and_privacy_considerations/) e [SDK Python](https://github.com/google-agentic-commerce/AP2/blob/main/code/sdk/python/ap2/sdk/README.md).

**Limite dell'integrazione:** questo repository non implementa Credential Provider, emissione di credenziali tokenizzate, checkout UCP, Trusted Surface/consenso né il form/callback 3DS del merchant. L'adapter Nexi effettua `/v2/svs/order/init`, restituisce le informazioni per il passaggio 3DS e chiama `/v2/svs/operation/{id}/pay`; il flusso AP2 imposta capture `IMPLICIT` e rifiuta capture `EXPLICIT` (capture differita non è implementata). Nexi distingue `AUTHORIZED` (solo autorizzato) da `EXECUTED` (pagamento confermato); l'adapter emette Payment Receipt `Success` solo su `EXECUTED`. Un risultato `AUTHORIZED` richiede riconciliazione del merchant e non viene presentato come pagamento completato. L'invio carta S2S è una modalità PCI tecnica, non sostituisce l'integrazione CP consigliata per agenti. Non abilitare tool PAN/CVV su un server raggiungibile da LLM. Nexi richiede SAQ D per la produzione S2S; in area test si può provare senza certificazione, secondo [guida Nexi S2S](https://developer.nexi.it/en/modalita-di-integrazione/server-to-server).

## Guide operative

- [Deployment server e reverse proxy HTTPS](#deployment)
- [Sicurezza, flusso credenziali e requisiti PCI](#sicurezza-e-credenziali)
- [Problemi comuni e diagnosi](#troubleshooting)
- [Integrazione e tool Nexi](#riferimento-dettagliato-strumenti-e-integrazione-merchant)

## Riferimenti Nexi

- [Portale sviluppatori Nexi](https://developer.nexi.it/en)
- [Introduzione API e autenticazione X-Api-Key](https://developer.nexi.it/en/api/introduzione)
- [Specifiche Nexi precedenti (deprecate)](https://developer.nexi.it/en/altro-/specifiche-precedenti)
- [Creazione ordine Hosted Payment Page](https://developer.nexi.it/en/api/post-orders-hpp)
- [Creazione ordine Pay-by-Link](https://developer.nexi.it/en/api/post-orders-paybylink)
- [Creazione ordine Build](https://developer.nexi.it/en/api/post-orders-build)
- [Nexi S2S init](https://developer.nexi.it/en/api/post-v2-svs-order-init) e [pay](https://developer.nexi.it/en/api/post-v2-svs-operation-operationId-pay)


## Console client E2E con Ollama

La console Streamlit riproduce il flusso merchant end-to-end: scelta ambiente e flusso S2S test, REST o Legacy, inserimento credenziali, selezione del modello Ollama, richiesta in linguaggio naturale e visualizzazione delle risposte MCP. In modalità S2S, Ollama può proporre solo i campi ordine; PAN e CVV si inseriscono nei campi dedicati del client, non entrano nei prompt o negli argomenti visibili al modello e vengono aggiunti alla chiamata MCP solo dopo approvazione esplicita. Il risultato può includere il collegamento 3DS, mostrato solo al merchant; il client chiama `npg_s2s_pay` con un pulsante separato dopo il ritorno del browser.

La modalità S2S della console è solo per Collaudo. Per usarla, abilita `NPG_ENABLE_PCI_TOOLS=true` su un server sandbox dedicato e riavvialo. Il flag espone i tool raw a tutti i client MCP autenticati, quindi proteggi l'endpoint con token e accesso di rete ristretto; non collegare direttamente provider LLM a quel server. Per produzione Nexi richiede SAQ D e abilitazione del terminale.

Avvia il server MCP separatamente, poi esegui la console sulla macchina che raggiunge Ollama:

```bash
cd client
uv sync
uv run streamlit run app.py --server.address 127.0.0.1 --server.port 8081
```

Apri [http://127.0.0.1:8081](http://127.0.0.1:8081). Inserisci URL MCP e token bearer, seleziona la modalità credenziali, poi scegli un modello dall'istanza Ollama. Per un client in Docker usa `host.docker.internal` se Ollama gira sull'host.

## Esempi Python per provider LLM

Gli esempi in `client/examples/` usano il function calling del provider ma mantengono il ruolo MCP nel client merchant:

1. il client legge `tools/list` dal server;
2. invia al modello solo schema e descrizione degli strumenti;
3. il modello restituisce nome e argomenti della funzione;
4. il client mostra una conferma per ogni operazione che può modificare pagamenti;
5. dopo l'approvazione il client chiama il server MCP, aggiungendo le credenziali in header;
6. il risultato torna al modello come risultato dello strumento.

La chiave gateway e le credenziali legacy non appaiono nei messaggi al provider. Il client usa prompt nascosti (`getpass`) e non accetta segreti negli argomenti CLI. Per la UI locale Ollama vedere [README client](client/README.md).

### Installazione

```bash
cd client
uv sync --extra all
```

Avviare prima il server MCP (istruzioni in [server README](server/README.md)); poi impostare il solo URL MCP e le chiavi API del provider LLM richiesto:

```bash
export NPG_MCP_URL="https://mcp.merchant.example/mcp"
export OPENAI_API_KEY="..."       # solo per l'esempio OpenAI
export OPENAI_MODEL="gpt-6.2-sol"
uv run python examples/openai_responses.py
```

Gli esempi chiedono interattivamente token MCP e credenziali gateway. Il token MCP autentica verso il server; la chiave gateway viene inviata al server esclusivamente come `X-NPG-API-Key` per le chiamate MCP.

### OpenAI

La chiamata usa il function calling documentato nelle [guide OpenAI](https://platform.openai.com/docs/guides/function-calling).

```bash
export OPENAI_API_KEY="..."
export OPENAI_MODEL="gpt-6.2-sol"
uv run python examples/openai_responses.py
```

[`client/examples/openai_responses.py`](client/examples/openai_responses.py) usa Responses API function calling. I tool REST che mutano stato richiedono digitare `APPROVE TEST` (o `APPROVE PRODUCTION`) nel terminale client.

### Gemini

Il loop manuale usa la Interactions API; il function calling è descritto nella [guida ufficiale Gemini al function calling](https://ai.google.dev/gemini-api/docs/function-calling).

```bash
export GEMINI_API_KEY="..."
export GEMINI_MODEL="gemini-4-hydrogen"
uv run --extra gemini python examples/gemini_interactions.py
```

[`client/examples/gemini_interactions.py`](client/examples/gemini_interactions.py) usa la Gemini Interactions API, deriva le dichiarazioni dagli schemi MCP e rimanda i function result al modello dal client. Il codice esegue gli strumenti dopo la conferma merchant.

### Anthropic

La conversione `tool_use` / `tool_result` segue la [documentazione Messages API Anthropic](https://docs.anthropic.com/en/docs/build-with-claude/tool-use).

```bash
export ANTHROPIC_API_KEY="..."
export ANTHROPIC_MODEL="claude-sonnet-5"
uv run --extra anthropic python examples/anthropic_messages.py
```

[`client/examples/anthropic_messages.py`](client/examples/anthropic_messages.py) converte gli schemi in `input_schema`, elabora i blocchi `tool_use` e restituisce `tool_result` dopo l'approvazione.

### Ollama locale

La gestione di function/tool call segue la [guida ufficiale Ollama](https://docs.ollama.com/capabilities/tool-calling).

```bash
export OLLAMA_URL="http://localhost:11434"
export OLLAMA_MODEL="qwen3"
uv run python examples/ollama_mcp.py
```

[`client/examples/ollama_mcp.py`](client/examples/ollama_mcp.py) interroga il runtime Ollama raggiungibile dal client merchant. Per un modello su un'altra macchina, impostare `OLLAMA_URL` all'indirizzo di quell'istanza. I segreti gateway non vengono mai inviati a Ollama.

### Snippet Python per i client LLM

Questi estratti mostrano il ciclo essenziale. Usano `client/examples/common.py` per leggere le credenziali dal terminale, scoprire gli strumenti MCP e approvare le mutazioni. Il codice completo ed eseguibile, con import, limiti di iterazione e gestione dei risultati, è in [`client/examples/`](client/examples/).

In comune ai quattro esempi:

```python
import json
import os
from examples.common import catalog, credentials, execute, schemas

merchant = credentials()             # prompt nascosti; chiave gateway resta nel client
mcp_tools = schemas(catalog(merchant))
request = input("Richiesta: ")
```

#### OpenAI Responses

```python
from openai import OpenAI

functions = [
    {"type": "function", "name": t["function"]["name"],
     "description": t["function"]["description"],
     "parameters": t["function"]["parameters"], "strict": False}
    for t in mcp_tools
]
client = OpenAI()
response = client.responses.create(model="gpt-6.2-sol", input=request, tools=functions)
for _ in range(8):
    calls = [step for step in response.output if step.type == "function_call"]
    if not calls:
        print(response.output_text)
        break
    next_input = list(response.output)
    for call in calls:
        result = execute(merchant, call.name, json.loads(call.arguments))
        next_input.append({"type": "function_call_output", "call_id": call.call_id, "output": result})
    response = client.responses.create(model="gpt-6.2-sol", input=next_input, tools=functions)
```

#### Gemini Interactions

```python
import json
from google import genai

tools = [{"type": "function", "name": t["function"]["name"],
          "description": t["function"]["description"], "parameters": t["function"]["parameters"]}
         for t in mcp_tools]
client = genai.Client()
model = "gemini-4-hydrogen"
interaction = client.interactions.create(model=model, input=request, tools=tools)
for _ in range(8):
    calls = [step for step in interaction.steps if step.type == "function_call"]
    if not calls:
        print(interaction.output_text)
        break
    results = []
    for call in calls:
        result = execute(merchant, call.name, call.arguments or {})
        results.append({"type": "function_result", "name": call.name, "call_id": call.id,
                        "result": [{"type": "text", "text": json.dumps({"result": result})}]})
    interaction = client.interactions.create(model=model, previous_interaction_id=interaction.id,
                                             tools=tools, input=results)
```

#### Anthropic Messages

```python
import os
import anthropic

tools = [{"name": t["function"]["name"], "description": t["function"]["description"],
          "input_schema": t["function"]["parameters"]} for t in mcp_tools]
client = anthropic.Anthropic()
messages = [{"role": "user", "content": request}]
for _ in range(8):
    reply = client.messages.create(model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5"),
                                   max_tokens=1600, tools=tools, messages=messages)
    messages.append({"role": "assistant", "content": reply.content})
    calls = [block for block in reply.content if block.type == "tool_use"]
    if not calls:
        print("\n".join(block.text for block in reply.content if block.type == "text"))
        break
    results = [{"type": "tool_result", "tool_use_id": call.id,
                "content": execute(merchant, call.name, call.input)} for call in calls]
    messages.append({"role": "user", "content": results})
```

#### Ollama

```python
import ollama

client = ollama.Client(host=os.getenv("OLLAMA_URL", "http://localhost:11434"))
messages = [{"role": "user", "content": request}]
for _ in range(8):
    reply = client.chat(model=os.getenv("OLLAMA_MODEL", "qwen3"), messages=messages, tools=mcp_tools)
    messages.append(reply.message.model_dump(exclude_none=True))
    calls = reply.message.tool_calls or []
    if not calls:
        print(reply.message.content)
        break
    for call in calls:
        result = execute(merchant, call.function.name, dict(call.function.arguments or {}))
        messages.append({"role": "tool", "tool_name": call.function.name, "content": result})
```

In ogni caso è il codice merchant a chiamare MCP dopo la conferma. La chiave Nexi non compare nelle dichiarazioni di funzione, negli argomenti o nei messaggi inviati ai provider.

### Trasporto MCP personalizzato

Usare [`client/mcp_runtime.py`](client/mcp_runtime.py) per mantenere la stessa separazione in una propria app:

```python
from mcp_runtime import ClientCredentials, call_mcp_tool

credentials = ClientCredentials(
    mcp_url="https://mcp.merchant.example/mcp",
    mcp_auth_token=token_mcp,
    gateway_api_key=chiave_nexi_inserita_nel_client,
    environment="test",
)
result = await call_mcp_tool(credentials, "npg_get_order", {"order_id": "ORDER1001"})
```

Non inserire `gateway_api_key` nei parametri della funzione o nei messaggi LLM. Fornire sempre conferma esplicita per ordini, capture, rimborsi, annulli, addebiti e chiamate REST mutative. Gli strumenti PCI S2S e i pagamenti su contratto memorizzato sono esclusi dai cataloghi dei client di esempio.
## Riferimento dettagliato strumenti e integrazione merchant

Il server espone strumenti MCP per i servizi Nexi NPG/XPay. Il merchant client connette il modello al catalogo e invia le chiamate al server. Il provider LLM non riceve credenziali gateway.

```text
LLM provider ← schema/argomenti → app merchant/client ── MCP ──► server ── X-Api-Key ──► Nexi
                                           │                         ▲
                                           └── X-NPG-API-Key ────────┘
```

### Configurazione e autenticazione

- Il server richiede `NPG_MCP_AUTH_TOKEN` e verifica `Authorization: Bearer <token>`.
- La chiave Nexi va inserita nel client o nella UI merchant; il client invia `X-NPG-API-Key` solo sulle chiamate MCP che eseguono strumenti.
- I campi legacy terminale, alias e MAC key sono inseriti nel client e trasmessi come `X-NPG-Terminal`, `X-NPG-Alias`, `X-NPG-Legacy-MAC-Key`.
- Nessuna di queste credenziali gateway deve essere configurata nell'ambiente o nel repository del server. Il server le usa in memoria per la richiesta corrente e le inoltra a Nexi.
- Per un deployment remoto usare HTTPS e proteggere l'accesso al client. Il token MCP è un segreto distinto dalla credenziale Nexi.
- Il modello vede solo nomi, descrizioni, schemi e argomenti degli strumenti. Le approvazioni sono responsabilità dell'app client.

### Strumenti

Gli strumenti REST accettano `environment` con valore `test`, `staging` o `production`. `staging` usa la base Nexi `https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v1`; `test` usa `xpaysandbox.nexigroup.com`. Gli importi REST sono unità minori: `1000` equivale a EUR 10,00. Le API disponibili dipendono dal contratto Nexi del merchant.

| Strumento | Funzione |
|---|---|
| `npg_get_order` | Legge lo stato di un ordine per ID merchant. |
| `npg_get_operation` | Legge un'operazione di pagamento. |
| `npg_list_payment_methods` | Elenca i metodi di pagamento disponibili. |
| `npg_get_paybylink` | Legge una richiesta Pay-by-Link. |
| `npg_rest_call` | Chiama endpoint REST Nexi documentati (GET/POST/PATCH/DELETE); origine fissa e dati carta rifiutati. Usare per operazioni abilitate quali capture, refund, cancel, contratti e servizi merchant. |
| `npg_create_hpp_order` | Crea ordine Hosted Payment Page; il titolare inserisce la carta sulla pagina Nexi. |
| `npg_create_paybylink` | Crea una richiesta Pay-by-Link. |
| `npg_create_build_order` | Avvia Nexi Build con inserimento carta in iframe Nexi. |
| `npg_legacy_simple_payment` | Prepara il form browser legacy firmato; non avvia il pagamento finché il browser non lo invia. |
| `npg_legacy_backoffice` | Esegue capture, storno/rimborso, lettura ordine e report legacy. |
| `npg_legacy_notification_mac` | Calcola il MAC atteso per le notifiche legacy. |
| `npg_s2s_init`, `npg_s2s_pay` | Flusso S2S v2: inizializzazione con carta, autenticazione 3DS sul browser del titolare, completamento dopo il ritorno. Disabilitato per default. |
| `npg_legacy_contract_payment` | Addebito contratto memorizzato; escluso dall'uso LLM e disabilitato per default. |

Gli strumenti con effetto economico richiedono approvazione esplicita nel client prima di chiamare il server. La UI inclusa blocca sempre gli strumenti PAN/CVV e addebito contratto. Non inviare dati carta in prompt, argomenti o endpoint generici: usare raccolta hosted Nexi.


#### Server-to-Server e PCI

`npg_s2s_init` e `npg_s2s_pay` implementano le API Nexi `/v2/svs/order/init` e `/v2/svs/operation/{operationId}/pay`. Il primo passo invia i dati carta al gateway e può restituire i parametri per completare 3DS; il merchant deve redirigere il browser del titolare all’issuer e chiamare `npg_s2s_pay` solo dopo il ritorno previsto dal flusso. Riferimenti: [API init](https://developer.nexi.it/en/api/post-v2-svs-order-init), [API pay](https://developer.nexi.it/en/api/post-v2-svs-operation-operationId-pay), [guida S2S](https://developer.nexigroup.com/xpayglobal/en-EU/docs/server-to-server/).

Questi tool sono omessi dal catalogo per default. Se `NPG_ENABLE_PCI_TOOLS=true`, diventano disponibili a ogni client MCP autenticato: non abilitare questa opzione su un endpoint raggiungibile da LLM o client non PCI. Nexi richiede PCI DSS SAQ D per l’uso in produzione; il sandbox Nexi consente prove tecniche senza certificazione. I test automatizzati del repository usano esclusivamente trasporto gateway simulato e dati sintetici; non dimostrano l’esito di una transazione Nexi reale.


#### Esempi argomenti MCP

Leggere un ordine:

```json
{"environment":"test","order_id":"ORDER1001"}
```

Leggere metodi di pagamento:

```json
{"environment":"test","currency":"EUR"}
```

Creare una HPP:

```json
{
  "environment":"test",
  "order_id":"ORDER1002",
  "amount":"1000",
  "currency":"EUR",
  "description":"Ordine di prova",
  "notification_url":"https://merchant.example/npg/notify",
  "return_url":"https://merchant.example/npg/return",
  "cancel_url":"https://merchant.example/npg/cancel"
}
```

REST read:

```json
{"environment":"test","method":"GET","path":"/orders/ORDER1001"}
```

Per esempi completi nei quattro provider e codice client eseguibile, vedere [esempi Python per i provider](#esempi-python-per-provider-llm).
## Architettura

`mcp_npg` separa il processo che parla con Nexi dal client merchant che parla con il modello LLM. Questa separazione consente al merchant di mantenere API key, token MCP e approvazioni fuori dai prompt.

```text
Provider LLM ⇄ app client merchant ⇄ MCP Streamable HTTP ⇄ server MCP ⇄ API Nexi
                 │                           │
                 ├─ UI / CLI / app Python     ├─ bearer token MCP
                 ├─ approvazione azioni       └─ credenziali gateway per richiesta
                 └─ chiave gateway in header
```

### Componenti

- [`server/`](server/README.md) ospita il server MCP, l'autenticazione bearer e gli adapter REST, S2S e legacy. Non legge file di credenziali Nexi e non ha una API key gateway configurata nell'ambiente.
- [`client/`](client/README.md) contiene il runtime MCP, il comando CLI, la UI Streamlit/Ollama e gli esempi provider. Il client riceve le credenziali dal merchant e le inietta nelle richieste MCP.
- [Esempi Python LLM](#esempi-python-per-provider-llm) mostrano il loop function calling: catalogo, invio al modello, approvazione nel client, chiamata MCP e restituzione del risultato.

### Autenticazione e passaggio credenziali

Il client invia `Authorization: Bearer <NPG_MCP_AUTH_TOKEN>` per autenticarsi al server e invia la chiave Nexi in `X-NPG-API-Key`. I valori sono distinti. Le credenziali legacy, quando servono, viaggiano in header separati. Il middleware server li rende disponibili all'operazione corrente e li ripulisce alla fine della richiesta.

Al modello vengono passati gli schemi degli strumenti e i dati business necessari. L'app client non aggiunge i segreti gateway agli argomenti funzione inviati dal modello; prima della chiamata MCP associa il contesto credenziali al client autenticato.

### Trasporto

Il server espone Streamable HTTP su `/mcp`, per default `127.0.0.1:8082`. Un deployment remoto deve pubblicare un endpoint HTTPS con autenticazione, autorizzazione e limitazione di traffico adeguate. La console Streamlit è un client di test, non un proxy pubblico multi-tenant.
## Sicurezza e credenziali

### Segreti gateway

La chiave Nexi si inserisce nell'app merchant, nella CLI o nella UI di test. Il client la invia al server MCP nell'header `X-NPG-API-Key` quando esegue lo strumento. Non configurarla nel file `.env` del server, nei prompt, negli schemi o negli argomenti funzione. Le credenziali legacy usano gli header `X-NPG-Terminal`, `X-NPG-Alias` e `X-NPG-Legacy-MAC-Key`.

`NPG_MCP_AUTH_TOKEN` protegge l'accesso al servizio MCP; non è una credenziale Nexi. Genera un token casuale e ruotalo se esposto. Le credenziali Nexi e il token MCP devono essere custoditi in un secret manager o in un gestore credenziali client adatto al deployment.

### Modelli e approvazioni

- Non inviare PAN, CVV o credenziali gateway ai provider LLM. Usa HPP, Pay-by-Link o Build per raccogliere i dati carta presso Nexi.
- L'app merchant deve verificare e autorizzare le richieste prima di invocare strumenti con effetti economici. La console inclusa richiede approvazione esplicita per ogni chiamata mutativa.
- `npg_rest_call` è limitato agli host Nexi configurati e rifiuta campi dati carta nel JSON; seleziona solo metodi e percorsi necessari al merchant.
- La chiave viene trasmessa solo su connessioni TLS in ambienti remoti. Non salvare segreti nei log, nelle query string, nella cronologia shell o negli screenshot.

### Strumenti PCI e legacy

`NPG_ENABLE_PCI_TOOLS=true` aggiunge `npg_s2s_init` e `npg_s2s_pay` al catalogo MCP. Il server inoltra i dati carta ricevuti dal client al gateway. La console inclusa in modalità S2S test espone a Ollama soltanto uno schema ridotto senza PAN/CVV e inietta i campi carta dal client dopo approvazione. Il server, però, rende i tool raw disponibili a ogni client MCP autenticato: abilita il flag solo su un endpoint sandbox dedicato, con token e rete limitati ai client fidati, e non consentire connessioni dirette dei provider LLM. Nexi richiede PCI DSS SAQ D per l'uso S2S in produzione; l'esposizione e l'ambiente devono essere approvati dal responsabile PCI del merchant.

`NPG_ENABLE_LEGACY_CONTRACT_CHARGES=true` espone l'addebito di un contratto memorizzato. Abilitalo solo per applicazioni merchant controllate che abbiano già verificato consenso, titolarità e autorizzazione alla transazione. La UI LLM inclusa non propone questi strumenti.

Entrambi i flag sono opt-in e impostati a `false` in [env.example](server/env.example). Gli endpoint MCP e la UI di test non sostituiscono il perimetro PCI, il controllo accessi o i processi di approvazione del merchant.
## Deployment

### Processo Python

Installa il pacchetto server e configura il token bearer:

```bash
cd server
cp env.example .env
# Imposta NPG_MCP_AUTH_TOKEN con un valore casuale robusto
uv sync
uv run npg-mcp-server
```

Default: bind su `127.0.0.1:8082`, endpoint MCP `/mcp`. Per eseguire dietro un reverse proxy, imposta `NPG_MCP_HOST=0.0.0.0` nella rete privata del container e pubblica solo tramite gateway HTTPS autenticato.

### Docker

Il container ascolta sulla porta `8082` e l'immagine non contiene segreti. Prepara il token MCP nel file locale `.env`; non inserire la API key Nexi sul server, perché il client la invia nell'header per ogni richiesta.

```bash
cd server
cp env.example .env
# Imposta NPG_MCP_AUTH_TOKEN in .env (genera un valore con: python -c 'import secrets; print(secrets.token_urlsafe(48))')
docker build -t mcp-npg:latest .
docker run --rm --name mcp-npg \
  --env-file .env \
  -e NPG_MCP_HOST=0.0.0.0 \
  -v mcp-npg-ap2:/data \
  -p 127.0.0.1:8082:8082 \
  mcp-npg:latest
```

`NPG_MCP_HOST=0.0.0.0` è necessario all'interno del container; la pubblicazione Docker è comunque legata a `127.0.0.1` sull'host. Il volume nominato `/data` conserva il database AP2 fra i riavvii. Monta la chiave privata AP2 come secret read-only separato quando abiliti AP2. Verifica l'avvio con `curl http://127.0.0.1:8082/healthz`. Per un deployment remoto, esponi la porta solo tramite rete privata e reverse proxy HTTPS con controlli d'accesso. Il file [server/.dockerignore](server/.dockerignore) esclude `.env`, ambienti virtuali e file di test dal contesto di build.

Per abilitare AP2 in Docker, monta il file secret al percorso configurato in `NPG_AP2_RECEIPT_PRIVATE_KEY_FILE`; assicurati che l'utente non root `merchant` possa leggerlo. Per esempio, aggiungi al `docker run` il mount read-only `--mount type=bind,src=/percorso/protetto/ap2-receipt-private.pem,dst=/run/secrets/ap2-receipt-private.pem,readonly` e configura il trust store in un secret manager.

Per la console S2S di Collaudo, imposta `NPG_ENABLE_PCI_TOOLS=true` nel `.env` solo su un server sandbox isolato: i tool raw diventano invocabili da ogni client MCP autenticato. Non abilitarli su un endpoint LLM condiviso o accessibile a client non PCI.

### Client merchant e UI locale

Esegui la UI sulla macchina che ha accesso all'istanza Ollama desiderata:

```bash
cd client
uv sync
uv run streamlit run app.py
```

Per uso locale mantieni la UI sul loopback. Se la usi su una rete condivisa, aggiungi autenticazione, TLS, regole firewall e isolamento per merchant: Streamlit è una console di test e non implementa un modello di tenancy.

### Checklist prima della pubblicazione

1. Configura un token MCP robusto e TLS sul gateway/reverse proxy.
2. Limita l'accesso per merchant e gli strumenti disponibili; applica rate limiting e log senza segreti.
3. Lascia disabilitati i tool PCI e gli addebiti su contratto salvo deployment dedicati e revisionati.
4. Avvia i test automatici e verifica gli endpoint health/deployment nel proprio ambiente.
5. Prova le integrazioni con credenziali Nexi sandbox del merchant prima di passare alla produzione.

La suite locale usa trasporto simulato e non certifica la raggiungibilità o il comportamento live del gateway Nexi.
## Troubleshooting

| Sintomo | Verifica |
|---|---|
| Il client riceve `401` o `403` | Controlla che server e client usino lo stesso `NPG_MCP_AUTH_TOKEN` e che il proxy inoltri `Authorization`. |
| L'errore chiede la chiave gateway | Inserisci la chiave Nexi nel client/UI. Il server non ha una chiave preconfigurata; verifica che il client invii `X-NPG-API-Key`. |
| `Illegal header value` nella console AP2 | La UI pulisce prefissi copiati come `STG:`/`Bearer` e gli spazi esterni. Se l'errore resta, reinserisci solo il valore della chiave Nexi e del token MCP, senza ritorni a capo o caratteri di controllo. |
| `npg_ap2_create_challenge` accetta solo `test` o `production` | Il server MCP raggiunto sulla porta 8082 è una versione precedente. Arresta il vecchio runner con Ctrl+C e riavvia `uv run --extra flight-demo python examples/flight_booking/run_demo.py` dalla directory `client/`; il runner ora blocca l'avvio se 8081, 8082 o 8083 sono già occupate. |
| Nexi risponde con chiave non valida | Abbina chiave e host dell'ambiente (`test`/`xpaysandbox`, `staging`/`stg-ta` o `production`) e verifica che il contratto abiliti l'API richiesta. |
| Il tool non appare in `tools/list` | S2S e addebito contratto sono disabilitati per default; controlla i relativi flag e riavvia il server. |
| S2S rifiuta la chiamata | Verifica l'abilitazione PCI del tool, la validità dei dati e il flusso 3DS lato browser. I test automatici non sostituiscono una prova sandbox. |
| La console non elenca i modelli | Controlla che Ollama sia avviato e che `OLLAMA_URL` punti all'istanza raggiungibile dal processo UI. In Docker, usa l'host gateway appropriato. |
| Streamlit non connette MCP | Controlla URL completo `/mcp`, rete, token bearer e log del server. |
| REST restituisce 403/404 | Verifica metodo, percorso, versione API e abilitazioni del contratto merchant nei riferimenti Nexi. |

Per vedere i log del server avviato in foreground, usa `LOG_LEVEL=DEBUG`. Rimuovi i segreti dai log prima di condividerli.

Per ripetere i test server:

```bash
cd server
uv run python -m unittest discover -s tests -v
```
