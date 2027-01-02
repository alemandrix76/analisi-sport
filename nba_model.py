import os, csv
from datetime import datetime, timezone
import requests
from scipy.stats import norm

ODDS_API_KEY = os.getenv("ODDS_API_KEY")
LOG_PATH = "data/nba_paper_log.csv"
TOTAL_STD = 12.5
MIN_EDGE = 0.02
ESPN_STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings"
NAME_FIX = {"LA Clippers": "Los Angeles Clippers"}


def fetch_espn_stats():
    r = requests.get(ESPN_STANDINGS_URL, timeout=20)
    r.raise_for_status()
    data = r.json()

    stats = {}
    for conf in data.get("children", []):
        entries = conf.get("standings", {}).get("entries", [])
        for entry in entries:
            team = entry["team"]["displayName"]
            team = NAME_FIX.get(team, team)
            s_map = {
                s["name"]: s.get("value")
                for s in entry.get("stats", [])
                if "name" in s
            }
            pf = s_map.get("avgPointsFor")
            pa = s_map.get("avgPointsAgainst")
            if pf is not None and pa is not None:
                stats[team] = (float(pf), float(pa))

    if not stats:
        raise RuntimeError("Nessuna statistica trovata su ESPN.")
    return stats


def fetch_odds():
    if not ODDS_API_KEY:
        raise RuntimeError("ODDS_API_KEY mancante nei Secrets.")
    r = requests.get(
        "https://api.the-odds-api.com/v4/sports/basketball_nba/odds",
        params={
            "regions": "eu",
            "markets": "totals",
            "oddsFormat": "decimal",
            "apiKey": ODDS_API_KEY,
        },
        timeout=20,
    )
    r.raise_for_status()
    return r.json()


def run():
    os.makedirs("data", exist_ok=True)
    stats = fetch_espn_stats()
    odds = fetch_odds()
    now = datetime.now(timezone.utc).isoformat()
    exists = os.path.exists(LOG_PATH)
    rows = 0

    with open(LOG_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow([
                "timestamp", "commence_time", "home", "away",
                "proj_total", "line", "side", "bookmaker",
                "odds", "p_model", "edge"
            ])
        for ev in odds:
            h, a = ev["home_team"], ev["away_team"]
            if h not in stats or a not in stats:
                continue
            h_pf, h_pa = stats[h]
            a_pf, a_pa = stats[a]
            proj = ((h_pf + a_pa) / 2.0) + ((a_pf + h_pa) / 2.0)

            for bm in ev.get("bookmakers", []):
                for mk in bm.get("markets", []):
                    if mk["key"] != "totals":
                        continue
                    for o in mk.get("outcomes", []):
                        side, line, price = o["name"], float(o["point"]), float(o["price"])
                        if side == "Under":
                            p = float(norm.cdf(line, loc=proj, scale=TOTAL_STD))
                        elif side == "Over":
                            p = float(1.0 - norm.cdf(line, loc=proj, scale=TOTAL_STD))
                        else:
                            continue
                        edge = p - (1.0 / price)
                        if edge >= MIN_EDGE:
                            w.writerow([
                                now, ev["commence_time"], h, a,
                                round(proj, 2), line, side, bm["key"],
                                price, round(p, 4), round(edge, 4)
                            ])
                            rows += 1

    print(f"Salvati {rows} segnali NBA in {LOG_PATH}")


if __name__ == "__main__":
    run()
