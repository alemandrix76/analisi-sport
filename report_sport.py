import csv
import os
import requests
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

def get_secret(name):
    val = os.getenv(name)
    if val:
        return val.strip()
    try:
        from google.colab import userdata
        return userdata.get(name).strip()
    except Exception:
        raise RuntimeError(f"Secret mancante: {name}")

ODDS_KEY = get_secret("THE_ODDS_API_KEY")
APISPORTS_KEY = get_secret("APISPORTS_KEY")
TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_UTC = datetime.now(timezone.utc)
CSV_FILE = "storico_giocate.csv"

# --- PARAMETRI MOTORE +EV (PASSO 1 + PASSO 2) ---
MIN_QUOTA = 1.55
MIN_EV = 0.02
MAX_EV = 0.15
KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 5.0
SHARP_BOOKMAKER = "pinnacle"

CAMPIONATI = [
    {"nome": "Serie A", "odds_key": "soccer_italy_serie_a", "api_football_id": 135},
    {"nome": "Premier League", "odds_key": "soccer_epl", "api_football_id": 39},
    {"nome": "NHL", "odds_key": "icehockey_nhl", "api_football_id": None},
    {"nome": "SHL", "odds_key": "icehockey_sweden_hockey_league", "api_football_id": None},
    {"nome": "Liiga", "odds_key": "icehockey_liiga", "api_football_id": None},
]

CSV_FIELDS = [
    "event_id",
    "data_segnale",
    "commence_time",
    "campionato",
    "odds_key",
    "partita",
    "home_team",
    "away_team",
    "tipo",
    "esito",
    "quota",
    "bm",
    "fair_iniziale",
    "closing_fair",
    "ev_pct",
    "stake_pct",
    "stato",          # PENDING / WIN / LOSS / VOID
    "profitto_pct",
    "clv_pct",
]


