# Sicurezza e credenziali

## Segreti gateway

La chiave Nexi si inserisce nell'app merchant, nella CLI o nella UI di test. Il client la invia al server MCP nell'header `X-NPG-API-Key` quando esegue lo strumento. Non configurarla nel file `.env` del server, nei prompt, negli schemi o negli argomenti funzione. Le credenziali legacy usano gli header `X-NPG-Terminal`, `X-NPG-Alias` e `X-NPG-Legacy-MAC-Key`.

`NPG_MCP_AUTH_TOKEN` protegge l'accesso al servizio MCP; non è una credenziale Nexi. Genera un token casuale e ruotalo se esposto. Le credenziali Nexi e il token MCP devono essere custoditi in un secret manager o in un gestore credenziali client adatto al deployment.

## Modelli e approvazioni

- Non inviare PAN, CVV o credenziali gateway ai provider LLM. Usa HPP, Pay-by-Link o Build per raccogliere i dati carta presso Nexi.
- L'app merchant deve verificare e autorizzare le richieste prima di invocare strumenti con effetti economici. La console inclusa richiede approvazione esplicita per ogni chiamata mutativa.
- `npg_rest_call` è limitato agli host Nexi configurati e rifiuta campi dati carta nel JSON; seleziona solo metodi e percorsi necessari al merchant.
- La chiave viene trasmessa solo su connessioni TLS in ambienti remoti. Non salvare segreti nei log, nelle query string, nella cronologia shell o negli screenshot.

## Strumenti PCI e legacy

`NPG_ENABLE_PCI_TOOLS=true` aggiunge `npg_s2s_init` e `npg_s2s_pay` al catalogo MCP. Il server inoltra i dati carta ricevuti da quel client al gateway. Questo flag deve restare disattivato su endpoint LLM-facing e per client non inclusi nello scope PCI. Nexi richiede PCI DSS SAQ D per l'uso S2S in produzione; l'esposizione e l'ambiente devono essere approvati dal responsabile PCI del merchant.

`NPG_ENABLE_LEGACY_CONTRACT_CHARGES=true` espone l'addebito di un contratto memorizzato. Abilitalo solo per applicazioni merchant controllate che abbiano già verificato consenso, titolarità e autorizzazione alla transazione. La UI LLM inclusa non propone questi strumenti.

Entrambi i flag sono opt-in e impostati a `false` in [env.example](../server/env.example). Gli endpoint MCP e la UI di test non sostituiscono il perimetro PCI, il controllo accessi o i processi di approvazione del merchant.
