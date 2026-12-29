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

# --- PARAMETRI MOTORE +EV (PASSO 1 - CORRETTO) ---
MIN_QUOTA = 1.55          # Filtro anti-trappola (niente favorite basse)
MIN_EV = 0.02             # Valore atteso minimo (+2.0%)
MAX_EV = 0.15             # Tetto anti-errore (+15.0% max per evitare anomalie)
KELLY_FRACTION = 0.25     # Quarter-Kelly per gestione cassa prudente
MAX_STAKE_PCT = 5.0       # Tetto massimo per singola giocata (% bankroll)
SHARP_BOOKMAKER = "pinnacle"

CAMPIONATI = [
    {"nome": "Serie A", "odds_key": "soccer_italy_serie_a", "api_football_id": 135},
    {"nome": "Premier League", "odds_key": "soccer_epl", "api_football_id": 39},
    {"nome": "NHL", "odds_key": "icehockey_nhl", "api_football_id": None},
    {"nome": "SHL", "odds_key": "icehockey_sweden_hockey_league", "api_football_id": None},
    {"nome": "Liiga", "odds_key": "icehockey_liiga", "api_football_id": None},
]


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
    """Estrae le quote h2h di Pinnacle e rimuove l'aggio (de-vigging proporzionale)."""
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
    """Trova la miglior quota h2h escludendo Pinnacle e solo con lo stesso numero di esiti (2-way vs 2-way, 3-way vs 3-way)."""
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
    """Restituisce lo stake consigliato in percentuale del bankroll."""
    b = quota - 1.0
    if b <= 0:
        return 0.0
    ev = (prob * quota) - 1.0
    if ev <= 0:
        return 0.0
    kelly = (ev / b) * KELLY_FRACTION * 100.0
    return min(kelly, MAX_STAKE_PCT)


crediti_rimasti = "?"
giocate_ev = []
partite_analizzate = 0
partite_con_pinnacle = 0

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
        num_esiti = len(fair_probs)
        tipo_mercato = "1X2" if num_esiti == 3 else "ML (OT incl.)"
        best_soft = estrai_migliori_soft(p["bookmakers"], num_esiti)
        casa, trasferta = p["home_team"], p["away_team"]
        orario_it = start_dt.astimezone(FUSO_IT).strftime("%d/%m %H:%M")

        for esito, (quota_soft, bm_name) in best_soft.items():
            if esito not in fair_probs:
                continue
            if quota_soft < MIN_QUOTA:
                continue

            prob_reale = fair_probs[esito]
            quota_fair = 1.0 / prob_reale
            ev = (prob_reale * quota_soft) - 1.0

            if MIN_EV <= ev <= MAX_EV:
                stake = calcola_quarter_kelly(prob_reale, quota_soft)
                st_c = trova_stats(casa, classifica)
                st_t = trova_stats(trasferta, classifica)
                forma_txt = ""
                if st_c and st_t:
                    forma_txt = f"Classifica: {st_c[0]}° vs {st_t[0]}°"

                giocate_ev.append({
                    "campionato": camp["nome"].upper(),
                    "partita": f"{casa} - {trasferta}",
                    "orario": orario_it,
                    "tipo": tipo_mercato,
                    "esito": esito,
                    "quota": quota_soft,
                    "bm": bm_name,
                    "fair": quota_fair,
                    "prob": prob_reale * 100.0,
                    "ev": ev * 100.0,
                    "stake": stake,
                    "forma": forma_txt,
                })

# Ordina per valore atteso (+EV) decrescente
giocate_ev.sort(key=lambda x: x["ev"], reverse=True)

oggi_str = datetime.now(FUSO_IT).strftime("%d/%m/%Y")
righe = [f"REPORT +EV {oggi_str}"]
righe.append(f"Gare analizzate: {partite_analizzate} (con Pinnacle: {partite_con_pinnacle})")
righe.append(f"Filtro: quota >= {MIN_QUOTA:.2f} | EV: +{MIN_EV*100:.0f}% / +{MAX_EV*100:.0f}%")
righe.append("")

if not giocate_ev:
    righe.append("Nessuna giocata con valore (+EV) trovata oggi.")
    righe.append("Meglio stare fermi che giocare favorite scontate.")
else:
    righe.append(f"GIOCATE APPROVATE ({len(giocate_ev)}):")
    for g in giocate_ev[:10]:
        righe.append("")
        righe.append(f"[{g['campionato']}] {g['partita']} ({g['orario']})")
        righe.append(f"{g['tipo']} | {g['esito']} @ {g['quota']:.2f} ({g['bm']})")
        righe.append(f"Fair: {g['fair']:.2f} | EV: +{g['ev']:.1f}% | Stake: {g['stake']:.2f}%")
        if g["forma"]:
            righe.append(g["forma"])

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
