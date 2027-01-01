import html
import os
import requests
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

def get_secret(name):
    val = os.getenv(name)
    if val:
        return val.strip()
    raise RuntimeError(f"Secret mancante: {name}")

ODDS_KEY = get_secret("THE_ODDS_API_KEY")
TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_UTC = datetime.now(timezone.utc)

# --- PARAMETRI DASHBOARD ALTA PROBABILITÀ ---
SHARP_BOOKMAKER = "pinnacle"
BOOKMAKER_WHITELIST = ["william hill", "888sport", "codere", "marathon", "unibet", "betsson", "betclic"]

MIN_PROB_PCT = 52.0          # mostra solo gare con almeno 52% di probabilità reale (Goal Sì)
MIN_ORE_PREMATCH = 0.0       # prende anche gare vicine al fischio d'inizio
MAX_ORE_PREMATCH = 48.0      # guarda fino a 48 ore avanti
MAX_BTTS_MATCH = 3           # max partite controllate per giro (1 credito/partita)

# Ordine di priorità dei campionati
CAMPIONATI = [
    {"nome": "Serie A", "odds_key": "soccer_italy_serie_a"},
    {"nome": "Premier League", "odds_key": "soccer_epl"},
    {"nome": "Championship", "odds_key": "soccer_efl_champ"},
    {"nome": "Serie B", "odds_key": "soccer_italy_serie_b"},
    {"nome": "Bundesliga 1", "odds_key": "soccer_germany_bundesliga"},
]


def rimuovi_margine_power(prices):
    raw = [1.0 / p for p in prices]
    inv_sum = sum(raw)
    if inv_sum <= 1.0 or any(p <= 1.0 for p in prices):
        return [r / inv_sum for r in raw]
    lo, hi = 1.0, 20.0
    for _ in range(50):
        mid = (lo + hi) / 2.0
        if sum(r ** mid for r in raw) > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2.0
    probs = [r ** k for r in raw]
    total = sum(probs)
    return [pr / total for pr in probs]


def fascia_probabilita(prob_pct):
    if prob_pct >= 60.0:
        return "🟢 ALTA"
    elif prob_pct >= 55.0:
        return "🟡 BUONA"
    return "⚪ DISCRETA"


def controlla_btts_evento(odds_key, event_id):
    """Scarica solo il mercato BTTS per una singola partita (1 credito)."""
    try:
        r = requests.get(
            f"https://api.the-odds-api.com/v4/sports/{odds_key}/events/{event_id}/odds",
            params={
                "apiKey": ODDS_KEY,
                "regions": "eu",
                "markets": "btts",
                "oddsFormat": "decimal",
            },
            timeout=10,
        )
        cred = r.headers.get("x-requests-remaining")
        if r.status_code != 200:
            return None, cred

        data = r.json()
        q_pin_yes = None
        pr_fair_yes = None
        best_soft = None  # (quota, nome_bookmaker)

        for bm in data.get("bookmakers", []):
            key = bm.get("key", "")
            title = bm.get("title", "")
            for m in bm.get("markets", []):
                if m.get("key") != "btts":
                    continue
                outs = [o for o in m.get("outcomes", []) if o.get("price", 0) > 0]
                if len(outs) != 2:
                    continue

                if key == SHARP_BOOKMAKER:
                    probs = rimuovi_margine_power([o["price"] for o in outs])
                    for o, pr in zip(outs, probs):
                        if o.get("name") == "Yes":
                            q_pin_yes = float(o["price"])
                            pr_fair_yes = pr
                elif any(b in title.lower() for b in BOOKMAKER_WHITELIST):
                    for o in outs:
                        if o.get("name") == "Yes":
                            p = float(o["price"])
                            if not best_soft or p > best_soft[0]:
                                best_soft = (p, title)

        if q_pin_yes is None or pr_fair_yes is None:
            return None, cred

        return {
            "q_pin": q_pin_yes,
            "prob_pct": pr_fair_yes * 100.0,
            "best_soft": best_soft,
        }, cred
    except Exception:
        return None, None


def invia_telegram(testo_html):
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
    print("Invio Telegram:", "OK" if r.status_code == 200 else r.text)


risultati = []
crediti_rimasti = "?"
controllate = 0

for camp in CAMPIONATI:
    if controllate >= MAX_BTTS_MATCH:
        break

    # L'endpoint /events NON consuma crediti
    try:
        ev_resp = requests.get(
            f"https://api.the-odds-api.com/v4/sports/{camp['odds_key']}/events",
            params={"apiKey": ODDS_KEY},
            timeout=12,
        )
        if ev_resp.status_code != 200:
            continue
        eventi = ev_resp.json()
    except Exception:
        continue

    eventi.sort(key=lambda x: x.get("commence_time", ""))

    for ev in eventi:
        if controllate >= MAX_BTTS_MATCH:
            break
        start_dt = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
        ore_mancanti = (start_dt - ORA_UTC).total_seconds() / 3600.0
        if not (MIN_ORE_PREMATCH <= ore_mancanti <= MAX_ORE_PREMATCH):
            continue

        info, cred = controlla_btts_evento(camp["odds_key"], ev["id"])
        controllate += 1
        if cred:
            crediti_rimasti = cred
        if not info or info["prob_pct"] < MIN_PROB_PCT:
            continue

        orario_it = start_dt.astimezone(FUSO_IT).strftime("%d/%m %H:%M")
        risultati.append({
            "campionato": camp["nome"].upper(),
            "partita": f"{ev['home_team']} - {ev['away_team']}",
            "orario": orario_it,
            **info,
        })

# Ordina dalla probabilità più alta alla più bassa
risultati.sort(key=lambda x: x["prob_pct"], reverse=True)

oggi_str = datetime.now(FUSO_IT).strftime("%d/%m %H:%M")
righe = [
    f"<b>📊 DASHBOARD GOAL (SÌ) — {oggi_str}</b>",
    f"Filtro: probabilità reale ≥ {MIN_PROB_PCT:.0f}% (ordinate per riuscita)",
    "",
]

if not risultati:
    righe.append("Nessuna partita sopra soglia di probabilità tra quelle controllate.")
else:
    for i, item in enumerate(risultati, start=1):
        badge = fascia_probabilita(item["prob_pct"])
        righe.append(
            f"{i}. {badge} — <b>{item['prob_pct']:.1f}%</b>\n"
            f"   [{html.escape(item['campionato'])}] <b>{html.escape(item['partita'])}</b> ({item['orario']})"
        )
        soft_txt = (
            f" | Miglior soft: {item['best_soft'][0]:.2f} ({html.escape(item['best_soft'][1])})"
            if item["best_soft"]
            else ""
        )
        righe.append(f"   Pinnacle: {item['q_pin']:.2f}{soft_txt}")
        righe.append("")

righe.append(f"Partite controllate: {controllate}/{MAX_BTTS_MATCH} | Crediti rimasti: {crediti_rimasti}")
messaggio = "\n".join(righe)
print(messaggio)
invia_telegram(messaggio)
