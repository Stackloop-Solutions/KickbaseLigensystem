#!/usr/bin/env python3
"""
Kickbase Liga Datenfetcher

Holt die Tabellenstände aller Kickbase-Ligen des Accounts und schreibt sie als
statische JSON-Datei nach public/data/leagues.json. Kein Firebase, keine
Datenbank – die Datei wird vom GitHub-Actions-Workflow erzeugt und direkt mit
auf GitHub Pages deployed.
"""

import os
import json
import sys
import logging
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

# ─── Logging ────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

# ─── Umgebungsvariablen laden ────────────────────────────────────────────────
load_dotenv()

try:
    KICKBASE_EMAIL = os.environ["KICKBASE_EMAIL"]
    KICKBASE_PASSWORD = os.environ["KICKBASE_PASSWORD"]
except KeyError as missing:
    log.error("Umgebungsvariable %s fehlt. Siehe .env.example.", missing)
    sys.exit(1)

# Optional: Kommagetrennte Liga-IDs filtern (leer = alle Ligen)
_league_ids_env = os.environ.get("KICKBASE_LEAGUE_IDS", "").strip()
FILTER_LEAGUE_IDS = [x.strip() for x in _league_ids_env.split(",") if x.strip()]

# Manager, die in einer Liga nicht in der Tabelle auftauchen sollen (z. B. Admins,
# die dort nur verwalten und nicht mitspielen). Pro Liga-ID eine Menge von
# User-IDs – bewusst NICHT global, weil dieselben Accounts in der anderen Liga
# ganz normal mitspielen.
AUSGESCHLOSSENE_MANAGER = {
    # SG Bega/Humfeld II – Christopher und Julian sind hier nur Admins
    "6853982": {"2644886", "3185901"},
}

# Zielpfad der generierten Datei (Repo-Root/public/data/leagues.json)
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "public" / "data" / "leagues.json"

# ─── Kickbase API ────────────────────────────────────────────────────────────
BASE_URL = "https://api.kickbase.com"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "User-Agent": "Kickbase/ios",
}

# Bundesliga – Fallback, falls eine Liga keinen Wettbewerb ('cpi') mitliefert
STANDARD_WETTBEWERB = "1"
# Wert von 'st' bei einem beendeten Spiel
SPIEL_BEENDET = 2

# Ab diesem Spieltag werden Spieltagssiege gezählt (davor wurden die Ligen
# zurückgesetzt). Zur neuen Saison auf 1 stellen!
SIEGE_AB_SPIELTAG = 15


