import csv
import math
import os
from datetime import datetime, timedelta, timezone
from io import StringIO
from zoneinfo import ZoneInfo

import pandas as pd
import requests

# URL diretti MoneyPuck (stagione 2026-2027)
MONEYPUCK_TEAMS_URL = (
    "https://moneypuck.com/moneypuck/playerData/seasonSummary/2026/regular/teams.csv"
)
MONEYPUCK_GOALIES_URL = (
    "https://moneypuck.com/moneypuck/playerData/seasonSummary/2026/regular/goalies.csv"
)

# API ufficiale NHL per calendario e controllo Back-to-Back
NHL_SCHEDULE_URL = "https://api-web.nhle.com/v1/schedule/{date}"

# The Odds API per le quote NHL (totals = Over/Under)
ODDS_API_NHL_URL = "https://api.the-odds-api.com/v4/sports/icehockey_nhl/odds/"

# Soglie segnale verde
MIN_DIFF = 0.40
MIN_EV_PCT = 2.0  # +EV minimo in percentuale

# Fattore campo NHL (casa vs trasferta)
HOME_ADV = 1.04
AWAY_PEN = 0.96

# Eventuali differenze di sigla tra API NHL e MoneyPuck
TEAM_MAP = {
    "UTA": "UTA",
    "LAK": "L.A",
    "NJD": "N.J",
    "SJS": "S.J",
    "TBL": "T.B",
}


def load_nhl_xg_data(url=MONEYPUCK_TEAMS_URL):
    headers = {"User-Agent": "Mozilla/5.0"}
    response = requests.get(url, headers=headers, timeout=20)
    response.raise_for_status()
    df = pd.read_csv(StringIO(response.text))
    df = df[df["situation"] == "all"].copy()

    # Miscela 80% xG + 20% gol reali per catturare qualità di tiro/finalizzazione
    gp = df["games_played"].clip(lower=1)
    xgf_pg = df["xGoalsFor"] / gp
    xga_pg = df["xGoalsAgainst"] / gp
    if "goalsFor" in df.columns and "goalsAgainst" in df.columns:
        gf_pg = df["goalsFor"] / gp
        ga_pg = df["goalsAgainst"] / gp
        df["off_rating"] = 0.80 * xgf_pg + 0.20 * gf_pg
        df["def_rating"] = 0.80 * xga_pg + 0.20 * ga_pg
    else:
        df["off_rating"] = xgf_pg
        df["def_rating"] = xga_pg

    return df[["team", "games_played", "off_rating", "def_rating"]].set_index("team")


def load_goalie_gsax_by_team(url=MONEYPUCK_GOALIES_URL):
    """Calcola il GSAx/60 medio pesato per squadra da MoneyPuck (con fallback sicuro)."""
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(url, headers=headers, timeout=20)
        response.raise_for_status()
        gdf = pd.read_csv(StringIO(response.text))
        gdf = gdf[gdf["situation"] == "all"].copy()

        # Colonne standard MoneyPuck: icetime (secondi), xGoals, goals, team
        if not {"team", "icetime", "xGoals", "goals"}.issubset(gdf.columns):
            print("Colonne goalies.csv diverse dal previsto: salto correzione portieri.")
            return {}

        gdf = gdf[gdf["icetime"] > 0].copy()
        grouped = gdf.groupby("team", as_index=False).agg(
            icetime=("icetime", "sum"),
            xGoals=("xGoals", "sum"),
            goals=("goals", "sum"),
        )
        # GSAx = Expected Goals Against - Goals Against (positivo = portiere migliore)
        gsax_map = {}
        for _, row in grouped.iterrows():
            minutes = row["icetime"] / 60.0
            if minutes < 120:
                continue
            gsax_per_60 = ((row["xGoals"] - row["goals"]) / minutes) * 60.0
            # Limite prudente ±0.35 gol per evitare distorsioni
            gsax_map[row["team"]] = max(-0.35, min(0.35, float(gsax_per_60)))

        print(f"Dati portieri GSAx caricati per {len(gsax_map)} squadre.")
        return gsax_map
    except Exception as e:
        print(f"Errore caricamento goalies.csv (proseguo senza): {e}")
        return {}


def normalize_team(abbrev, df_index):
    if abbrev in df_index:
        return abbrev
    mapped = TEAM_MAP.get(abbrev)
    if mapped and mapped in df_index:
        return mapped
    return None


def get_teams_played_on_date(date_str):
    """Restituisce l'insieme delle sigle NHL che hanno giocato nella data indicata."""
    try:
        url = NHL_SCHEDULE_URL.format(date=date_str)
        response = requests.get(url, timeout=20)
        response.raise_for_status()
        data = response.json()
        played = set()
        for day in data.get("gameWeek", []):
            if day.get("date") != date_str:
                continue
            for g in day.get("games", []):
                played.add(g["homeTeam"]["abbrev"])
                played.add(g["awayTeam"]["abbrev"])
        return played
    except Exception as e:
        print(f"Errore controllo Back-to-Back per {date_str}: {e}")
        return set()


def get_upcoming_nhl_games(date_str):
    url = NHL_SCHEDULE_URL.format(date=date_str)
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    data = response.json()

    now_utc = datetime.now(timezone.utc)
    games = []

    for day in data.get("gameWeek", []):
        if day.get("date") != date_str:
            continue
        for g in day.get("games", []):
            start_utc_str = g.get("startTimeUTC")
            if not start_utc_str:
                continue

            dt_utc = datetime.fromisoformat(start_utc_str.replace("Z", "+00:00"))
            # Filtro solo pre-match
            if dt_utc <= now_utc:
                continue

            dt_it = dt_utc.astimezone(ZoneInfo("Europe/Rome"))
            home_info = g["homeTeam"]
            away_info = g["awayTeam"]

            home_name = f"{home_info.get('placeName', {}).get('default', '')} {home_info.get('commonName', {}).get('default', '')}".strip()
            away_name = f"{away_info.get('placeName', {}).get('default', '')} {away_info.get('commonName', {}).get('default', '')}".strip()

            games.append(
                {
                    "home": home_info["abbrev"],
                    "away": away_info["abbrev"],
                    "home_name": home_name.lower(),
                    "away_name": away_name.lower(),
                    "time_it": dt_it.strftime("%d/%m %H:%M"),
                }
            )
    return games


def fetch_nhl_totals_odds():
    api_key = os.getenv("THE_ODDS_API_KEY")
    if not api_key:
        print("THE_ODDS_API_KEY non impostata: salto il recupero quote.")
        return {}

    params = {
        "apiKey": api_key,
        "regions": "eu,us",
        "markets": "totals",
        "oddsFormat": "decimal",
    }
    try:
        response = requests.get(ODDS_API_NHL_URL, params=params, timeout=20)
        response.raise_for_status()
        remaining = response.headers.get("x-requests-remaining", "N/D")
        print(f"Quote NHL recuperate. Crediti API residui: {remaining}")
        data = response.json()
    except Exception as e:
        print(f"Errore recupero quote NHL: {e}")
        return {}

    odds_map = {}
    for event in data:
        h_name = event.get("home_team", "").lower()
        a_name = event.get("away_team", "").lower()
        bookmakers = event.get("bookmakers", [])
        if not bookmakers:
            continue

        chosen_bm = next((b for b in bookmakers if b.get("key") == "pinnacle"), bookmakers[0])
        for market in chosen_bm.get("markets", []):
            if market.get("key") != "totals":
                continue
            outcomes = market.get("outcomes", [])
            over = next((o for o in outcomes if o.get("name") == "Over"), None)
            under = next((o for o in outcomes if o.get("name") == "Under"),
