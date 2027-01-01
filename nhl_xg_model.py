import os
from datetime import datetime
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


def get_today_nhl_games(date_str):
    url = NHL_SCHEDULE_URL.format(date=date_str)
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    data = response.json()

    games = []
    for day in data.get("gameWeek", []):
        if day.get("date") != date_str:
            continue
        for g in day.get("games", []):
            start_utc = g.get("startTimeUTC")
            time_it = "TBD"
            if start_utc:
                dt_it = datetime.fromisoformat(start_utc.replace("Z", "+00:00")).astimezone(
                    ZoneInfo("Europe/Rome")
                )
                time_it = dt_it.strftime("%d/%m %H:%M")

            games.append(
                {
                    "home": g["homeTeam"]["abbrev"],
                    "away": g["awayTeam"]["abbrev"],
                    "time_it": time_it,
                }
            )
    return games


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
        "home_xG": round(home_proj, 2),
        "away_xG": round(away_proj, 2),
        "total_xG": round(total_xg, 2),
        "dynamic_line": dynamic_line,
    }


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

    games = get_today_nhl_games(today_it)
    print(f"Partite NHL trovate per {today_it}: {len(games)}")

    if not games:
        msg = f"<b>🏒 NHL xG Report ({today_it})</b>\nNessuna partita in programma oggi."
        print(msg)
        send_telegram_message(msg)
    else:
        lines = [f"<b>🏒 NHL xG Report — {today_it}</b>\n"]
        for game in games:
            home_code = normalize_team(game["home"], stats.index)
            away_code = normalize_team(game["away"], stats.index)
            if not home_code or not away_code:
                print(f"Sigla non trovata in MoneyPuck: {game['home']} vs {game['away']}")
                continue

            proj = project_match_total(stats, home_code, away_code)
            lines.append(
                f"• <b>{game['away']} @ {game['home']}</b> ({game['time_it']})\n"
                f"  xG: {proj['away_xG']} - {proj['home_xG']} | "
                f"Tot: <b>{proj['total_xG']}</b> | Linea dinamica: <b>{proj['dynamic_line']}</b>"
            )

        msg = "\n".join(lines)
        print(msg)
        send_telegram_message(msg)
