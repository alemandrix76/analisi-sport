import csv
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
APISPORTS_KEY = get_secret("APISPORTS_KEY")
TG_TOKEN = get_secret("TELEGRAM_TOKEN")
TG_CHAT_ID = get_secret("TELEGRAM_CHAT_ID")

FUSO_IT = ZoneInfo("Europe/Rome")
ORA_UTC = datetime.now(timezone.utc)
CSV_FILE = "storico_giocate.csv"

# --- PARAMETRI MOTORE +EV ---
MIN_QUOTA = 1.40
MAX_QUOTA = 3.50
BOOKMAKER_WHITELIST = ["william hill", "888sport", "codere", "marathon", "unibet", "betsson", "betclic"]
MIN_EV = 0.02
MAX_EV = 0.15
KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 5.0 
BANKROLL_EURO = 100.0
SHARP_BOOKMAKER = "pinnacle"
DROPPING_ODDS_PCT = 5.0  
MIN_ORE_PREMATCH = 0.33      # ~20 minuti minimi prima del calcio d'inizio
MAX_ORE_PREMATCH = 48.0      # massimo 48 ore prima
MAX_ESPOSIZIONE_GIORNO = 20.0  # massimo 20% del bankroll al giorno (20 € su 100 €)

CAMPIONATI = [
    {"nome": "Serie A", "odds_key": "soccer_italy_serie_a", "api_football_id": 135},
    {"nome": "Premier League", "odds_key": "soccer_epl", "api_football_id": 39},
    {"nome": "Champions League", "odds_key": "soccer_uefa_champs_league", "api_football_id": 2},
    {"nome": "NBA", "odds_key": "basketball_nba", "api_football_id": None},
    {"nome": "EuroLega", "odds_key": "basketball_euroleague", "api_football_id": None},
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
    """Restituisce classifica e statistiche casa/trasferta per calcolo Poisson."""
    if not league_id:
        return {}, 1.35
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
            print(f"[API-Football] league={league_id} status={r.status_code} errors={payload.get('errors')}")
            return {}, 1.35
        data = payload.get("response", [])
        if not data:
            return {}, 1.35
        tabella = data[0]["league"]["standings"][0]
        mappa = {}
        tot_gol = 0
        tot_gare = 0
        for row in tabella:
            home = row.get("home") or {}
            away = row.get("away") or {}
            h_g = max(home.get("played") or 0, 1)
            a_g = max(away.get("played") or 0, 1)
            h_gf = (home.get("goals") or {}).get("for") or 0
            h_ga = (home.get("goals") or {}).get("against") or 0
            a_gf = (away.get("goals") or {}).get("for") or 0
            a_ga = (away.get("goals") or {}).get("against") or 0
            tot_gol += h_gf + a_gf
            tot_gare += (home.get("played") or 0) + (away.get("played") or 0)
            mappa[row["team"]["name"].lower()] = {
                "id": row["team"]["id"],
                "rank": row["rank"],
                "pts": row["points"],
                "form": row.get("form") or "-",
                "home_gf_pg": h_gf / h_g,
                "home_ga_pg": h_ga / h_g,
                "away_gf_pg": a_gf / a_g,
                "away_ga_pg": a_ga / a_g,
            }
        media_lega = (tot_gol / tot_gare) if tot_gare > 0 else 1.35
        return mappa, media_lega
    except Exception:
        return {}, 1.35


def trova_stats(nome_team, mappa):
    t = nome_team.lower()
    if t in mappa:
        return mappa[t]
    for k, v in mappa.items():
        if k in t or t in k:
            return v
    return None


def stima_poisson(st_c, st_t, media_lega):
    """Calcola gol attesi (home, away) e probabilità Over 2.5 con distribuzione di Poisson."""
    if not st_c or not st_t or media_lega <= 0:
        return None
    att_c = st_c["home_gf_pg"] / media_lega
    dif_t = st_t["away_ga_pg"] / media_lega
    att_t = st_t["away_gf_pg"] / media_lega
    dif_c = st_c["home_ga_pg"] / media_lega

    lam_c = max(0.2, min(4.0, att_c * dif_t * media_lega))
    lam_t = max(0.2, min(4.0, att_t * dif_c * media_lega))

    def p_poiss(k, lam):
        return (lam ** k) * math.exp(-lam) / math.factorial(k)

    p_under_25 = 0.0
    for gh in range(3):
        for ga in range(3 - gh):
            p_under_25 += p_poiss(gh, lam_c) * p_poiss(ga, lam_t)
    p_over_25 = max(0.0, min(100.0, (1.0 - p_under_25) * 100.0))
    return lam_c, lam_t, p_over_25


def conta_infortuni_calcio(league_id, team_id):
    """Conta le assenze recenti per una squadra (chiamato solo per gare approvate +EV)."""
    if not league_id or not team_id:
        return None
    oggi = datetime.now(FUSO_IT)
    stagione = oggi.year if oggi.month >= 7 else oggi.year - 1
    try:
        r = requests.get(
            "https://v3.football.api-sports.io/injuries",
            headers={"x-apisports-key": APISPORTS_KEY},
            params={"league": league_id, "season": stagione, "team": team_id},
            timeout=10,
        )
        payload = r.json()
        if r.status_code != 200 or payload.get("errors"):
            return None
        resp = payload.get("response", [])
        if not resp:
            return 0
        soglia = (oggi - timedelta(days=10)).strftime("%Y-%m-%d")
        giocatori = set()
        for item in resp:
            data_fix = (item.get("fixture") or {}).get("date", "")[:10]
            if data_fix >= soglia:
                nome = (item.get("player") or {}).get("name")
                if nome:
                    giocatori.add(nome)
        return len(giocatori)
    except Exception:
        return None


def rimuovi_margine_power(prices):
    """Rimuove il margine del bookmaker con il metodo Power (bisezione)."""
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
            elif mkey == "spreads":
                by_abs = {}
                for o in m.get("outcomes", []):
                    pt = o.get("point")
                    price = o.get("price", 0)
                    if pt is not None and price > 0:
                        by_abs.setdefault(round(abs(float(pt)), 2), []).append(o)
                for _, outs in by_abs.items():
                    if len(outs) == 2:
                        probs = rimuovi_margine_power([o["price"] for o in outs])
                        for o, pr in zip(outs, probs):
                            pt = float(o["point"])
                            label = f"{o['name']} {pt:+g}"
                            fair[label] = (pr, "AH")
        break
    return fair if fair else None


def estrai_migliori_soft(bookmakers, fair_probs):
    """Estrae la migliore quota disponibile tra i bookmaker in whitelist per h2h, totals e spreads."""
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
            elif mkey == "spreads":
                for o in m.get("outcomes", []):
                    pt = o.get("point")
                    p = o.get("price", 0)
                    if pt is None or p <= 0:
                        continue
                    label = f"{o['name']} {float(pt):+g}"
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
            home = r["home_team"]
            away = r["away_team"]
            if home not in scores_map or away not in scores_map:
                continue

            sh, sa = scores_map[home], scores_map[away]
            quota = float(r["quota"])
            stake = float(r["stake_pct"])
            esito = r["esito"]
            tipo = r.get("tipo", "")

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
            elif tipo == "AH":
                try:
                    team_name, linea_str = esito.rsplit(" ", 1)
                    linea = float(linea_str)
                except ValueError:
                    continue
                if team_name == home:
                    diff = round((sh + linea) - sa, 2)
                elif team_name == away:
                    diff = round((sa + linea) - sh, 2)
                else:
                    continue

                if diff >= 0.5:
                    r["stato"] = "WIN"
                    r["profitto_pct"] = f"{stake * (quota - 1.0):.4f}"
                elif diff == 0.25:
                    r["stato"] = "HALF_WIN"
                    r["profitto_pct"] = f"{0.5 * stake * (quota - 1.0):.4f}"
                elif diff == 0.0:
                    r["stato"] = "VOID"
                    r["profitto_pct"] = "0.0000"
                elif diff == -0.25:
                    r["stato"] = "HALF_LOSS"
                    r["profitto_pct"] = f"{-0.5 * stake:.4f}"
                else:
                    r["stato"] = "LOSS"
                    r["profitto_pct"] = f"{-stake:.4f}"
            else:
                if sh > sa:
                    vincitore = home
                elif sa > sh:
                    vincitore = away
                else:
                    vincitore = "Draw"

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


KEYWORDS_RISCHIO = ["injury", "injured", "out", "ruled out", "suspended", "miss", "doubt", "benched"]


def cerca_news_partita(squadra_casa, squadra_ospite, max_news=2):
    query = urllib.parse.quote(f'"{squadra_casa}" "{squadra_ospite}" (injury OR lineup OR suspended OR out) when:1d')
    url = f"https://news.google.com/rss/search?q={query}&hl=en-GB&gl=GB&ceid=GB:en"
    try:
        r = requests.get(url, timeout=8)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content)
        return [item.findtext("title") for item in root.findall("./channel/item")[:max_news] if item.findtext("title")]
    except Exception:
        return []


