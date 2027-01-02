import csv
import html
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import requests


def get_secret(name):
    val = os.getenv(name)
    if val:
        return val.strip()
    raise RuntimeError(f"Secret mancante: {name}")


TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")
ODDS_API_KEY = (os.getenv("THE_ODDS_API_KEY") or "").strip()

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_IT = datetime.now(FUSO_IT)

STORICO_CALCIO = "storico_giocate.csv"
CHECKED_FILE = "prematch_checked.csv"
NHL_LOG_FILE = "nhl_prematch_log.csv"

MIN_MINUTI_PREMATCH = 10
MAX_MINUTI_PREMATCH = 75

# Mappa campionati -> slug API pubblica gratuita ESPN
ESPN_SOCCER_SLUGS = {
    "SERIE A": "ita.1",
    "PREMIER LEAGUE": "eng.1",
    "CHAMPIONSHIP": "eng.2",
    "LA LIGA": "esp.1",
    "BUNDESLIGA 1": "ger.1",
}

ODDS_API_NHL_URL = "https://api.the-odds-api.com/v4/sports/icehockey_nhl/odds/"


def invia_telegram(testo_html):
    for tentativo in range(2):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={
                    "chat_id": TG_CHAT_ID,
                    "text": testo_html,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=10,
            )
            if r.status_code == 200:
                print("Alert Telegram inviato.")
                return
            print(f"Errore Telegram ({r.status_code}): {r.text}")
        except Exception as e:
            print(f"Tentativo {tentativo + 1} fallito su Telegram: {e}")


def carica_gia_verificati():
    esistenti = set()
    if not os.path.isfile(CHECKED_FILE):
        return esistenti
    with open(CHECKED_FILE, mode="r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            key = (row.get("key") or "").strip()
            if key:
                esistenti.add(key)
    return esistenti


def salva_verificato(key, tipo, partita):
    file_esiste = os.path.isfile(CHECKED_FILE)
    with open(CHECKED_FILE, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["key", "tipo", "partita", "data_check"])
        if not file_esiste:
            writer.writeheader()
        writer.writerow({
            "key": key,
            "tipo": tipo,
            "partita": partita,
            "data_check": ORA_IT.strftime("%Y-%m-%d %H:%M"),
        })


def salva_log_nhl(partita, orario_it, away_team, g_away, home_team, g_home, closing_odds=None):
    """Salva su CSV portieri confermati e quota di chiusura Pinnacle senza inviare notifiche."""
    file_esiste = os.path.isfile(NHL_LOG_FILE)
    line_str = f"{closing_odds['line']:.1f}" if closing_odds else ""
    over_str = f"{closing_odds['over']:.2f}" if closing_odds else ""
    under_str = f"{closing_odds['under']:.2f}" if closing_odds else ""
    book_str = closing_odds["book"] if closing_odds else ""

    with open(NHL_LOG_FILE, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "data_log_it",
                "orario_partita_it",
                "partita",
                "away_team",
                "away_goalie",
                "home_team",
                "home_goalie",
                "closing_book",
                "closing_line",
                "closing_over",
                "closing_under",
            ],
        )
        if not file_esiste:
            writer.writeheader()
        writer.writerow({
            "data_log_it": ORA_IT.strftime("%Y-%m-%d %H:%M"),
            "orario_partita_it": orario_it,
            "partita": partita,
            "away_team": away_team,
            "away_goalie": g_away,
            "home_team": home_team,
            "home_goalie": g_home,
            "closing_book": book_str,
            "closing_line": line_str,
            "closing_over": over_str,
            "closing_under": under_str,
        })
    print(f"[NHL LOG SILENZIOSO] {partita} | {g_away} vs {g_home} | Close: {line_str} O{over_str}/U{under_str}")


def parse_orario_it(orario_str):
    """Converte 'DD/MM HH:MM' nella data/ora completa con fuso Europe/Rome."""
    try:
        dt_naive = datetime.strptime(orario_str.strip(), "%d/%m %H:%M")
        dt = dt_naive.replace(year=ORA_IT.year, tzinfo=FUSO_IT)
        if (dt - ORA_IT).days < -180:
            dt = dt.replace(year=ORA_IT.year + 1)
        elif (dt - ORA_IT).days > 180:
            dt = dt.replace(year=ORA_IT.year - 1)
        return dt
    except Exception:
        return None


