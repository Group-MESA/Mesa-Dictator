# Dettagli Aperti — Mesa-Dictator

- **Statistiche puntuali lato backend (`game-core`)**: i valori delle carte vengono generati dinamicamente nel frontend nei range di livello (`10–25`, `25–75`, `75–100`; `Carisma` `0–5%`, `5–10%`, `10–20%`); resta da allineare l'eventuale seed/logica lato `game-core` per i calcoli del combattimento e la scheda del **Gabibbo** (carta speciale finale).
- **Starter Pack (`US-06`, `US-08`)**: decidere se la scelta fazione avviene in registrazione oppure al primo login (attualmente supportate entrambe le varianti nelle API di `auth` e `game-core`).
- **Combattimento (`game_fsm` in `game-core`)**: definire formula matematica esatta del danno `Attacco`/`Difesa`, applicazione pratica di `Carisma`, entità del **bonus di fazione** (`DX`/`SX`) ed effetto esatto delle 4 abilità passive `Level 3` (*Propaganda Radiofonica*, *Fascio Littorio*, *Nessun passo indietro - Ordine 227*, *Guerra di popolo*).
- **IA PvE (`3 + 2`)**: definire eventuale limite turni anti-stallo e logica decisionale dell'IA in `game-core` (scelta bersaglio, `swap` e sostituzioni dalla panchina).
- **Scontri e Drop**: fissare template nemici (`encounters_seed.json`), modalità di sblocco del **Gabibbo** nel finale, valori `escape_probability`, percentuali di rarità per difficoltà (`US-12`), gestione carte duplicate nella collezione e dettaglio blocco scontri concorrenti (`409 Conflict`).
- **Frontend SvelteKit standalone**: scegliere adapter Node/static e definire `Dockerfile` + configurazione endpoint verso `https://localhost:5005`.
