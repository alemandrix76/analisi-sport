import os
import requests
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from google import genai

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
GEMINI_KEY = get_secret("GEMINI_API_KEY")
TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_UTC = datetime.now(timezone.utc)

 [Scrivi un messaggio Telegram semplicissimo e leggibile in 3 secondi (niente asterischi markdown, niente percentuali, niente margini):
- Dividi per campionato (es. SERIE A, PREMIER LEAGUE, NHL, SHL, LIIGA).
- Per ogni partita usa una sola riga: Squadra A - Squadra B | 1: quota  X: quota  2: quota
- Alla fine aggiungi solo "Top 2 gare interessanti:" con una riga brevissima ciascuna.
Non inventare dati non presenti sopra."""
resp = client.models.generate_content(model="gemini-3.5-flash-lite", contents=prompt)
oggi_str = datetime.now(FUSO_IT).strftime("%d/%m/%Y")
messaggio = (
    f"REPORT {oggi_str}\n\n"
    f"{resp.text.strip()}\n\n"
    f"Crediti: {crediti_rimasti}"
)
    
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
            print(f"[API-Sports] league={league_id} stagione={stagione} -> {payload.get('errors') or r.status_code}")
            return {}
        data = payload.get("response", [])
        if not data:
            print(f"[API-Sports] Nessun dato per league={league_id}, stagione={stagione}")
            return {}
        tabella = data[0]["league"]["standings"][0]
        return {
            row["team"]["name"].lower(): (row["rank"], row["points"], row.get("form") or "-")
            for row in tabella
        }
    except Exception as e:
        print(f"[API-Sports] Errore: {e}")
        return {}

def trova_stats(nome_team, mappa):
    t = nome_team.lower()
    if t in mappa:
        return mappa[t]
    for k, v in mappa.items():
        if k in t or t in k:
            return v
    return None

def estrai_migliori_mercati(bookmakers):
    h2h = {}
    # Dizionario per linea: {point: {"Over": (quota, bm), "Under": (quota, bm)}}
    totals_by_point = {}
    for bm in bookmakers:
        bm_name = bm["title"]
        for m in bm.get("markets", []):
            if m["key"] == "h2h":
                for o in m["outcomes"]:
                    n, p = o["name"], o["price"]
                    if n not in h2h or p > h2h[n][0]:
                        h2h[n] = (p, bm_name)
            elif m["key"] == "totals":
                for o in m["outcomes"]:
                    pt = o.get("point")
                    side = o.get("name")  # "Over" o "Under"
                    if pt is None or side not in ("Over", "Under"):
                        continue
                    slot = totals_by_point.setdefault(pt, {})
                    if side not in slot or o["price"] > slot[side][0]:
                        slot[side] = (o["price"], bm_name)

    # Sceglie la coppia Over/Under completa con le due quote più vicine tra loro (linea principale)
    coppia_ou = None
    coppie_complete = [
        (pt, d["Over"], d["Under"])
        for pt, d in totals_by_point.items()
        if "Over" in d and "Under" in d
    ]
    if coppie_complete:
        pt, ov, un = min(coppie_complete, key=lambda x: abs(x[1][0] - x[2][0]))
        coppia_ou = (pt, ov, un)

    return h2h, coppia_ou

sezioni = []
crediti_rimasti = "?"

for camp in CAMPIONATI:
    r = requests.get(
        f"https://api.the-odds-api.com/v4/sports/{camp['odds_key']}/odds",
        params={
            "apiKey": ODDS_KEY,
            "regions": "eu",
            "markets": "h2h,totals",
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
    righe_camp = []

    for p in r.json():
        start_dt = datetime.fromisoformat(p["commence_time"].replace("Z", "+00:00"))
        if start_dt <= ORA_UTC or not p.get("bookmakers"):
            continue

        casa, trasferta = p["home_team"], p["away_team"]
        orario_it = start_dt.astimezone(FUSO_IT).strftime("%d/%m %H:%M")
        h2h, coppia_ou = estrai_migliori_mercati(p["bookmakers"])
        if not h2h:
            continue

        somma_impl = sum(1.0 / q for q, _ in h2h.values())
        margine = (somma_impl - 1.0) * 100
        esiti_txt = " | ".join(
            f"{n}: {q:.2f} ({bm}) {(1/q)/somma_impl*100:.0f}%"
            for n, (q, bm) in h2h.items()
        )

        blocco = f"• {casa} - {trasferta} ({orario_it})\n  1X2/ML: {esiti_txt}\n  Margine best-odds: {margine:.2f}%"

        if coppia_ou:
            pt, (q_ov, bm_ov), (q_un, bm_un) = coppia_ou
            blocco += f"\n  O/U {pt}: Over {q_ov:.2f} ({bm_ov}) | Under {q_un:.2f} ({bm_un})"

        st_c = trova_stats(casa, classifica)
        st_t = trova_stats(trasferta, classifica)
        if st_c or st_t:
            c_txt = f"{casa} {st_c[0]}° ({st_c[1]}pt, {st_c[2]})" if st_c else f"{casa} n/d"
            t_txt = f"{trasferta} {st_t[0]}° ({st_t[1]}pt, {st_t[2]})" if st_t else f"{trasferta} n/d"
            blocco += f"\n  Forma: {c_txt} | {t_txt}"

        righe_camp.append(blocco)
        if len(righe_camp) >= 3:
            break

    if righe_camp:
        sezioni.append(f"🏆 {camp['nome'].upper()}\n" + "\n\n".join(righe_camp))

if not sezioni:
    messaggio = "Nessuna partita pre-match trovata al momento."
else:
    testo_dati = "\n\n".join(sezioni)
    client = genai.Client(api_key=GEMINI_KEY)
    prompt = f"""Sei un analista sportivo sintetico.
Ecco i dati reali (ora italiana, best-odds EU, probabilità no-vig, coppia Over/Under principale e, dove disponibile, classifica/forma):

{testo_dati}

Scrivi una sintesi finale molto concisa per Telegram (massimo 8 righe, niente asterischi markdown):
1. I 2-3 match più equilibrati o interessanti incrociando quote e forma.
2. Eventuali margini molto bassi o negativi.
Non inventare dati non presenti sopra."""
    resp = client.models.generate_content(model="gemini-3.5-flash-lite", contents=prompt)
    oggi_str = datetime.now(FUSO_IT).strftime("%d/%m/%Y")
    messaggio = (
        f"📊 REPORT PRE-MATCH {oggi_str}\n\n"
        f"{testo_dati}\n\n"
        f"💡 Sintesi:\n{resp.text.strip()}\n\n"
        f"Crediti Odds API rimasti: {crediti_rimasti}"
    )

print(messaggio)

for i in range(0, len(messaggio), 3900):
    tg_resp = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        json={"chat_id": TG_CHAT_ID, "text": messaggio[i:i+3900]},
        timeout=10,
    )
    print("Invio Telegram:", "OK" if tg_resp.status_code == 200 else tg_resp.text)
