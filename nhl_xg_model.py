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

# Parametri bet365 e cuscinetto prudente portieri non confermati
BET365_MIN_EV = 0.03       # +3% EV minimo richiesto su bet365
GOALIE_CUSHION = 0.25      # Margine prudente in xG (0.25 gol)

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


def poisson_pmf(lam, k):
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def poisson_over_under_probs(total_lam, line, max_goals=18):
    """Calcola probabilità esatte di Over, Under e Push su linea reale (es. 6.0 o 6.5)."""
    p_over = 0.0
    p_under = 0.0
    p_push = 0.0
    for k in range(max_goals + 1):
        pk = poisson_pmf(total_lam, k)
        if k > line:
            p_over += pk
        elif k < line:
            p_under += pk
        else:
            p_push += pk
    return p_over, p_under, p_push


def calc_ev_pct(p_win, p_push, decimal_odds):
    """EV% tenendo conto anche dell'eventuale rimborso (push) su linee intere."""
    p_lose = max(0.0, 1.0 - p_win - p_push)
    ev = p_win * (decimal_odds - 1.0) - p_lose * 1.0
    return ev * 100.0


def bet365_min_odds_text(total_lam, side="OVER", min_ev=BET365_MIN_EV, cushion=GOALIE_CUSHION):
    """
    Calcola la quota minima accettabile su bet365 (2 scelte: 5.5 e 6.5, OT/SO inclusi)
    applicando un cuscinetto prudente sui portieri non ancora confermati.
    """
    if side == "OVER":
        safe_lam = max(0.5, total_lam - cushion)
        p55, _, _ = poisson_over_under_probs(safe_lam, 5.5)
        p65, _, _ = poisson_over_under_probs(safe_lam, 6.5)
        min_55 = (1.0 + min_ev) / p55 if p55 > 0 else 99.0
        min_65 = (1.0 + min_ev) / p65 if p65 > 0 else 99.0
        return (
            f"🎯 b365 min (+{int(min_ev * 100)}% EV, -{cushion:.2f} xG): "
            f"O5.5 ≥ <b>{min_55:.2f}</b> | O6.5 ≥ <b>{min_65:.2f}</b>"
        )

    safe_lam = total_lam + cushion
    _, p55, _ = poisson_over_under_probs(safe_lam, 5.5)
    _, p65, _ = poisson_over_under_probs(safe_lam, 6.5)
    min_55 = (1.0 + min_ev) / p55 if p55 > 0 else 99.0
    min_65 = (1.0 + min_ev) / p65 if p65 > 0 else 99.0
    return (
        f"🎯 b365 min (+{int(min_ev * 100)}% EV, +{cushion:.2f} xG): "
        f"U5.5 ≥ <b>{min_55:.2f}</b> | U6.5 ≥ <b>{min_65:.2f}</b>"
    )


def project_match_total(df, home_team, away_team, gsax_map, home_b2b, away_b2b):
    home = df.loc[home_team]
    away = df.loc[away_team]

    league_avg = float(df["off_rating"].mean())
    home_proj = float(((home["off_rating"] * away["def_rating"]) / league_avg) * HOME_ADV)
    away_proj = float(((away["off_rating"] * home["def_rating"]) / league_avg) * AWAY_PEN)

    # 2. Correzione Back-to-Back (difesa più stanca / possibile backup goalie)
    if home_b2b:
        home_proj -= 0.08
        away_proj += 0.15
    if away_b2b:
        away_proj -= 0.08
        home_proj += 0.15

    # 3. Correzione portieri (GSAx/60: un portiere positivo riduce i gol subiti)
    home_gsax = gsax_map.get(home_team, 0.0)
    away_gsax = gsax_map.get(away_team, 0.0)
    away_proj -= home_gsax * 0.50
    home_proj -= away_gsax * 0.50

    home_proj = max(1.2, home_proj)
    away_proj = max(1.2, away_proj)
    total_xg = home_proj + away_proj
    dynamic_line = round(total_xg * 2) / 2

    return {
        "home": home_team,
        "away": away_team,
        "home_xG": home_proj,
        "away_xG": away_proj,
        "total_xG": total_xg,
        "dynamic_line": dynamic_line,
        "home_b2b": home_b2b,
        "away_b2b": away_b2b,
    }


