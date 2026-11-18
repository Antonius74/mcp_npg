# Integrazione merchant NPG/XPay

Il server espone strumenti MCP per i servizi Nexi NPG/XPay. Il merchant client connette il modello al catalogo e invia le chiamate al server. Il provider LLM non riceve credenziali gateway.

```text
LLM provider ← schema/argomenti → app merchant/client ── MCP ──► server ── X-Api-Key ──► Nexi
                                           │                         ▲
                                           └── X-NPG-API-Key ────────┘
```

## Configurazione e autenticazione

- Il server richiede `NPG_MCP_AUTH_TOKEN` e verifica `Authorization: Bearer <token>`.
- La chiave Nexi va inserita nel client o nella UI merchant; il client invia `X-NPG-API-Key` solo sulle chiamate MCP che eseguono strumenti.
- I campi legacy terminale, alias e MAC key sono inseriti nel client e trasmessi come `X-NPG-Terminal`, `X-NPG-Alias`, `X-NPG-Legacy-MAC-Key`.
- Nessuna di queste credenziali gateway deve essere configurata nell'ambiente o nel repository del server. Il server le usa in memoria per la richiesta corrente e le inoltra a Nexi.
- Per un deployment remoto usare HTTPS e proteggere l'accesso al client. Il token MCP è un segreto distinto dalla credenziale Nexi.
- Il modello vede solo nomi, descrizioni, schemi e argomenti degli strumenti. Le approvazioni sono responsabilità dell'app client.

## Strumenti

Tutti gli strumenti REST accettano `environment` con valore `test` o `production`. Gli importi REST sono unità minori: `1000` equivale a EUR 10,00. Le API disponibili dipendono dal contratto Nexi del merchant.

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


### Server-to-Server e PCI

`npg_s2s_init` e `npg_s2s_pay` implementano le API Nexi `/v2/svs/order/init` e `/v2/svs/operation/{operationId}/pay`. Il primo passo invia i dati carta al gateway e può restituire i parametri per completare 3DS; il merchant deve redirigere il browser del titolare all’issuer e chiamare `npg_s2s_pay` solo dopo il ritorno previsto dal flusso. Riferimenti: [API init](https://developer.nexi.it/en/api/post-v2-svs-order-init), [API pay](https://developer.nexi.it/en/api/post-v2-svs-operation-operationId-pay), [guida S2S](https://developer.nexigroup.com/xpayglobal/en-EU/docs/server-to-server/).

Questi tool sono omessi dal catalogo per default. Se `NPG_ENABLE_PCI_TOOLS=true`, diventano disponibili a ogni client MCP autenticato: non abilitare questa opzione su un endpoint raggiungibile da LLM o client non PCI. Nexi richiede PCI DSS SAQ D per l’uso in produzione; il sandbox Nexi consente prove tecniche senza certificazione. I test automatizzati del repository usano esclusivamente trasporto gateway simulato e dati sintetici; non dimostrano l’esito di una transazione Nexi reale.


### Esempi argomenti MCP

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

Per esempi completi nei quattro provider e codice client eseguibile, vedere [`../../client/docs/llm-clients.md`](../../client/docs/llm-clients.md).
