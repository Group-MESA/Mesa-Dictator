# Dettagli Aperti — Mesa-Dictator

- **Numeri puntuali delle carte nei JSON**: i range per livello sono fissati (`10–25`, `25–75`, `75–100`; `Carisma` `0–5%`, `5–10%`, `10–20%`), ma mancano i valori numerici specifici di ogni singola carta nei 19 JSON (e scelta tra rigenerazione dei 19 PNG o rendering dinamico nel frontend).
- **Squilibrio Starter `SX` (`US-06`, `US-08`)**: servono 5 carte per lo starter pack, ma `SX` (`Left`) ha solo 2 carte `Level 1` (*Ceaușescu*, *Gheddafi*) contro le 6 di `DX` (`Right`).
- **Starter Pack**: decidere se assegnare 5 carte fisse o casuali, e se la scelta fazione avviene in registrazione oppure al primo login (attualmente supportate entrambe le varianti nelle API di `auth` e `game-core`).
- **Combattimento (`game_fsm` in `game-core`)**: definire formula matematica esatta del danno `Attacco`/`Difesa`, applicazione pratica di `Carisma`, eventuali bonus di fazione `DX`/`SX` ed effetto esatto delle 4 abilità passive `Level 3` (*Propaganda Radiofonica*, *Fascio Littorio*, *Nessun passo indietro - Ordine 227*, *Guerra di popolo*).
- **Arena `3 + 2` e IA**: definire schieramento avversario (`3+2` o `5 attive`), eventuale limite turni anti-stallo e logica decisionale dell'IA PvE in `game-core`.
- **Scontri e Drop**: fissare template nemici (`encounters_seed.json`), valori `escape_probability`, percentuali di rarità per difficoltà (`US-12`), gestione carte duplicate nella collezione e dettaglio blocco scontri concorrenti (`409 Conflict`).
- **Frontend SvelteKit standalone**: scegliere adapter Node/static e definire `Dockerfile` + configurazione endpoint verso `https://localhost:5005`.
