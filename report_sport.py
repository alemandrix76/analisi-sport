import csv
import html
import json
import math
import os
import requests
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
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
APISPORTS_KEY = os.getenv("APISPORTS_KEY", "").strip()
TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_UTC = datetime.now(timezone.utc)
CSV_FILE = "storico_giocate.csv"
SNAPSHOT_FILE = "snapshot_pinnacle.json"

# --- PARAMETRI MOTORE +EV ---
USE_API_FOOTBALL = False     # Metti True solo se hai un piano API-Football a pagamento
MIN_QUOTA = 1.40
MAX_QUOTA = 3.50
BOOKMAKER_WHITELIST = ["william hill", "888sport", "codere", "marathon", "unibet", "betsson", "betclic"]
MIN_EV = 0.02
MAX_EV = 0.15
QUASI_EV_MIN = 0.00          # Fascia "Quasi +EV": da 0% a MIN_EV (2%)
KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 5.0
BANKROLL_EURO = 100.0
SHARP_BOOKMAKER = "pinnacle"
DROPPING_ODDS_PCT = 5.0
FAVORITA_TRAPPOLA_QUOTA = 1.90
MIN_ORE_PREMATCH = 0.33      # ~20 minuti minimi prima del calcio d'inizio
MAX_ORE_PREMATCH = 48.0      # massimo 48 ore prima
MAX_ESPOSIZIONE_GIORNO = 20.0
MAX_ALERT_PER_LEGA = 3       # massimo alert per singolo campionato nel Radar Emergenze
MAX_BTTS_RADAR = 3           # max partite su cui chiedere BTTS (1 credito/partita)

CAMPIONATI = [
    {"nome": "Premier League", "odds_key": "soccer_epl", "api_football_id": 39, "lang": "en"},
    {"nome": "Championship", "odds_key": "soccer_efl_champ", "api_football_id": 40, "lang": "en"},
    {"nome": "Serie A", "odds_key": "soccer_italy_serie_a", "api_football_id": 135, "lang": "it"},
    {"nome": "Serie B", "odds_key": "soccer_italy_serie_b", "api_football_id": 136, "lang": "it"},
    {"nome": "Bundesliga 1", "odds_key": "soccer_germany_bundesliga", "api_football_id": 78, "lang": "en"},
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
    "stato",          # PENDING / WIN / LOSS / HALF_WIN / HALF_LOSS / VOID
    "profitto_pct",
    "clv_pct",
]

KEYWORDS_RISCHIO_EN = [
    "injury", "injured", "injury crisis", "ruled out", "suspended",
    "missing", "doubt", "out for", "sidelined", "blow", "benched",
]
KEYWORDS_RISCHIO_IT = [
    "infortun", "squalificat", "assent", "indisponibil", "emergenz",
    "forfait", "rischi", "dubbio", "fuori", "ko ", "fermat",
]


def traduci_in_italiano(testo):
    if not testo:
        return testo
    try:
        r = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": "it", "dt": "t", "q": testo},
            timeout=6,
        )
        if r.status_code == 200:
            data = r.json()
            tradotto = "".join(parte[0] for parte in data[0] if parte and parte[0])
            if tradotto.strip():
                return tradotto.strip()
    except Exception:
        pass
    return testo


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