def nomi_compatibili(csv_name, espn_name):
    """Match flessibile tra nomi squadra The Odds API ed ESPN."""
    stop = {"fc", "cf", "ac", "as", "us", "ss", "sc", "afc", "ca", "cd", "the"}
    t1 = {w for w in csv_name.lower().replace("-", " ").split() if w not in stop and len(w) > 2}
    t2 = {w for w in espn_name.lower().replace("-", " ").split() if w not in stop and len(w) > 2}
    return bool(t1 & t2)


def fetch_nhl_closing_odds():
    """Recupera le quote totals attuali (Pinnacle) se THE_ODDS_API_KEY è impostata."""
    if not ODDS_API_KEY:
        return {}
    try:
        r = requests.get(
            ODDS_API_NHL_URL,
            params={
                "apiKey": ODDS_API_KEY,
                "regions": "eu,us",
                "markets": "totals",
                "oddsFormat": "decimal",
            },
            timeout=15,
        )
        if r.status_code != 200:
            return {}
        odds_map = {}
        for event in r.json():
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
    except Exception as e:
        print(f"Errore recupero quote di chiusura NHL: {e}")
        return {}


def find_odds_for_game(odds_map, away_name, home_name):
    if (away_name, home_name) in odds_map:
        return odds_map[(away_name, home_name)]
    away_last = away_name.split()[-1] if away_name else ""
    home_last = home_name.split()[-1] if home_name else ""
    for (o_away, o_home), val in odds_map.items():
        if away_last and home_last and away_last in o_away and home_last in o_home:
            return val
    return None


def controlla_formazioni_calcio(campionato, partita, dt_match):
    slug = ESPN_SOCCER_SLUGS.get(campionato.upper())
    if not slug or " - " not in partita:
        return None

    home_csv, away_csv = [p.strip() for p in partita.split(" - ", 1)]
    date_param = dt_match.strftime("%Y%m%d")

    try:
        sb = requests.get(
            f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard",
            params={"dates": date_param},
            timeout=10,
        )
        if sb.status_code != 200:
            return None
        events = sb.json().get("events", [])
    except Exception as e:
        print(f"Errore scoreboard ESPN ({campionato}): {e}")
        return None

    event_id = None
    for ev in events:
        comps = ev.get("competitions", [{}])[0].get("competitors", [])
        if len(comps) != 2:
            continue
        names = [c.get("team", {}).get("displayName", "") for c in comps]
        if (nomi_compatibili(home_csv, names[0]) and nomi_compatibili(away_csv, names[1])) or (
            nomi_compatibili(home_csv, names[1]) and nomi_compatibili(away_csv, names[0])
        ):
            event_id = ev.get("id")
            break

    if not event_id:
        return None

    try:
        summ = requests.get(
            f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary",
            params={"event": event_id},
            timeout=10,
        )
        if summ.status_code != 200:
            return None
        rosters = summ.json().get("rosters", [])
    except Exception as e:
        print(f"Errore summary ESPN ({partita}): {e}")
        return None

    if len(rosters) < 2:
        return None

    output = []
    titolari_totali = 0
    for r in rosters:
        team_name = r.get("team", {}).get("displayName", "Squadra")
        formazione = r.get("formation") or ""
        starters = [
            p.get("athlete", {}).get("displayName", "")
            for p in r.get("roster", [])
            if p.get("starter")
        ]
        titolari_totali += len(starters)
        nomi_attacco = ", ".join(starters[-4:]) if len(starters) >= 4 else ", ".join(starters)
        mod_txt = f" ({formazione})" if formazione else ""
        output.append(
            f"• <b>{html.escape(team_name)}</b>{mod_txt}: {len(starters)}/11 confermati\n"
            f"  <i>Focus avanzato:</i> {html.escape(nomi_attacco)}"
        )

    if titolari_totali < 22:
        return None

    return "\n".join(output)