class KickbaseClient:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.token = None
        self.user_id = ""

    def login(self, email: str, password: str) -> None:
        """Authentifizierung gegen die Kickbase API v4."""
        payload = {"em": email, "pass": password, "loy": False, "rep": {}}
        log.info("Logge mich bei Kickbase ein ...")
        resp = self.session.post(f"{BASE_URL}/v4/user/login", json=payload, timeout=30)

        if resp.status_code != 200:
            log.error("Login fehlgeschlagen: %s – %s", resp.status_code, resp.text)
            sys.exit(1)

        data = resp.json()
        self.token = data.get("tkn") or data.get("token") or data.get("accessToken")

        user_obj = data.get("user") or data.get("u") or {}
        if isinstance(user_obj, dict):
            self.user_id = str(user_obj.get("id") or user_obj.get("i") or "")
        else:
            self.user_id = str(user_obj)

        if not self.token:
            log.error("Kein Token in der Antwort gefunden. Antwort-Struktur: %s", list(data.keys()))
            sys.exit(1)

        self.session.headers["Authorization"] = f"Bearer {self.token}"
        log.info("Login erfolgreich. User-ID: '%s'", self.user_id)

    def get_leagues(self) -> list[dict]:
        """Gibt alle Ligen zurück, in denen der User Mitglied ist."""
        resp = self.session.get(f"{BASE_URL}/v4/leagues", timeout=30)
        log.info("GET /v4/leagues Status: %s", resp.status_code)

        leagues = []
        if resp.status_code == 200:
            data = resp.json()
            # 'lins' ist der aktuelle v4 Key für 'Leagues In'
            leagues = data.get("leagues") or data.get("items") or data.get("lins") or data.get("l") or []

        if not leagues:
            log.info("Keine Ligen in v4 gefunden, versuche v2 Fallback ...")
            resp2 = self.session.get(f"{BASE_URL}/user/leagues", timeout=30)
            if resp2.status_code == 200:
                leagues = resp2.json().get("leagues") or []

        if isinstance(leagues, dict):
            leagues = leagues.get("leagues") or leagues.get("items") or []

        log.info("Gefundene Ligen: %d", len(leagues))
        return leagues

    def get_standings_raw(self, league_id: str) -> dict:
        """Holt das komplette Ranking-Objekt einer Liga."""
        resp = self.session.get(f"{BASE_URL}/v4/leagues/{league_id}/ranking", timeout=30)
        if resp.status_code != 200:
            log.warning("Ranking für Liga %s fehlgeschlagen: %s", league_id, resp.status_code)
            return {}
        return resp.json()

    def _get_json(self, path: str, params: dict | None = None) -> dict:
        """GET, das bei jedem Fehler eine requests-Exception wirft."""
        resp = self.session.get(f"{BASE_URL}{path}", params=params, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def get_finished_matchdays(self, competition_id: str) -> list[int]:
        """Nummern aller Spieltage, deren Spiele sämtlich beendet sind."""
        data = self._get_json(f"/v4/competitions/{competition_id}/matchdays")
        tage = data.get("it") or []
        beendet = sorted(
            tag["day"]
            for tag in tage
            if tag.get("it") and all(spiel.get("st") == SPIEL_BEENDET for spiel in tag["it"])
        )
        log.info("  Spielplan: %d Spieltage, aktuell %s, beendet: %s",
                 len(tage), data.get("day", "?"), ", ".join(map(str, beendet)) or "keine")
        return beendet

    def get_matchday_points(self, league_id: str, day: int) -> dict[str, int]:
        """Punkte aller Manager an genau diesem Spieltag (User-ID → Punkte)."""
        data = self._get_json(f"/v4/leagues/{league_id}/ranking", {"dayNumber": day})
        # 'mdp' = Matchday Points. 'sp' wären die Saisonpunkte.
        return {str(m.get("i")): m["mdp"] for m in data.get("us") or [] if m.get("mdp") is not None}


# ─── Hilfsfunktionen ─────────────────────────────────────────────────────────

def _clean_manager(raw: dict) -> dict:
    """Normalisiert einen Manager-/Standings-Eintrag (ohne Rang)."""
    # User-Objekt kann direkt in raw oder unter 'u' liegen
    user_data = raw.get("u") if isinstance(raw.get("u"), dict) else raw
    name = user_data.get("n") or user_data.get("name") or user_data.get("userName") or "Unbekannt"

    return {
        "userId": str(user_data.get("i") or user_data.get("userId") or raw.get("id", "")),
        # Kickbase liefert Namen teils mit Leerzeichen am Ende
        "name": str(name).strip(),
        "points": raw.get("sp") or raw.get("pt") or raw.get("points") or raw.get("totalPoints") or 0,
        "teamValue": raw.get("tv") or raw.get("teamValue") or 0,
    }


def _league_id(league: dict) -> str:
    return str(league.get("i") or league.get("id") or "")


def _league_name(league: dict) -> str:
    return league.get("n") or league.get("name") or _league_id(league)


def spieltagssiege(kb: KickbaseClient, league: dict, ausgeschlossen: set[str]) -> dict[str, int] | None:
    """
    Zählt die Spieltagssiege pro User-ID anhand der Punkte je Spieltag.

    Kickbase' eigener Zähler geht beim Zurücksetzen einer Liga verloren, deshalb
    wird selbst gerechnet. Nur komplett beendete Spieltage ab
    SIEGE_AB_SPIELTAG zählen; bei Punktgleichstand bekommt jeder Beteiligte
    den Sieg.

    Gibt None zurück, wenn sich die Siege nicht ermitteln lassen – die Seite
    zeigt dann "–" statt einer falschen 0.
    """
    league_id = _league_id(league)
    try:
        beendet = kb.get_finished_matchdays(str(league.get("cpi") or STANDARD_WETTBEWERB))
        tage = [tag for tag in beendet if tag >= SIEGE_AB_SPIELTAG]
        punkte_je_tag = {tag: kb.get_matchday_points(league_id, tag) for tag in tage}
    except (requests.RequestException, KeyError, TypeError, AttributeError) as err:
        log.warning("  Spieltagssiege für Liga %s nicht ermittelbar: %s", league_id, err)
        return None

    if not beendet:
        # Vor dem ersten Spieltag normal, sonst hat sich das API-Format geändert
        log.warning("  Kein beendeter Spieltag im Spielplan gefunden – Siege unbekannt")
        return None

    siege: dict[str, int] = {}
    ohne_punkte = []
    for tag, punkte in punkte_je_tag.items():
        punkte = {uid: p for uid, p in punkte.items() if uid not in ausgeschlossen}
        # Nur Nullen = an diesem Tag wurde nicht gespielt oder die Daten sind weg
        if not any(punkte.values()):
            ohne_punkte.append(tag)
            continue
        bestwert = max(punkte.values())
        for uid, p in punkte.items():
            if p == bestwert:
                siege[uid] = siege.get(uid, 0) + 1

    log.info("  Spieltagssiege: %d von %d beendeten Spieltagen ab Spieltag %d ausgewertet",
             len(tage) - len(ohne_punkte), len(tage), SIEGE_AB_SPIELTAG)
    if ohne_punkte:
        log.warning("  Ohne Punkte (nicht gezählt): Spieltag %s", ", ".join(map(str, ohne_punkte)))

    # Beendete Spieltage, aber nirgends Punkte → unbekannt statt überall 0
    if tage and not siege:
        return None
    return siege


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    log.info("═══ Kickbase Datenfetcher gestartet ═══")

    kb = KickbaseClient()
    kb.login(KICKBASE_EMAIL, KICKBASE_PASSWORD)

    all_leagues = kb.get_leagues()

    if FILTER_LEAGUE_IDS:
        leagues = [lg for lg in all_leagues if _league_id(lg) in FILTER_LEAGUE_IDS]
        log.info("Gefilterte Ligen: %d von %d", len(leagues), len(all_leagues))
    else:
        leagues = all_leagues

    if not leagues:
        log.error("Keine Ligen gefunden! Bitte KICKBASE_LEAGUE_IDS prüfen.")
        sys.exit(1)

    result_leagues = []

    for league in leagues:
        league_id = _league_id(league)
        league_name = _league_name(league)

        if not league_id:
            log.warning("Liga ohne ID übersprungen: %s", league)
            continue

        log.info("── Verarbeite Liga: '%s' (%s) ──", league_name, league_id)

        ranking_data = kb.get_standings_raw(league_id)
        raw_standings = ranking_data.get("us") or ranking_data.get("users") or []

        if not raw_standings:
            log.warning("Keine Standings für Liga %s – übersprungen", league_id)
            continue

        raw_standings.sort(key=lambda x: x.get("sp") or 0, reverse=True)
        standings = [_clean_manager(m) for m in raw_standings]

        # Admins o. Ä. entfernen, bevor die Ränge vergeben werden – so bleibt
        # die Tabelle lückenlos von 1 an durchnummeriert.
        ausgeschlossen = AUSGESCHLOSSENE_MANAGER.get(league_id, set())
        if ausgeschlossen:
            vorher = len(standings)
            entfernt = [m["name"] for m in standings if m["userId"] in ausgeschlossen]
            standings = [m for m in standings if m["userId"] not in ausgeschlossen]
            log.info("  ⊘ %d von %d Managern ausgeschlossen: %s",
                     vorher - len(standings), vorher, ", ".join(entfernt) or "–")

        # Gleiche Punktzahl = gleicher Platz, danach wird übersprungen (1, 2, 2, 4)
        for i, manager in enumerate(standings):
            gleichstand = i > 0 and manager["points"] == standings[i - 1]["points"]
            manager["rank"] = standings[i - 1]["rank"] if gleichstand else i + 1

        if not standings:
            log.warning("Liga %s hat nach dem Ausschluss keine Manager mehr – übersprungen", league_id)
            continue

        siege = spieltagssiege(kb, league, ausgeschlossen)
        for manager in standings:
            manager["matchdayWins"] = None if siege is None else siege.get(manager["userId"], 0)

        result_leagues.append({
            "id": league_id,
            "name": league_name,
            "standings": standings,
        })
        log.info("  ✓ %d Manager in der Tabelle", len(standings))

    if not result_leagues:
        # Lieber mit Fehler abbrechen, als die bestehende Seite mit leeren Daten
        # zu überschreiben – das letzte erfolgreiche Deployment bleibt dann online.
        log.error("Keine einzige Liga mit Tabellendaten – breche ab, ohne zu schreiben.")
        sys.exit(1)

    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "matchdayWinsFrom": SIEGE_AB_SPIELTAG,
        "leagues": result_leagues,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    log.info("═══ Fertig: %d Ligen → %s ═══", len(result_leagues), OUTPUT_PATH)


if __name__ == "__main__":
    main()