def carica_snapshot():
    if not os.path.exists(SNAPSHOT_FILE):
        return {}
    try:
        with open(SNAPSHOT_FILE, mode="r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def salva_snapshot(snap):
    try:
        with open(SNAPSHOT_FILE, mode="w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[Snapshot] Errore salvataggio: {e}")


def rimuovi_margine_power(prices):
    raw = [1.0 / p for p in prices]
    inv_sum = sum(raw)
    if inv_sum <= 1.0 or any(p <= 1.0 for p in prices):
        return [r / inv_sum for r in raw]
    lo, hi = 1.0, 20.0
    for _ in range(50):
        mid = (lo + hi) / 2.0
        s = sum(r ** mid for r in raw)
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2.0
    probs = [r ** k for r in raw]
    total = sum(probs)
    return [pr / total for pr in probs]


def calcola_fair_probs_pinnacle(bookmakers):
    fair = {}
    for bm in bookmakers:
        if bm.get("key") != SHARP_BOOKMAKER:
            continue
        for m in bm.get("markets", []):
            mkey = m.get("key")
            if mkey == "h2h":
                outcomes = [o for o in m.get("outcomes", []) if o.get("price", 0) > 0]
                if len(outcomes) in (2, 3):
                    probs = rimuovi_margine_power([o["price"] for o in outcomes])
                    tipo = "1X2" if len(outcomes) == 3 else "ML"
                    for o, pr in zip(outcomes, probs):
                        fair[o["name"]] = (pr, tipo)
            elif mkey == "totals":
                by_point = {}
                for o in m.get("outcomes", []):
                    pt = o.get("point")
                    price = o.get("price", 0)
                    if pt is not None and price > 0:
                        by_point.setdefault(float(pt), []).append(o)
                for pt, outs in by_point.items():
                    if len(outs) == 2:
                        probs = rimuovi_margine_power([o["price"] for o in outs])
                        for o, pr in zip(outs, probs):
                            label = f"{o['name']} {pt:g}"
                            fair[label] = (pr, "U/O")
        break
    return fair if fair else None


def estrai_quote_pinnacle_radar(bookmakers, home, away):
    """Restituisce testo con 1X2 e U/O 2.5 (Pinnacle + Soglia +EV) e mappa quote raw 1X2."""
    righe_out = []
    q_raw_1x2 = {}
    for bm in bookmakers:
        if bm.get("key") != SHARP_BOOKMAKER:
            continue
        for m in bm.get("markets", []):
            if m.get("key") == "h2h":
                outcomes = [o for o in m.get("outcomes", []) if o.get("price", 0) > 0]
                if len(outcomes) == 3:
                    probs = rimuovi_margine_power([o["price"] for o in outcomes])
                    mappa = {o["name"]: (o["price"], pr) for o, pr in zip(outcomes, probs)}
                    parts_pin, parts_min = [], []
                    for label, key in (("1", home), ("X", "Draw"), ("2", away)):
                        if key in mappa:
                            q_pin, pr_fair = mappa[key]
                            q_raw_1x2[label] = q_pin
                            q_min = (1.0 / pr_fair) * (1.0 + MIN_EV)
                            parts_pin.append(f"{label} {q_pin:.2f}")
                            parts_min.append(f"{label} ≥{q_min:.2f}")
                    if parts_pin:
                        righe_out.append(f"Pinnacle: {' | '.join(parts_pin)}")
                        righe_out.append(f"🎯 Soglia 1X2: {' | '.join(parts_min)}")
            elif m.get("key") == "totals":
                outs_25 = [
                    o for o in m.get("outcomes", [])
                    if o.get("point") is not None and abs(float(o["point"]) - 2.5) < 1e-6 and o.get("price", 0) > 0
                ]
                if len(outs_25) == 2:
                    probs = rimuovi_margine_power([o["price"] for o in outs_25])
                    mappa = {o["name"]: (o["price"], pr) for o, pr in zip(outs_25, probs)}
                    parts_pin, parts_min = [], []
                    for label, key in (("O2.5", "Over"), ("U2.5", "Under")):
                        if key in mappa:
                            q_pin, pr_fair = mappa[key]
                            q_min = (1.0 / pr_fair) * (1.0 + MIN_EV)
                            parts_pin.append(f"{label} {q_pin:.2f}")
                            parts_min.append(f"{label} ≥{q_min:.2f}")
                    if parts_pin:
                        righe_out.append(f"U/O 2.5: {' | '.join(parts_pin)}  (🎯 {' | '.join(parts_min)})")
        break
    if not righe_out:
        return ["Pinnacle: n/d"], q_raw_1x2
    return righe_out, q_raw_1x2


def estrai_btts_pinnacle(odds_key, event_id):
    """Chiama l'endpoint /events/{id}/odds per il solo mercato btts (1 credito)."""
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
        if r.status_code != 200:
            return None, r.headers.get("x-requests-remaining")
        cred = r.headers.get("x-requests-remaining")
        data = r.json()
        for bm in data.get("bookmakers", []):
            if bm.get("key") != SHARP_BOOKMAKER:
                continue
            for m in bm.get("markets", []):
                if m.get("key") == "btts":
                    outs = [o for o in m.get("outcomes", []) if o.get("price", 0) > 0]
                    if len(outs) == 2:
                        probs = rimuovi_margine_power([o["price"] for o in outs])
                        mappa = {o["name"]: (o["price"], pr) for o, pr in zip(outs, probs)}
                        if "Yes" in mappa:
                            q_yes, pr_yes = mappa["Yes"]
                            q_min = (1.0 / pr_yes) * (1.0 + MIN_EV)
                            return f"Goal (Sì): {q_yes:.2f} (🎯 ≥{q_min:.2f})", cred
        return None, cred
    except Exception:
        return None, None


def estrai_quote_pinnacle_flat(bookmakers):
    """Mappa compatta {esito: quota} per snapshot Dropping Odds globale."""
    flat = {}
    for bm in bookmakers:
        if bm.get("key") != SHARP_BOOKMAKER:
            continue
        for m in bm.get("markets", []):
            if m.get("key") == "h2h":
                for o in m.get("outcomes", []):
                    if o.get("price", 0) > 0:
                        flat[o["name"]] = float(o["price"])
            elif m.get("key") == "totals":
                for o in m.get("outcomes", []):
                    pt = o.get("point")
                    if pt is not None and abs(float(pt) - 2.5) < 1e-6 and o.get("price", 0) > 0:
                        flat[f"{o['name']} 2.5"] = float(o["price"])
        break
    return flat


def estrai_migliori_soft(bookmakers, fair_probs):
    best = {}
    for bm in bookmakers:
        if bm.get("key") == SHARP_BOOKMAKER:
            continue
        bm_name = bm.get("title", "")
        if not any(b in bm_name.lower() for b in BOOKMAKER_WHITELIST):
            continue
        for m in bm.get("markets", []):
            mkey = m.get("key")
            if mkey == "h2h":
                for o in m.get("outcomes", []):
                    n, p = o["name"], o.get("price", 0)
                    if n in fair_probs and (n not in best or p > best[n][0]):
                        best[n] = (p, bm_name)
            elif mkey == "totals":
                for o in m.get("outcomes", []):
                    pt = o.get("point")
                    p = o.get("price", 0)
                    if pt is None or p <= 0:
                        continue
                    label = f"{o['name']} {float(pt):g}"
                    if label in fair_probs and (label not in best or p > best[label][0]):
                        best[label] = (p, bm_name)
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
            home, away = r["home_team"], r["away_team"]
            if home not in scores_map or away not in scores_map:
                continue

            sh, sa = scores_map[home], scores_map[away]
            quota, stake = float(r["quota"]), float(r["stake_pct"])
            esito, tipo = r["esito"], r.get("tipo", "")

            if tipo == "U/O" or esito.startswith("Over ") or esito.startswith("Under "):
                try:
                    direzione, linea_str = esito.split(" ", 1)
                    linea = float(linea_str)
                except ValueError:
                    continue
                totale = sh + sa
                if totale == linea:
                    r["stato"] = "VOID"
                    r["profitto_pct"] = "0.0000"
                elif (direzione == "Over" and totale > linea) or (direzione == "Under" and totale < linea):
                    r["stato"] = "WIN"
                    r["profitto_pct"] = f"{stake * (quota - 1.0):.4f}"
                else:
                    r["stato"] = "LOSS"
                    r["profitto_pct"] = f"{-stake:.4f}"
            else:
                vincitore = home if sh > sa else (away if sa > sh else "Draw")
                if esito == vincitore:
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
    chiuse = [r for r in storico if r.get("stato") in ("WIN", "LOSS", "HALF_WIN", "HALF_LOSS")]
    if not chiuse:
        return None
    vinte = sum(1 for r in chiuse if r["stato"] in ("WIN", "HALF_WIN"))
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


def segmenta_statistiche(storico, campo):
    gruppi = {}
    for r in storico:
        if r.get("stato") not in ("WIN", "LOSS", "HALF_WIN", "HALF_LOSS"):
            continue
        k = r.get(campo) or "ALTRO"
        d = gruppi.setdefault(k, {"n": 0, "stake": 0.0, "prof": 0.0, "clv": []})
        d["n"] += 1
        d["stake"] += float(r.get("stake_pct") or 0)
        d["prof"] += float(r.get("profitto_pct") or 0)
        if r.get("clv_pct") not in ("", None):
            try:
                d["clv"].append(float(r["clv_pct"]))
            except ValueError:
                pass
    return gruppi


def cerca_news_partita(squadra_casa, squadra_ospite, lang="en", max_news=3):
    if lang == "it":
        query_raw = f'"{squadra_casa}" "{squadra_ospite}" (infortunio OR infortunati OR squalificato OR assenti OR indisponibili OR formazione) when:1d'
        locale = "hl=it&gl=IT&ceid=IT:it"
    else:
        query_raw = f'"{squadra_casa}" "{squadra_ospite}" (injury OR injured OR ruled out OR suspended OR missing OR crisis OR lineup) when:1d'
        locale = "hl=en-GB&gl=GB&ceid=GB:en"

    query = urllib.parse.quote(query_raw)
    url = f"https://news.google.com/rss/search?q={query}&{locale}"
    try:
        r = requests.get(url, timeout=8)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content)
        risultati = []
        for item in root.findall("./channel/item")[:max_news]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if title:
                risultati.append((title, link))
        return risultati
    except Exception:
        return []