def find_odds_for_game(odds_map, away_name, home_name):
    if (away_name, home_name) in odds_map:
        return odds_map[(away_name, home_name)]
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
    now_it = datetime.now(ZoneInfo("Europe/Rome"))
    today_it = now_it.strftime("%Y-%m-%d")
    yesterday_it = (now_it - timedelta(days=1)).strftime("%Y-%m-%d")

    stats = load_nhl_xg_data()
    gsax_map = load_goalie_gsax_by_team()
    played_yesterday = get_teams_played_on_date(yesterday_it)
    print(
        f"Dati caricati: {len(stats)} squadre | "
        f"Squadre in B2B da ieri ({yesterday_it}): {len(played_yesterday)}"
    )

    games = get_upcoming_nhl_games(today_it)
    print(f"Partite NHL pre-match trovate per {today_it}: {len(games)}")

    if not games:
        print("Nessuna partita pre-match rimasta oggi: nessun messaggio inviato.")
    else:
        odds_map = fetch_nhl_totals_odds()
        lines = [f"<b>🏒 NHL xG Pro — Segnali 🟢 ({today_it})</b>\n"]

        for game in games:
            home_code = normalize_team(game["home"], stats.index)
            away_code = normalize_team(game["away"], stats.index)
            if not home_code or not away_code:
                print(f"Sigla non trovata in MoneyPuck: {game['home']} vs {game['away']}")
                continue

            home_b2b = game["home"] in played_yesterday
            away_b2b = game["away"] in played_yesterday

            proj = project_match_total(stats, home_code, away_code, gsax_map, home_b2b, away_b2b)
            odds = find_odds_for_game(odds_map, game["away_name"], game["home_name"])
            if not odds:
                continue

            diff = proj["total_xG"] - odds["line"]
            p_over, p_under, p_push = poisson_over_under_probs(proj["total_xG"], odds["line"])
            ev_over = calc_ev_pct(p_over, p_push, odds["over"])
            ev_under = calc_ev_pct(p_under, p_push, odds["under"])

            if diff >= MIN_DIFF and ev_over >= MIN_EV_PCT:
                signal = f" 🟢 <b>OVER {odds['line']:.1f}</b>"
                prob_ev_txt = f"Prob: {p_over * 100:.1f}% | EV: <b>{ev_over:+.1f}%</b>"
                b365_txt = bet365_min_odds_text(proj["total_xG"], side="OVER")
            elif diff <= -MIN_DIFF and ev_under >= MIN_EV_PCT:
                signal = f" 🟢 <b>UNDER {odds['line']:.1f}</b>"
                prob_ev_txt = f"Prob: {p_under * 100:.1f}% | EV: <b>{ev_under:+.1f}%</b>"
                b365_txt = bet365_min_odds_text(proj["total_xG"], side="UNDER")
            else:
                continue

            b2b_tags = []
            if away_b2b:
                b2b_tags.append(f"{game['away']} B2B")
            if home_b2b:
                b2b_tags.append(f"{game['home']} B2B")
            b2b_txt = f" | ⚠️ {', '.join(b2b_tags)}" if b2b_tags else ""

            entry = (
                f"• <b>{game['away']} @ {game['home']}</b> ({game['time_it']}){b2b_txt}\n"
                f"  xG agg.: {proj['away_xG']:.2f} - {proj['home_xG']:.2f} | "
                f"Tot: <b>{proj['total_xG']:.2f}</b> | Δ <b>{diff:+.2f}</b>\n"
                f"  {odds['book']}: O {odds['over']:.2f} / U {odds['under']:.2f} | {prob_ev_txt}\n"
                f"  {signal}\n"
                f"  {b365_txt}"
            )
            lines.append(entry)

        if len(lines) == 1:
            print("Nessun segnale verde (+EV e |Δ| >= 0.40) oggi: nessun messaggio inviato.")
        else:
            msg = "\n\n".join(lines)
            print(msg)
            send_telegram_message(msg)