def calcola_pronostico_sincronizzato(ev_pct, drop_pct, news_titoli, squadra_target, inf_target=None):
    score = 0
    note = []

    # 1. Base matematica (EV) - max 50 pt
    if ev_pct >= 6.0:
        score += 50
    elif ev_pct >= 3.5:
        score += 40
    elif ev_pct >= 2.0:
        score += 25
    else:
        return None

    # 2. Conferma di mercato (dropping odds) - max 25 pt
    if drop_pct >= 5.0:
        score += 25
        note.append(f"Sharp in forte calo (-{drop_pct:.1f}%)")
    elif drop_pct >= 2.0:
        score += 15
        note.append(f"Leggero calo quota (-{drop_pct:.1f}%)")
    elif drop_pct < -2.0:
        score -= 15
        note.append(f"ATTENZIONE: quota in salita (+{abs(drop_pct):.1f}%)")

    # 3. Check news/infortuni - max 25 pt
    rischio_news = False
    for titolo in news_titoli:
        t = titolo.lower()
        if any(k in t for k in KEYWORDS_RISCHIO) and squadra_target.lower() in t:
            rischio_news = True
            break

    if inf_target is not None and inf_target >= 4:
        score -= 15
        note.append(f"ALLERTA API: {inf_target} assenze recenti")
    if rischio_news:
        score -= 20
        note.append("ALLERTA NEWS: possibile assenza chiave")
    elif not news_titoli:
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

    return {"score": score, "semaforo": semaforo, "verdetto": verdetto, "note": note, "news": news_titoli[:2]}