def processa_calcio(gia_verificati):
    if not os.path.isfile(STORICO_CALCIO):
        return 0

    inviati = 0
    with open(STORICO_CALCIO, mode="r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if (row.get("inviata") or "").strip().upper() != "SI":
                continue

            ev_id = (row.get("event_id") or "").strip()
            key = f"SOCCER_{ev_id}"
            if not ev_id or key in gia_verificati:
                continue

            orario_str = (row.get("orario_it") or "").strip()
            dt_match = parse_orario_it(orario_str)
            if not dt_match:
                continue

            minuti_mancanti = (dt_match - ORA_IT).total_seconds() / 60.0
            if not (MIN_MINUTI_PREMATCH <= minuti_mancanti <= MAX_MINUTI_PREMATCH):
                continue

            campionato = (row.get("campionato") or "").strip()
            partita = (row.get("partita") or "").strip()
            prob_pct = (row.get("prob_pct") or "").strip()

            dettaglio = controlla_formazioni_calcio(campionato, partita, dt_match)
            if not dettaglio:
                continue

            msg = (
                f"<b>✅ FORMAZIONI UFFICIALI — {int(minuti_mancanti)}' al via</b>\n"
                f"[{html.escape(campionato)}] <b>{html.escape(partita)}</b> ({orario_str})\n"
                f"Segnale bot: <b>Goal Sì ({prob_pct}%)</b>\n\n"
                f"{dettaglio}\n\n"
                f"<i>Verifica rapida: portieri e attaccanti titolari ok?</i>"
            )
            invia_telegram(msg)
            salva_verificato(key, "CALCIO", partita)
            gia_verificati.add(key)
            inviati += 1

    return inviati


def controlla_portieri_nhl_oggi(gia_verificati):
    """Salva su CSV i portieri titolari confermati e le quote di chiusura NHL senza inviare alert Telegram."""
    loggati = 0
    try:
        date_str = ORA_IT.strftime("%Y-%m-%d")
        r = requests.get(f"https://api-web.nhle.com/v1/schedule/{date_str}", timeout=10)
        if r.status_code != 200:
            return 0
        game_week = r.json().get("gameWeek", [])
    except Exception as e:
        print(f"Errore API NHL schedule: {e}")
        return 0

    odds_map = None

    for day in game_week:
        for game in day.get("games", []):
            gid = str(game.get("id", ""))
            key = f"NHL_{gid}"
            if not gid or key in gia_verificati:
                continue

            start_utc_str = game.get("startTimeUTC")
            if not start_utc_str:
                continue
            dt_match = datetime.fromisoformat(start_utc_str.replace("Z", "+00:00")).astimezone(FUSO_IT)
            minuti_mancanti = (dt_match - ORA_IT).total_seconds() / 60.0
            if not (MIN_MINUTI_PREMATCH <= minuti_mancanti <= MAX_MINUTI_PREMATCH):
                continue

            away_info = game.get("awayTeam", {})
            home_info = game.get("homeTeam", {})
            away_team = away_info.get("abbrev", "AWY")
            home_team = home_info.get("abbrev", "HME")
            partita = f"{away_team} @ {home_team}"

            try:
                rr = requests.get(f"https://api-web.nhle.com/v1/gamecenter/{gid}/boxscore", timeout=10)
                if rr.status_code != 200:
                    continue
                bs = rr.json()
                p_stats = bs.get("playerByGameStats", {})
                away_goalies = [g for g in p_stats.get("awayTeam", {}).get("goalies", []) if g.get("starter")]
                home_goalies = [g for g in p_stats.get("homeTeam", {}).get("goalies", []) if g.get("starter")]
            except Exception:
                continue

            if not away_goalies or not home_goalies:
                continue

            # Carica le quote di chiusura solo se c'è almeno una partita NHL da loggare (risparmio crediti API)
            if odds_map is None:
                odds_map = fetch_nhl_closing_odds()

            away_name = f"{away_info.get('placeName', {}).get('default', '')} {away_info.get('commonName', {}).get('default', '')}".strip().lower()
            home_name = f"{home_info.get('placeName', {}).get('default', '')} {home_info.get('commonName', {}).get('default', '')}".strip().lower()
            closing_odds = find_odds_for_game(odds_map, away_name, home_name) if odds_map else None

            g_away = away_goalies[0].get("name", {}).get("default", "N/D")
            g_home = home_goalies[0].get("name", {}).get("default", "N/D")

            salva_log_nhl(
                partita=partita,
                orario_it=dt_match.strftime("%d/%m %H:%M"),
                away_team=away_team,
                g_away=g_away,
                home_team=home_team,
                g_home=g_home,
                closing_odds=closing_odds,
            )
            salva_verificato(key, "NHL", partita)
            gia_verificati.add(key)
            loggati += 1

    return loggati


if __name__ == "__main__":
    verificati = carica_gia_verificati()
    n_calcio = processa_calcio(verificati)
    n_nhl = controlla_portieri_nhl_oggi(verificati)
    print(f"Check prematch completato -> Alert Calcio={n_calcio}, NHL loggati in silenzio={n_nhl}")