def titolo_critico(titolo, lang="en"):
    t = titolo.lower()
    keywords = KEYWORDS_RISCHIO_IT if lang == "it" else KEYWORDS_RISCHIO_EN
    return any(k in t for k in keywords)


def verifica_trappola_favorita(titolo_orig, casa, trasferta, q_raw_1x2):
    """Rileva se la squadra favorita (quota < 1.90) è citata nella news critica."""
    t_low = titolo_orig.lower()
    q1 = q_raw_1x2.get("1")
    q2 = q_raw_1x2.get("2")
    casa_key = casa.lower().split()[0]
    trasf_key = trasferta.lower().split()[0]
    if q1 and q1 < FAVORITA_TRAPPOLA_QUOTA and (casa.lower() in t_low or casa_key in t_low):
        return f"⚠️ RISCHIO TRAPPOLA: favorita {casa} ({q1:.2f}) in emergenza!"
    if q2 and q2 < FAVORITA_TRAPPOLA_QUOTA and (trasferta.lower() in t_low or trasf_key in t_low):
        return f"⚠️ RISCHIO TRAPPOLA: favorita {trasferta} ({q2:.2f}) in emergenza!"
    return None


def calcola_pronostico_sincronizzato(ev_pct, drop_pct, news_items, squadra_target, lang="en"):
    score = 0
    note = []
    if ev_pct >= 6.0:
        score += 50
    elif ev_pct >= 3.5:
        score += 40
    elif ev_pct >= 2.0:
        score += 25
    else:
        return None

    if drop_pct >= 5.0:
        score += 25
        note.append(f"Sharp in forte calo (-{drop_pct:.1f}%)")
    elif drop_pct >= 2.0:
        score += 15
        note.append(f"Leggero calo quota (-{drop_pct:.1f}%)")
    elif drop_pct < -2.0:
        score -= 15
        note.append(f"ATTENZIONE: quota in salita (+{abs(drop_pct):.1f}%)")

    rischio_news = any(
        titolo_critico(titolo, lang) and squadra_target.lower() in titolo.lower()
        for titolo, _ in news_items
    )
    if rischio_news:
        score -= 20
        note.append("ALLERTA NEWS: possibile assenza chiave")
    elif not news_items:
        score += 15
        note.append("Nessuna news critica (24h)")
    else:
        score += 25
        note.append("News favorevoli o neutre")

    score = max(0, min(100, score))
    if score >= 75:
        semaforo, verdetto = "🟢 VERDE", "CONFERMATO"
    elif score >= 55:
        semaforo, verdetto = "🟡 GIALLO", "CAUTELA (stake ridotto)"
    else:
        semaforo, verdetto = "🔴 ROSSO", "SALTARE"

    return {
        "score": score,
        "semaforo": semaforo,
        "verdetto": verdetto,
        "note": note,
        "news": [traduci_in_italiano(t) if lang != "it" else t for t, _ in news_items[:2]],
    }


