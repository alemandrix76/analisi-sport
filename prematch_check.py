import csv
import html
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests


def get_secret(name):
    val = os.getenv(name)
    if val:
        return val.strip()
    raise RuntimeError(f"Secret mancante: {name}")


TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_IT = datetime.now(FUSO_IT)

STORICO_CALCIO = "storico_giocate.csv"
STORICO_NHL = "storico_nhl.csv"
CHECKED_FILE = "prematch_checked.csv"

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


def parse_orario_it(orario_str):
    """Converte 'DD/MM HH:MM' nella data/ora completa con fuso Europe/Rome."""
    try:
        dt_naive = datetime.strptime(orario_str.strip(), "%d/%m %H:%M")
        dt = dt_naive.replace(year=ORA_IT.year, tzinfo=FUSO_IT)
        # Gestione cambio anno (es. 31/12 -> 01/01)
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
        # Mostra modulo + ultimi 4 nomi (tipicamente centrocampisti/attaccanti)
        nomi_attacco = ", ".join(starters[-4:]) if len(starters) >= 4 else ", ".join(starters)
        mod_txt = f" ({formazione})" if formazione else ""
        output.append(f"• <b>{html.escape(team_name)}</b>{mod_txt}: {len(starters)}/11 confermati\n  <i>Focus avanzato:</i> {html.escape(nomi_attacco)}")

    # Invia solo se sono davvero uscite le formazioni ufficiali (11 titolari per lato)
    if titolari_totali < 22:
        return None

    return "\n".join(output)


def processa_calcio(gia_verificati):
    if not os.path.isfile(STORICO_CALCIO):
        return 0

    inviati = 0
    with open(STORICO_CALCIO, mode="r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            # Controlla solo le partite che il bot ha effettivamente segnalato ("SI")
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


def controlla_portieri_nhl_oggi():
    """Interroga l'API pubblica NHL per trovare i portieri titolari confermati delle gare imminenti."""
    inviati = 0
    try:
        date_str = ORA_IT.strftime("%Y-%m-%d")
        r = requests.get(f"https://api-web.nhle.com/v1/schedule/{date_str}", timeout=10)
        if r.status_code != 200:
            return 0
        game_week = r.json().get("gameWeek", [])
    except Exception as e:
        print(f"Errore API NHL schedule: {e}")
        return 0

    gia_verificati = carica_gia_verificati()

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

            away_team = game.get("awayTeam", {}).get("abbrev", "AWY")
            home_team = game.get("homeTeam", {}).get("abbrev", "HME")
            partita = f"{away_team} @ {home_team}"

            # Controlla il boxscore / right-rail dell'evento per i goalie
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

            g_away = away_goalies[0].get("name", {}).get("default", "N/D")
            g_home = home_goalies[0].get("name", {}).get("default", "N/D")

            msg = (
                f"<b>🏒 STARTING GOALIES CONFERMATI — {int(minuti_mancanti)}' al via</b>\n"
                f"<b>{html.escape(partita)}</b> ({dt_match.strftime('%d/%m %H:%M')})\n"
                f"• {html.escape(away_team)}: <b>{html.escape(g_away)}</b>\n"
                f"• {html.escape(home_team)}: <b>{html.escape(g_home)}</b>"
            )
            invia_telegram(msg)
            salva_verificato(key, "NHL", partita)
            gia_verificati.add(key)
            inviati += 1

    return inviati


if __name__ == "__main__":
    verificati = carica_gia_verificati()
    n_calcio = processa_calcio(verificati)
    n_nhl = controlla_portieri_nhl_oggi()
    print(f"Check prematch completato -> Alert inviati: Calcio={n_calcio}, NHL={n_nhl}")