storico = carica_storico()
chiavi_esistenti = {(r["event_id"], r["esito"]): r for r in storico}

crediti_rimasti = "?"
nuove_salvate = 0
giocate_ev = []
partite_analizzate = 0
partite_con_pinnacle = 0

chiuse_ora, cred_scores = aggiorna_risultati(storico)
if cred_scores != "?":
    crediti_rimasti = cred_scores

for camp in CAMPIONATI:
    r = requests.get(
        f"https://api.the-odds-api.com/v4/sports/{camp['odds_key']}/odds",
        params={
            "apiKey": ODDS_KEY,
            "regions": "eu",
            "markets": "h2h,totals,spreads",
            "oddsFormat": "decimal",
        },
        timeout=15,
    )
    if "x-requests-remaining" in r.headers:
        crediti_rimasti = r.headers["x-requests-remaining"]
    if r.status_code != 200:
        print(f"[Odds API] {camp['nome']} -> status {r.status_code}")
        continue

    classifica, media_lega = carica_classifica_calcio(camp["api_football_id"]) if camp["api_football_id"] else ({}, {})

    for p in r.json():
        print("BOOKMAKERS TROVATI:", [b.get("title") for b in p.get("bookmakers", [])])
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

        best_soft = estrai_migliori_soft(p["bookmakers"], fair_probs)

        for esito, (quota_soft, bm_name) in best_soft.items():
            if not (MIN_QUOTA <= quota_soft <= MAX_QUOTA):
                continue

            prob_reale, tipo_mercato = fair_probs[esito]
            quota_fair = 1.0 / prob_reale
            ev = (prob_reale * quota_soft) - 1.0

            if MIN_EV <= ev <= MAX_EV:
                stake = calcola_quarter_kelly(prob_reale, quota_soft)
                st_c = trova_stats(casa, classifica)
                st_t = trova_stats(trasferta, classifica)

                extra_lines = []
                if st_c and st_t:
                    extra_lines.append(
                        f"Classifica: {st_c['rank']}° ({st_c['form']}) vs {st_t['rank']}° ({st_t['form']})"
                    )
                    pois = stima_poisson(st_c, st_t, media_lega)
                    if pois:
                        lam_c, lam_t, p_o25 = pois
                        extra_lines.append(f"Poisson: {lam_c:.1f} - {lam_t:.1f} | O2.5: {p_o25:.0f}%")

                giocate_ev.append({
                    "campionato": camp["nome"].upper(),
                    "league_id": camp["api_football_id"],
                    "home_id": st_c["id"] if st_c else None,
                    "away_id": st_t["id"] if st_t else None,
                    "partita": f"{casa} - {trasferta}",
                    "orario": orario_it,
                    "tipo": tipo_mercato,
                    "esito": esito,
                    "quota": quota_soft,
                    "bm": bm_name,
                    "fair": quota_fair,
                    "ev": ev * 100.0,
                    "stake": stake,
                    "extra": extra_lines,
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

# Ordina per EV, filtro anti-doppia giocata sullo stesso match e limite esposizione giornaliera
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

check_inf = 0
for g in giocate_ev[:10]:
    inf_c = inf_t = None
    if g["league_id"] and check_inf < 5:
        inf_c = conta_infortuni_calcio(g["league_id"], g["home_id"])
        inf_t = conta_infortuni_calcio(g["league_id"], g["away_id"])
        if inf_c is not None and inf_t is not None and (inf_c > 0 or inf_t > 0):
            g["extra"].append(f"Assenze recenti (10gg): Casa {inf_c} | Trasf {inf_t}")
        check_inf += 1

    # Calcola drop % dallo storico se già presente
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
    inf_target = inf_t if squadra_target == trasf_nome else inf_c
    news = cerca_news_partita(casa_nome, trasf_nome)
    g["sync"] = calcola_pronostico_sincronizzato(g["ev"], drop_pct, news, squadra_target, inf_target)

oggi_str = datetime.now(FUSO_IT).strftime("%d/%m/%Y")
righe = [f"REPORT +EV {oggi_str}"]
righe.append(f"Gare analizzate: {partite_analizzate} (con Pinnacle: {partite_con_pinnacle})")
righe.append(f"Archivio CSV: +{nuove_salvate} nuove | {chiuse_ora} chiuse oggi")
righe.append("")

if not giocate_ev:
    righe.append("Nessuna giocata con valore (+EV) trovata oggi.")
else:
    righe.append(f"PRONOSTICI SINCRONIZZATI ({len(giocate_ev)}):")
    for g in giocate_ev[:10]:
        s = g.get("sync") or {"semaforo": "⚪", "score": 0, "verdetto": "-", "note": [], "news": []}
        righe.append("")
        righe.append(f"{s['semaforo']} ({s['score']}/100) — {s['verdetto']}")
        righe.append(f"[{g['campionato']}] {g['partita']} ({g['orario']})")
        righe.append(f"{g['tipo']} | {g['esito']} @ {g['quota']:.2f} ({g['bm']})")
        righe.append(f"Fair: {g['fair']:.2f} | EV: +{g['ev']:.1f}% | Stake: {g['stake']:.2f}% ({g['stake'] * BANKROLL_EURO / 100.0:.2f} €)")
        for line in g["extra"]:
            righe.append(line)
        for n in s["note"]:
            righe.append(f"• {n}")
        for t in s["news"]:
            righe.append(f"📰 {t}")

alerts = []
for r in storico:
    if r.get("stato") != "PENDING":
        continue
    try:
        fi = float(r.get("fair_iniziale") or 0)
        cf = float(r.get("closing_fair") or 0)
    except (TypeError, ValueError):
        continue
    if fi > 1.0 and cf > 1.0:
        drop_pct = ((fi - cf) / fi) * 100.0
        if drop_pct >= DROPPING_ODDS_PCT:
            alerts.append((drop_pct, f"[{r.get('campionato')}] {r.get('partita')} | {r.get('esito')}: {fi:.2f} -> {cf:.2f} (-{drop_pct:.1f}%)"))

if alerts:
    alerts.sort(key=lambda x: x[0], reverse=True)
    righe.append("")
    righe.append(f"ALERT DROPPING ODDS (>={DROPPING_ODDS_PCT:g}%):")
    for _, txt in alerts[:10]:
        righe.append(txt)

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

    for titolo, campo in (("PER CAMPIONATO:", "campionato"), ("PER MERCATO:", "tipo")):
        seg = segmenta_statistiche(storico, campo)
        if seg:
            righe.append("")
            righe.append(titolo)
            for k, d in sorted(seg.items()):
                roi_k = (d["prof"] / d["stake"] * 100.0) if d["stake"] > 0 else 0.0
                clv_k = f"{sum(d['clv'])/len(d['clv']):+.2f}%" if d["clv"] else "n/d"
                righe.append(f"- {k}: {d['n']} chiusi | ROI: {roi_k:+.1f}% | CLV: {clv_k}")

righe.append("")
righe.append(f"Crediti: {crediti_rimasti}")
try:
    if int(crediti_rimasti) < 100:
        righe.append("⚠️ ATTENZIONE: crediti API quasi esauriti (< 100)!")
except (ValueError, TypeError):
    pass

messaggio = "\n".join(righe)
print(messaggio)

for i in range(0, len(messaggio), 3900):
    tg_resp = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        json={"chat_id": TG_CHAT_ID, "text": messaggio[i:i+3900]},
        timeout=10,
    )
    print("Invio Telegram:", "OK" if tg_resp.status_code == 200 else tg_resp.text)
