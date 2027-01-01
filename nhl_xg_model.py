import os
from datetime import datetime, timezone
from io import StringIO
from zoneinfo import ZoneInfo

import pandas as pd
import requests

# URL diretto MoneyPuck per le statistiche di squadra NHL (stagione 2026-2027)
MONEYPUCK_TEAMS_URL = (
    "https://moneypuck.com/moneypuck/playerData/seasonSummary/2026/regular/teams.csv"
)

# API ufficiale NHL per il calendario giornaliero
NHL_SCHEDULE_URL = "https://api-web.nhle.com/v1/schedule/{date}"

# The Odds API per le quote NHL (totals = Over/Under)
ODDS_API_NHL_URL = "https://api.the-odds-api.com/v4/sports/icehockey_nhl/odds/"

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
    df["xGF_per_game"] = df["xGoalsFor"] / df["games_played"]
    df["xGA_per_game"] = df["xGoalsAgainst"] / df["games_played"]
    return df[["team", "games_played", "xGF_per_game", "xGA_per_game"]].set_index("team")


def normalize_team(abbrev, df_index):
    if abbrev in df_index:
        return abbrev
    mapped = TEAM_MAP.get(abbrev)
    if mapped and mapped in df_index:
        return mapped
    return None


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
            # Filtro solo pre-match: salta le partite già iniziate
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

        # Priorità a Pinnacle se presente, altrimenti primo bookmaker disponibile
        chosen_bm = next((b for b in bookmakers if b.get("key") == "pinnacle"), bookmakers[0])
        for market in chosen_bm.get("markets", []):
            if market.get("key") != "totals":
                continue
            outcomes = market.get("outcomes", [])
            over = next((o for o in outcomes if o.get("name") == "Over"), None)
            under = next((o for o in outcomes if o.get("name") == "Under"), None)
            if over and under and "point" in over:
                odds_map[(a_name, h_name)] = {
                    "book": chosen_bm.get("title", chosen_bm.get("key")),
                    "line": float(over["point"]),
                    "over": float(over["price"]),
                    "under": float(under["price"]),
                }
                break
    return odds_map


def project_match_total(df, home_team, away_team):
    home = df.loc[home_team]
    away = df.loc[away_team]

    league_avg_xg = float(df["xGF_per_game"].mean())
    home_proj = float((home["xGF_per_game"] * away["xGA_per_game"]) / league_avg_xg)
    away_proj = float((away["xGF_per_game"] * home["xGA_per_game"]) / league_avg_xg)
    total_xg = home_proj + away_proj
    dynamic_line = round(total_xg * 2) / 2

    return {
        "home": home_team,
        "away": away_team,
        "home_xG": home_proj,
        "away_xG": away_proj,
        "total_xG": total_xg,
        "dynamic_line": dynamic_line,
    }


def find_odds_for_game(odds_map, away_name, home_name):
    if (away_name, home_name) in odds_map:
        return odds_map[(away_name, home_name)]
    # Fallback parziale sul nome comune (es. "penguins", "wild")
    away_last = away_name.split()[-1] if away_name else ""
    home_last = home_name.split()[-1] if home_name else ""
    for (o_away, o_home), val in odds_map.items():
        if away_last in o_away and home_last in o_home:
            return val
    return None


def send_telegram_message(text):
    token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Variabili Telegram non impostate: salto l'invio.")
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }
    response = requests.post(url, json=payload, timeout=20)
    response.raise_for_status()
    print("Messaggio Telegram NHL inviato con successo.")


if __name__ == "__main__":
    today_it = datetime.now(ZoneInfo("Europe/Rome")).strftime("%Y-%m-%d")
    stats = load_nhl_xg_data()
    print(f"Dati MoneyPuck caricati per {len(stats)} squadre NHL.")

    games = get_upcoming_nhl_games(today_it)
    print(f"Partite NHL pre-match trovate per {today_it}: {len(games)}")

    if not games:
        print("Nessuna partita pre-match rimasta oggi: nessun messaggio inviato.")
    else:
        odds_map = fetch_nhl_totals_odds()
        lines = [f"<b>🏒 NHL xG Pre-Match — {today_it}</b>\n"]

        for game in games:
            home_code = normalize_team(game["home"], stats.index)
            away_code = normalize_team(game["away"], stats.index)
            if not home_code or not away_code:
                print(f"Sigla non trovata in MoneyPuck: {game['home']} vs {game['away']}")
                continue

            proj = project_match_total(stats, home_code, away_code)
            odds = find_odds_for_game(odds_map, game["away_name"], game["home_name"])

            entry = (
                f"• <b>{game['away']} @ {game['home']}</b> ({game['time_it']})\n"
                f"  xG: {proj['away_xG']:.2f} - {proj['home_xG']:.2f} | "
                f"Tot: <b>{proj['total_xG']:.2f}</b> | Linea mod.: <b>{proj['dynamic_line']:.1f}</b>"
            )
            
            if odds:
                diff = proj["total_xG"] - odds["line"]
                signal = ""
                if diff >= 0.40:
                    signal = " 🟢 <b>Segnale Over</b>"
                elif diff <= -0.40:
                    signal = " 🟢 <b>Segnale Under</b>"
                else:
                    signal = " ⚪ Neutro"    

                entry += (
                    f"\n  {odds['book']}: Linea <b>{odds['line']:.1f}</b> "
                    f"(O {odds['over']:.2f} / U {odds['under']:.2f}) | Δ <b>{diff:+.2f}</b>{signal}"
                )
            else:
                entry += "\n  Quote O/U non disponibili"

            lines.append(entry)

        msg = "\n".join(lines)
        print(msg)
        send_telegram_message(msg)