def carica_storico():
    if not os.path.exists(CSV_FILE):
        return []
    with open(CSV_FILE, mode="r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def salva_storico(righe):
    with open(CSV_FILE, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for r in righe:
            writer.writerow({k: r.get(k, "") for k in CSV_FIELDS})


def carica_classifica_calcio(league_id):
    if not league_id:
        return {}
    oggi = datetime.now(FUSO_IT)
    stagione = oggi.year if oggi.month >= 7 else oggi.year - 1
    try:
        r = requests.get(
            "https://v3.football.api-sports.io/standings",
            headers={"x-apisports-key": APISPORTS_KEY},
            params={"league": league_id, "season": stagione},
            timeout=12,
        )
        payload = r.json()
        if r.status_code != 200 or payload.get("errors"):
            return {}
        data = payload.get("response", [])
        if not data:
            return {}
        tabella = data[0]["league"]["standings"][0]
        return {
            row["team"]["name"].lower(): (row["rank"], row["points"], row.get("form") or "-")
            for row in tabella
        }
    except Exception:
        return {}


def trova_stats(nome_team, mappa):
    t = nome_team.lower()
    if t in mappa:
        return mappa[t]
    for k, v in mappa.items():
        if k in t or t in k:
            return v
    return None


def calcola_fair_probs_pinnacle(bookmakers):
    for bm in bookmakers:
        if bm.get("key") == SHARP_BOOKMAKER:
            for m in bm.get("markets", []):
                if m.get("key") == "h2h":
                    outcomes = [o for o in m.get("outcomes", []) if o.get("price", 0) > 0]
                    if len(outcomes) not in (2, 3):
                        return None
                    inv_sum = sum(1.0 / o["price"] for o in outcomes)
                    if inv_sum <= 0:
                        return None
                    return {
                        o["name"]: (1.0 / o["price"]) / inv_sum
                        for o in outcomes
                    }
    return None


def estrai_migliori_soft(bookmakers, num_esiti):
    best = {}
    for bm in bookmakers:
        if bm.get("key") == SHARP_BOOKMAKER:
            continue
        bm_name = bm["title"]
        for m in bm.get("markets", []):
            if m.get("key") == "h2h":
                outcomes = m.get("outcomes", [])
                if len(outcomes) != num_esiti:
                    continue
                for o in outcomes:
                    n, p = o["name"], o["price"]
                    if n not in best or p > best[n][0]:
                        best[n] = (p, bm_name)
    return best


def calcola_quarter_kelly(prob, quota):
    b = quota - 1.0
    if b <= 0:
        return 0.0
    ev = (prob * quota) - 1.0
    if ev <= 0:
        return 0.0
    kelly = (ev / b) * KELLY_FRACTION * 100.0
    return min(kelly, MAX_STAKE_PCT)


def aggiorna_risultati(storico):
    """Controlla i risultati delle giocate PENDING già iniziate usando /scores."""
    keys_da_controllare = set()
    for r in storico:
        if r.get("stato") != "PENDING":
            continue
        try:
            start_dt = datetime.fromisoformat(r["commence_time"].replace("Z", "+00:00"))
            if start_dt <= ORA_UTC:
                keys_da_controllare.add(r["odds_key"])
        except Exception:
            continue

    if not keys_da_controllare:
        return 0, "?"

    chiuse_ora = 0
    crediti = "?"

    for odds_key in keys_da_controllare:
        try:
            resp = requests.get(
                f"https://api.the-odds-api.com/v4/sports/{odds_key}/scores",
                params={"apiKey": ODDS_KEY, "daysFrom": 3},
                timeout=15,
            )
            if "x-requests-remaining" in resp.headers:
                crediti = resp.headers["x-requests-remaining"]
            if resp.status_code != 200:
                continue
            eventi = {e["id"]: e for e in resp.json() if e.get("completed")}
        except Exception:
            continue

        for r in storico:
            if r.get("stato") != "PENDING" or r.get("odds_key") != odds_key:
                continue
            ev = eventi.get(r["event_id"])
            if not ev or not ev.get("scores"):
                continue

            scores_map = {s["name"]: float(s["score"]) for s in ev["scores"] if s.get("score") is not None}
            home = r["home_team"]
            away = r["away_team"]
            if home not in scores_map or away not in scores_map:
                continue

            sh, sa = scores_map[home], scores_map[away]
            if sh > sa:
                vincitore = home
            elif sa > sh:
                vincitore = away
            else:
                vincitore = "Draw"

            quota = float(r["quota"])
            stake = float(r["stake_pct"])
            if r["esito"] == vincitore:
                r["stato"] = "WIN"
                r["profitto_pct"] = f"{stake * (quota - 1.0):.4f}"
            else:
                r["stato"] = "LOSS"
                r["profitto_pct"] = f"{-stake:.4f}"

            if r.get("closing_fair"):
                cf = float(r["closing_fair"])
                if cf > 0:
                    r["clv_pct"] = f"{((quota / cf) - 1.0) * 100.0:.2f}"

            chiuse_ora += 1

    return chiuse_ora, crediti


def calcola_statistiche(storico):
    chiuse = [r for r in storico if r.get("stato") in ("WIN", "LOSS")]
    if not chiuse:
        return None
    vinte = sum(1 for r in chiuse if r["stato"] == "WIN")
    perse = len(chiuse) - vinte
    stake_tot = sum(float(r["stake_pct"]) for r in chiuse)
    profitto_tot = sum(float(r["profitto_pct"]) for r in chiuse)
    roi = (profitto_tot / stake_tot * 100.0) if stake_tot > 0 else 0.0
    win_rate = (vinte / len(chiuse)) * 100.0
    clv_vals = [float(r["clv_pct"]) for r in chiuse if r.get("clv_pct") not in ("", None)]
    clv_medio = (sum(clv_vals) / len(clv_vals)) if clv_vals else None
    return {
        "chiuse": len(chiuse),
        "vinte": vinte,
        "perse": perse,
        "win_rate": win_rate,
        "profitto": profitto_tot,
        "roi": roi,
        "clv_medio": clv_medio,
    }


storico = carica_storico()
chiavi_esistenti = {(r["event_id"], r["esito"]): r for r in storico}

crediti_rimasti = "?"
nuove_salvate = 0
giocate_ev = []
partite_analizzate = 0
partite_con_pinnacle = 0

# 1. Aggiorna esito delle vecchie giocate chiuse
chiuse_ora, cred_scores = aggiorna_risultati(storico)
if cred_scores != "?":
    crediti_rimasti = cred_scores

# 2. Scarica quote attuali, aggiorna CLV e cerca nuove +EV
for camp in CAMPIONATI:
    r = requests.get(
        f"https://api.the-odds-api.com/v4/sports/{camp['odds_key']}/odds",
        params={
            "apiKey": ODDS_KEY,
            "regions": "eu",
            "markets": "h2h",
            "oddsFormat": "decimal",
        },
        timeout=15,
    )
    if "x-requests-remaining" in r.headers:
        crediti_rimasti = r.headers["x-requests-remaining"]
    if r.status_code != 200:
        print(f"[Odds API] {camp['nome']} -> status {r.status_code}")
        continue

    classifica = carica_classifica_calcio(camp["api_football_id"])

    for p in r.json():
        start_dt = datetime.fromisoformat(p["commence_time"].replace("Z", "+00:00"))
        if start_dt <= ORA_UTC or not p.get("bookmakers"):
            continue

        partite_analizzate += 1
        fair_probs = calcola_fair_probs_pinnacle(p["bookmakers"])
        if not fair_probs:
            continue

        partite_con_pinnacle += 1
        event_id = p["id"]
        casa, trasferta = p["home_team"], p["away_team"]
        orario_it = start_dt.astimezone(FUSO_IT).strftime("%d/%m %H:%M")

        # Aggiorna closing_fair per eventuali giocate già in archivio (PENDING)
        for esito, prob_reale in fair_probs.items():
            key = (event_id, esito)
            if key in chiavi_esistenti and chiavi_esistenti[key].get("stato") == "PENDING":
                cf = 1.0 / prob_reale
                chiavi_esistenti[key]["closing_fair"] = f"{cf:.4f}"
                q_orig = float(chiavi_esistenti[key]["quota"])
                chiavi_esistenti[key]["clv_pct"] = f"{((q_orig / cf) - 1.0) * 100.0:.2f}"

        num_esiti = len(fair_probs)
        tipo_mercato = "1X2" if num_esiti == 3 else "ML (OT incl.)"
        best_soft = estrai_migliori_soft(p["bookmakers"], num_esiti)

        for esito, (quota_soft, bm_name) in best_soft.items():
            if esito not in fair_probs or quota_soft < MIN_QUOTA:
                continue

            prob_reale = fair_probs[esito]
            quota_fair = 1.0 / prob_reale
            ev = (prob_reale * quota_soft) - 1.0

            if MIN_EV <= ev <= MAX_EV:
                stake = calcola_quarter_kelly(prob_reale, quota_soft)
                st_c = trova_stats(casa, classifica)
                st_t = trova_stats(trasferta, classifica)
                forma_txt = f"Classifica: {st_c[0]}° vs {st_t[0]}°" if (st_c and st_t) else ""

                giocate_ev.append({
                    "campionato": camp["nome"].upper(),
                    "partita": f"{casa} - {trasferta}",
                    "orario": orario_it,
                    "tipo": tipo_mercato,
                    "esito": esito,
                    "quota": quota_soft,
                    "bm": bm_name,
                    "fair": quota_fair,
                    "ev": ev * 100.0,
                    "stake": stake,
                    "forma": forma_txt,
                })

                key = (event_id, esito)
                if key not in chiavi_esistenti:
                    nuova_riga = {
                        "event_id": event_id,
                        "data_segnale": datetime.now(FUSO_IT).strftime("%Y-%m-%d %H:%M"),
                        "commence_time": p["commence_time"],
                        "campionato": camp["nome"].upper(),
                        "odds_key": camp["odds_key"],
                        "partita": f"{casa} - {trasferta}",
                        "home_team": casa,
                        "away_team": trasferta,
                        "tipo": tipo_mercato,
                        "esito": esito,
                        "quota": f"{quota_soft:.2f}",
                        "bm": bm_name,
                        "fair_iniziale": f"{quota_fair:.4f}",
                        "closing_fair": f"{quota_fair:.4f}",
                        "ev_pct": f"{ev * 100.0:.2f}",
                        "stake_pct": f"{stake:.4f}",
                        "stato": "PENDING",
                        "profitto_pct": "",
                        "clv_pct": "0.00",
                    }
                    storico.append(nuova_riga)
                    chiavi_esistenti[key] = nuova_riga
                    nuove_salvate += 1

salva_storico(storico)

# 3. Costruisci messaggio Telegram
giocate_ev.sort(key=lambda x: x["ev"], reverse=True)
oggi_str = datetime.now(FUSO_IT).strftime("%d/%m/%Y")
righe = [f"REPORT +EV {oggi_str}"]
righe.append(f"Gare analizzate: {partite_analizzate} (con Pinnacle: {partite_con_pinnacle})")
righe.append(f"Archivio CSV: +{nuove_salvate} nuove | {chiuse_ora} chiuse oggi")
righe.append("")

if not giocate_ev:
    righe.append("Nessuna giocata con valore (+EV) trovata oggi.")
else:
    righe.append(f"GIOCATE APPROVATE ({len(giocate_ev)}):")
    for g in giocate_ev[:10]:
        righe.append("")
        righe.append(f"[{g['campionato']}] {g['partita']} ({g['orario']})")
        righe.append(f"{g['tipo']} | {g['esito']} @ {g['quota']:.2f} ({g['bm']})")
        righe.append(f"Fair: {g['fair']:.2f} | EV: +{g['ev']:.1f}% | Stake: {g['stake']:.2f}%")
        if g["forma"]:
            righe.append(g["forma"])

stats = calcola_statistiche(storico)
pending_tot = sum(1 for r in storico if r.get("stato") == "PENDING")
righe.append("")
righe.append("STATISTICHE STORICO:")
if not stats:
    righe.append(f"In attesa risultati ({pending_tot} giocate aperte).")
else:
    clv_txt = f"{stats['clv_medio']:+.2f}%" if stats["clv_medio"] is not None else "n/d"
    righe.append(f"Chiuse: {stats['chiuse']} ({stats['vinte']}V / {stats['perse']}P) | Win: {stats['win_rate']:.1f}%")
    righe.append(f"Profitto: {stats['profitto']:+.2f}% bankroll | ROI: {stats['roi']:+.1f}%")
    righe.append(f"CLV medio: {clv_txt} | Aperte: {pending_tot}")

righe.append("")
righe.append(f"Crediti: {crediti_rimasti}")

messaggio = "\n".join(righe)
print(messaggio)

for i in range(0, len(messaggio), 3900):
    tg_resp = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        json={"chat_id": TG_CHAT_ID, "text": messaggio[i:i+3900]},
        timeout=10,
    )
    print("Invio Telegram:", "OK" if tg_resp.status_code == 200 else tg_resp.text)