def invia_telegram_html(righe_html):
    blocchi = []
    corrente = ""
    for riga in righe_html:
        aggiunta = riga + "\n"
        if len(corrente) + len(aggiunta) > 3800 and corrente:
            blocchi.append(corrente.rstrip())
            corrente = aggiunta
        else:
            corrente += aggiunta
    if corrente.strip():
        blocchi.append(corrente.rstrip())

    for b in blocchi:
        tg_resp = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={
                "chat_id": TG_CHAT_ID,
                "text": b,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
        print("Invio Telegram:", "OK" if tg_resp.status_code == 200 else tg_resp.text)


storico = carica_storico()
chiavi_esistenti = {(r["event_id"], r["esito"]): r for r in storico}
vecchio_snap = carica_snapshot()
nuovo_snap = {}

crediti_rimasti = "?"
nuove_salvate = 0
giocate_ev = []
quasi_ev = []
emergenze_radar = []
dropping_globali = []
partite_analizzate = 0
partite_con_pinnacle = 0

chiuse_ora, cred_scores = aggiorna_risultati(storico)
if cred_scores != "?":
    crediti_rimasti = cred_scores

for camp in CAMPIONATI:
    lang = camp.get("lang", "en")
    alert_questa_lega = 0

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

        # --- PUNTO 1: SNAPSHOT & DROPPING ODDS SU TUTTE LE PARTITE ---
        quote_flat = estrai_quote_pinnacle_flat(p["bookmakers"])
        if quote_flat:
            prev_flat = vecchio_snap.get(event_id, {}).get("quote", {})
            for esito_k, q_now in quote_flat.items():
                q_prev = prev_flat.get(esito_k)
                if q_prev and q_prev > 1.0 and q_now > 1.0:
                    drop_pct = ((q_prev - q_now) / q_prev) * 100.0
                    if drop_pct >= DROPPING_ODDS_PCT:
                        dropping_globali.append((
                            drop_pct,
                            f"[{camp['nome'].upper()}] {casa} - {trasferta} ({orario_it}) | {esito_k}: {q_prev:.2f} → {q_now:.2f} (-{drop_pct:.1f}%)"
                        ))
            nuovo_snap[event_id] = {
                "commence_time": p["commence_time"],
                "quote": quote_flat,
            }

        for esito, (prob_reale, _) in fair_probs.items():
            key = (event_id, esito)
            if key in chiavi_esistenti and chiavi_esistenti[key].get("stato") == "PENDING":
                cf = 1.0 / prob_reale
                chiavi_esistenti[key]["closing_fair"] = f"{cf:.4f}"
                q_orig = float(chiavi_esistenti[key]["quota"])
                chiavi_esistenti[key]["clv_pct"] = f"{((q_orig / cf) - 1.0) * 100.0:.2f}"

        ore_mancanti = (start_dt - ORA_UTC).total_seconds() / 3600.0
        if not (MIN_ORE_PREMATCH <= ore_mancanti <= MAX_ORE_PREMATCH):
            continue

        # --- RADAR EMERGENZE (U/O 2.5 + RISCHIO TRAPPOLA + BTTS SÌ) ---
        if alert_questa_lega < MAX_ALERT_PER_LEGA:
            news_match = cerca_news_partita(casa, trasferta, lang=lang, max_news=3)
            critiche = [(t, l) for t, l in news_match if titolo_critico(t, lang)]
            if critiche:
                titolo_orig, link_art = critiche[0]
                titolo_it = traduci_in_italiano(titolo_orig) if lang != "it" else titolo_orig
                righe_pin, q_raw_1x2 = estrai_quote_pinnacle_radar(p["bookmakers"], casa, trasferta)
                if len(emergenze_radar) < MAX_BTTS_RADAR:
                    btts_txt, cred_btts = estrai_btts_pinnacle(camp["odds_key"], event_id)
                    if cred_btts:
                        crediti_rimasti = cred_btts
                    if btts_txt:
                        righe_pin.append(btts_txt)
                trappola = verifica_trappola_favorita(titolo_orig, casa, trasferta, q_raw_1x2)
                emergenze_radar.append({
                    "campionato": camp["nome"].upper(),
                    "partita": f"{casa} - {trasferta}",
                    "orario": orario_it,
                    "righe_pin": righe_pin,
                    "trappola": trappola,
                    "titolo": titolo_it,
                    "link": link_art,
                })
                alert_questa_lega += 1

        best_soft = estrai_migliori_soft(p["bookmakers"], fair_probs)
        for esito, (quota_soft, bm_name) in best_soft.items():
            if not (MIN_QUOTA <= quota_soft <= MAX_QUOTA):
                continue
            prob_reale, tipo_mercato = fair_probs[esito]
            quota_fair = 1.0 / prob_reale
            ev = (prob_reale * quota_soft) - 1.0

            if MIN_EV <= ev <= MAX_EV:
                stake = calcola_quarter_kelly(prob_reale, quota_soft)
                giocate_ev.append({
                    "campionato": camp["nome"].upper(),
                    "lang": lang,
                    "partita": f"{casa} - {trasferta}",
                    "orario": orario_it,
                    "tipo": tipo_mercato,
                    "esito": esito,
                    "quota": quota_soft,
                    "bm": bm_name,
                    "fair": quota_fair,
                    "ev": ev * 100.0,
                    "stake": stake,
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
            # --- PUNTO 4: FASCIA QUASI +EV (0% -> +2%, NON salvata nel CSV) ---
            elif QUASI_EV_MIN <= ev < MIN_EV:
                quasi_ev.append({
                    "campionato": camp["nome"].upper(),
                    "partita": f"{casa} - {trasferta}",
                    "orario": orario_it,
                    "tipo": tipo_mercato,
                    "esito": esito,
                    "quota": quota_soft,
                    "bm": bm_name,
                    "fair": quota_fair,
                    "ev": ev * 100.0,
                })

salva_storico(storico)
salva_snapshot(nuovo_snap)

giocate_ev.sort(key=lambda x: x["ev"], reverse=True)
partite_viste = set()
uniche = []
for g in giocate_ev:
    if g["partita"] not in partite_viste:
        partite_viste.add(g["partita"])
        uniche.append(g)

esposizione = 0.0
giocate_filtrate = []
for g in uniche:
    if esposizione + g["stake"] <= MAX_ESPOSIZIONE_GIORNO:
        giocate_filtrate.append(g)
        esposizione += g["stake"]
giocate_ev = giocate_filtrate

for g in giocate_ev[:10]:
    drop_pct = 0.0
    for r_st in storico:
        if r_st.get("partita") == g["partita"] and r_st.get("esito") == g["esito"]:
            try:
                fi = float(r_st.get("fair_iniziale") or 0)
                cf = float(r_st.get("closing_fair") or 0)
                if fi > 1.0 and cf > 1.0:
                    drop_pct = ((fi - cf) / fi) * 100.0
            except ValueError:
                pass
            break
    casa_nome, trasf_nome = g["partita"].split(" - ", 1)
    squadra_target = trasf_nome if trasf_nome.lower() in g["esito"].lower() else casa_nome
    news_items = cerca_news_partita(casa_nome, trasf_nome, lang=g["lang"], max_news=2)
    g["sync"] = calcola_pronostico_sincronizzato(g["ev"], drop_pct, news_items, squadra_target, lang=g["lang"])

oggi_str = datetime.now(FUSO_IT).strftime("%d/%m/%Y")
righe = [f"<b>REPORT +EV {oggi_str}</b>"]
righe.append(f"Gare analizzate: {partite_analizzate} (con Pinnacle: {partite_con_pinnacle})")
righe.append(f"Archivio CSV: +{nuove_salvate} nuove | {chiuse_ora} chiuse oggi")
righe.append("")

if not giocate_ev:
    righe.append("Nessuna giocata con valore (+EV ≥2%) trovata oggi.")
else:
    righe.append(f"<b>PRONOSTICI SINCRONIZZATI ({len(giocate_ev)}):</b>")
    for g in giocate_ev[:10]:
        s = g.get("sync") or {"semaforo": "⚪", "score": 0, "verdetto": "-", "note": [], "news": []}
        righe.append("")
        righe.append(f"{s['semaforo']} ({s['score']}/100) — {html.escape(s['verdetto'])}")
        righe.append(f"[{html.escape(g['campionato'])}] {html.escape(g['partita'])} ({g['orario']})")
        righe.append(f"{html.escape(g['tipo'])} | {html.escape(g['esito'])} @ {g['quota']:.2f} ({html.escape(g['bm'])})")
        righe.append(f"Fair: {g['fair']:.2f} | EV: +{g['ev']:.1f}% | Stake: {g['stake']:.2f}% ({g['stake'] * BANKROLL_EURO / 100.0:.2f} €)")
        for n in s["note"]:
            righe.append(f"• {html.escape(n)}")
        for t in s["news"]:
            righe.append(f"📰 {html.escape(t)}")

# --- BOX QUASI +EV ---
if quasi_ev:
    quasi_ev.sort(key=lambda x: x["ev"], reverse=True)
    righe.append("")
    righe.append(f"👀 <b>FASCIA QUASI +EV (0% → +2%, extra CSV):</b>")
    for q in quasi_ev[:5]:
        righe.append(
            f"• [{html.escape(q['campionato'])}] {html.escape(q['partita'])} ({q['orario']}) | "
            f"{html.escape(q['esito'])} @ {q['quota']:.2f} ({html.escape(q['bm'])}) | "
            f"Fair {q['fair']:.2f} | EV +{q['ev']:.1f}%"
        )

# --- RADAR EMERGENZE ---
righe.append("")
if not emergenze_radar:
    righe.append("🚨 <b>RADAR EMERGENZE:</b> nessuna notizia critica (24h).")
else:
    righe.append(f"🚨 <b>RADAR EMERGENZE PRE-MATCH ({len(emergenze_radar)}):</b>")
    for em in emergenze_radar:
        righe.append("")
        righe.append(f"• <b>[{html.escape(em['campionato'])}] {html.escape(em['partita'])}</b> ({em['orario']})")
        if em["trappola"]:
            righe.append(f"  <b>{html.escape(em['trappola'])}</b>")
        for rp in em["righe_pin"]:
            righe.append(f"  {html.escape(rp)}")
        righe.append(f"  📰 {html.escape(em['titolo'])}")
        if em["link"]:
            safe_url = html.escape(em["link"], quote=True)
            righe.append(f'  🔗 <a href="{safe_url}">Leggi articolo</a>')

# --- DROPPING ODDS GLOBALE ---
if dropping_globali:
    dropping_globali.sort(key=lambda x: x[0], reverse=True)
    righe.append("")
    righe.append(f"📉 <b>DROPPING ODDS GLOBALI (&gt;={DROPPING_ODDS_PCT:g}%):</b>")
    for _, txt in dropping_globali[:8]:
        righe.append(f"• {html.escape(txt)}")

stats = calcola_statistiche(storico)
pending_tot = sum(1 for r in storico if r.get("stato") == "PENDING")
righe.append("")
righe.append("<b>STATISTICHE STORICO:</b>")
if not stats:
    righe.append(f"In attesa risultati ({pending_tot} giocate aperte).")
else:
    clv_txt = f"{stats['clv_medio']:+.2f}%" if stats["clv_medio"] is not None else "n/d"
    righe.append(f"Chiuse: {stats['chiuse']} ({stats['vinte']}V / {stats['perse']}P) | Win: {stats['win_rate']:.1f}%")
    righe.append(f"Profitto: {stats['profitto']:+.2f}% bankroll | ROI: {stats['roi']:+.1f}%")
    righe.append(f"CLV medio: {clv_txt} | Aperte: {pending_tot}")

    for titolo, campo in (("PER CAMPIONATO:", "campionato"), ("PER MERCATO:", "tipo")):
        seg = segmenta_statistiche(storico, campo)
        if seg:
            righe.append("")
            righe.append(f"<b>{titolo}</b>")
            for k, d in sorted(seg.items()):
                roi_k = (d["prof"] / d["stake"] * 100.0) if d["stake"] > 0 else 0.0
                clv_k = f"{sum(d['clv'])/len(d['clv']):+.2f}%" if d["clv"] else "n/d"
                righe.append(f"- {html.escape(k)}: {d['n']} chiusi | ROI: {roi_k:+.1f}% | CLV: {clv_k}")

righe.append("")
righe.append(f"Crediti: {crediti_rimasti}")
try:
    if int(crediti_rimasti) < 100:
        righe.append("⚠️ ATTENZIONE: crediti API quasi esauriti (&lt; 100)!")
except (ValueError, TypeError):
    pass

print("\n".join(righe))
invia_telegram_html(righe)
