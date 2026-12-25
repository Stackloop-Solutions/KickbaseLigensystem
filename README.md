# SG Bega/Humfeld – Kickbase Ligen

Statische Seite mit den Tabellen beider Kickbase-Ligen:
https://stackloop-solutions.github.io/KickbaseLigensystem/

## So funktioniert es

1. GitHub Actions (`.github/workflows/deploy.yml`) startet montags mehrmals, dienstags früh, bei
   jedem Push auf `main` und auf Knopfdruck (Actions → „Run workflow“).
2. `scripts/fetch_data.py` holt die Daten von Kickbase und schreibt `public/data/leagues.json`.
3. Der Ordner `public/` wird auf GitHub Pages veröffentlicht. Schlägt etwas fehl, bleibt der letzte
   Stand online. Nach 8 Tagen ohne Update zeigt die Seite einen Hinweis.

## Einstellungen

| Was | Wo |
| --- | --- |
| Überschrift und Zahl der Absteiger je Liga | `LIGEN` in `public/app.js` |
| Tagessiege erst ab einem bestimmten Spieltag | `SIEGE_AB_SPIELTAG` in `scripts/fetch_data.py` |
| Manager ausblenden, z. B. Admins | `AUSGESCHLOSSENE_MANAGER` in `scripts/fetch_data.py` |
| Kickbase-Zugang | Repository-Secrets `KICKBASE_EMAIL`, `KICKBASE_PASSWORD`, optional `KICKBASE_LEAGUE_IDS` |

Zum Saisonwechsel ist nichts nötig: Ohne Eintrag für die Saison zählen Tagessiege ab Spieltag 1.
Nur wenn eine Liga neu angelegt wird, ändert sich ihre ID in `LIGEN`.

## Lokal starten

`.env.example` nach `.env` kopieren und ausfüllen, dann:

```bash
pip install -r scripts/requirements.txt
```

```bash
python scripts/fetch_data.py
```

```bash
python -m http.server --directory public
```

## Sicherheit

- Zugangsdaten nur als Repository-Secrets, nie im Code oder Log.
- Keine Cookies, kein Tracking, keine fremden Server (per Content-Security-Policy erzwungen).
- Actions sind auf feste Commits gepinnt, jeder Job hat nur die nötigen Rechte.

Schriften: Inter und Outfit, SIL Open Font License (`public/fonts/`).
