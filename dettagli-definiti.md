# Dettagli Definiti — Mesa-Dictator

- **19 carte già create (`cards/level-1..3/`)**: 8 `Level 1` (verde: Pinochet, Duvalier, Marcos, Milošević, Mobutu, Salazar, Ceaușescu, Gheddafi), 7 `Level 2` (blu: Franco, Idi Amin, Saddam Hussein, Castro, Kim Il Sung, Menghistu, Pol Pot), 4 `Level 3` (oro: Hitler, Mussolini, Stalin, Mao Zedong); 11 `DX` (`Right`) e 8 `SX` (`Left`).
- **Statistiche previste (`US-11`)**: `Vita`, `Attacco`, `Difesa`, `Carisma`; solo le 4 carte `Level 3` hanno abilità passiva (*Propaganda Radiofonica*, *Fascio Littorio*, *Nessun passo indietro - Ordine 227*, *Guerra di popolo*).
- **Account e Starter (`US-01..06`, `US-08`)**: registrazione e login OAuth2 + JWT (sessione scaduta forza nuovo login `401`), gestione profilo/avatar, scelta fazione (`Right`/`Left`) con 5 carte iniziali riscattabili una sola volta.
- **Team (`US-09..11`, `US-14..16`)**: catalogo globale ispezionabile, collezione personale, team valido solo con esattamente 5 carte possedute senza duplicati.
- **Battaglia PvE (`US-17..22`, `US-25`)**: difficoltà `Easy/Medium/Hard`, schieramento iniziale `3 in campo + 2 in riserva`, azioni a turni `attack`/`swap`/`escape`, salvataggio dello stato a ogni turno per crash recovery.
- **Vittoria, Premi e Storico (`US-12`, `US-19..20`, `US-23..24`)**: esito `win` immediato a `0 HP` dei 5 nemici, drop carta premio pesato per difficoltà calcolato lato server, storico immutabile con statistiche.
- **Esclusi (`NOT SUPPORTED`)**: `US-07` singolo starter iniziale, `US-13` upgrade statistiche carte, `US-26` lista amici, `US-27` sfide PvP.
- **Stack e vincoli**: microservizi RESTful su Docker Compose con HTTPS self-signed e container non-root, sanitizzazione input ed encryption at rest, frontend SvelteKit 2 + Svelte 5 (Runes) standalone esterno collegato solo al Gateway, deliverable OpenAPI, Bruno/Postman (almeno 3 servizi interni esclusi Gateway e DB Manager), Locust sul Gateway, GitHub Actions e Final Report.
