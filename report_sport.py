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


ODDS_KEY = get_secret("THE_ODDS_API_KEY")
TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_UTC = datetime.now(timezone.utc)

# --- PARAMETRI DASHBOARD ALTA PROBABILITÀ ---
SHARP_BOOKMAKER = "pinnacle"
STORICO_FILE = "storico_giocate.csv"

MIN_PROB_PCT = 55.0          # Soglia ideale per continuità (🟢 >= 60%, 🟡 55-59.9%)
MIN_ORE_PREMATCH = 0.0       # Prende anche gare vicine al fischio d'inizio
MAX_ORE_PREMATCH = 18.0      # Solo partite vicine al calcio d'inizio (quote più affidabili)
MAX_BTTS_MATCH = 5           # Max partite controllate per giro (1 credito/partita)
MIN_CREDITI_STOP = 30        # Paracadute automatico per non esaurire i crediti

CAMPIONATI = [
    {"nome": "Serie A", "odds_key": "soccer_italy_serie_a"},
    {"nome": "Premier League", "odds_key": "soccer_epl"},
    {"nome": "Championship", "odds_key": "soccer_efl_champ"},
    {"nome": "La Liga", "odds_key": "soccer_spain_la_liga"},
    {"nome": "Bundesliga 1", "odds_key": "soccer_germany_bundesliga"},
]


def carica_eventi_gia_controllati(filename=STORICO_FILE):
    """Legge gli event_id già presenti nello storico per non sprecare crediti."""
    esistenti = set()
    if not os.path.isfile(filename):
        return esistenti
    with open(filename, mode="r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ev_id = (row.get("event_id") or "").strip()
            if ev_id:
                esistenti.add(ev_id)
    return esistenti


def salva_storico_calcio(records, filename=STORICO_FILE):
    """Salva tutte le partite controllate in CSV (evita doppi controlli e traccia i risultati)."""
    if not records:
        return

    fieldnames = [
        "event_id",
        "data_controllo",
        "campionato",
        "partita",
        "orario_it",
        "prob_pct",
        "fascia",
        "inviata",
    ]
    esistenti = carica_eventi_gia_controllati(filename)
    file_esiste = os.path.isfile(filename)
    nuove = 0

    with open(filename, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_esiste:
            writer.writeheader()
        for rec in records:
            if rec["event_id"] in esistenti:
                continue
            writer.writerow(rec)
            esistenti.add(rec["event_id"])
            nuove += 1

    print(f"Storico Calcio aggiornato: {nuove} nuove partite salvate in {filename}.")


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
        pr_fair_yes = None

        for bm in data.get("bookmakers", []):
            if bm.get("key", "") != SHARP_BOOKMAKER:
                continue
            for m in bm.get("markets", []):
                if m.get("key") != "btts":
                    continue
                outs = [o for o in m.get("outcomes", []) if o.get("price", 0) > 0]
                if len(outs) != 2:
                    continue

                probs = rimuovi_margine_power([o["price"] for o in outs])
                for o, pr in zip(outs, probs):
                    if o.get("name") == "Yes":
                        pr_fair_yes = pr

        if pr_fair_yes is None:
            return None, cred

        return {"prob_pct": pr_fair_yes * 100.0}, cred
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


# 1. Raccoglie tutti gli eventi gratuiti (/events non consuma crediti)
gia_controllati = carica_eventi_gia_controllati()
candidati = []

for camp in CAMPIONATI:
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

    for ev in eventi:
        ev_id = ev.get("id")
        if not ev_id or ev_id in gia_controllati:
            continue
        start_dt = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
        ore_mancanti = (start_dt - ORA_UTC).total_seconds() / 3600.0
        if not (MIN_ORE_PREMATCH <= ore_mancanti <= MAX_ORE_PREMATCH):
            continue
        candidati.append({
            "event_id": ev_id,
            "campionato": camp["nome"].upper(),
            "odds_key": camp["odds_key"],
            "partita": f"{ev['home_team']} - {ev['away_team']}",
            "start_dt": start_dt,
        })

# 2. Ordina globalmente per orario di inizio (prima le gare più vicine)
candidati.sort(key=lambda x: x["start_dt"])

oggi_iso = datetime.now(FUSO_IT).strftime("%Y-%m-%d %H:%M")
oggi_str = datetime.now(FUSO_IT).strftime("%d/%m %H:%M")
risultati = []
record_csv = []
crediti_rimasti = "?"
controllate = 0

for ev in candidati:
    if controllate >= MAX_BTTS_MATCH:
        break

    info, cred = controlla_btts_evento(ev["odds_key"], ev["event_id"])
    controllate += 1
    if cred:
        crediti_rimasti = cred

    orario_it = ev["start_dt"].astimezone(FUSO_IT).strftime("%d/%m %H:%M")
    if info:
        prob_pct = info["prob_pct"]
        inviata = prob_pct >= MIN_PROB_PCT
        fascia = fascia_probabilita(prob_pct)
        record_csv.append({
            "event_id": ev["event_id"],
            "data_controllo": oggi_iso,
            "campionato": ev["campionato"],
            "partita": ev["partita"],
            "orario_it": orario_it,
            "prob_pct": f"{prob_pct:.1f}",
            "fascia": fascia,
            "inviata": "SI" if inviata else "NO",
        })
        if inviata:
            risultati.append({
                "campionato": ev["campionato"],
                "partita": ev["partita"],
                "orario": orario_it,
                "prob_pct": prob_pct,
            })

    # Paracadute automatico sui crediti residui
    if cred and cred.isdigit() and int(cred) <= MIN_CREDITI_STOP:
        print(f"Soglia di sicurezza crediti raggiunta ({cred} rimasti): stop anticipato.")
        break

# Salva storico su CSV (verrà poi committato dal workflow GitHub)
salva_storico_calcio(record_csv)

# Ordina i pronostici inviati dalla probabilità più alta alla più bassa
risultati.sort(key=lambda x: x["prob_pct"], reverse=True)

righe = [
    f"<b>📊 PRONOSTICI GOAL (SÌ) — {oggi_str}</b>",
    f"Filtro: probabilità reale ≥ {MIN_PROB_PCT:.0f}%",
    "",
]

if not risultati:
    righe.append("Nessuna partita sopra soglia tra quelle controllate.")
else:
    for i, item in enumerate(risultati, start=1):
        badge = fascia_probabilita(item["prob_pct"])
        righe.append(
            f"{i}. {badge} — <b>{item['prob_pct']:.1f}%</b>\n"
            f"   [{html.escape(item['campionato'])}] <b>{html.escape(item['partita'])}</b> ({item['orario']})\n"
            f"   Pronostico: <b>Entrambe segnano: SÌ</b>"
        )
        righe.append("")

righe.append(f"Partite controllate: {controllate}/{MAX_BTTS_MATCH} | Crediti rimasti: {crediti_rimasti}")
messaggio = "\n".join(righe)
print(messaggio)
invia_telegram(messaggio)
