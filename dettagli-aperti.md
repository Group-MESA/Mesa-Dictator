# Dettagli Aperti — Mesa-Dictator

- **Numeri `"TBD"`**: mancano i valori numerici di `Vita`, `Attacco`, `Difesa`, `Carisma` su tutte le 19 carte nei JSON (e scelta tra rigenerazione dei 19 PNG o rendering dinamico nel frontend).
- **Squilibrio Starter `SX` (`US-06`, `US-08`)**: servono 5 carte per lo starter pack, ma `SX` (`Left`) ha solo 2 carte `Level 1` (*Ceaușescu*, *Gheddafi*) contro le 6 di `DX` (`Right`).
- **Starter Pack**: decidere se assegnare 5 carte fisse o casuali, e se la scelta fazione avviene in registrazione oppure al primo login.
- **Combattimento**: definire formula matematica del danno `Attacco`/`Difesa`, ruolo effettivo di `Carisma`, eventuali bonus di fazione `DX`/`SX` ed effetto esatto delle 4 abilità passive `Level 3` (*Propaganda Radiofonica*, *Fascio Littorio*, *Nessun passo indietro - Ordine 227*, *Guerra di popolo*).
- **Arena `3 + 2` e IA**: definire schieramento avversario (`3+2` o `5 attive`), regola di subentro dopo KO (`0 HP`), conferma di 1 sola mossa per turno, eventuale limite turni anti-stallo e logica decisionale dell'IA.
- **Scontri e Drop**: fissare template nemici (`encounters_seed.json`), valori `escape_probability`, percentuali di rarità per difficoltà (`US-12`), gestione carte duplicate nella collezione e blocco di scontri concorrenti (`409 Conflict`).
- **5 scelte in `TO-DECIDE.md` + Frontend**: confermare Flask + Gunicorn TLS, mantenimento `db-manager` con auth interna, taglio microservizi (7 unendo Auth+Registration vs 8 vs 5), 5 database logici isolati su SQLite in modalità `WAL`, e configurazione adapter/Dockerfile per SvelteKit.
