import os, csv, time
from datetime import datetime, timezone
import requests
from scipy.stats import norm
from nba_api.stats.endpoints import leaguedashteamstats

ODDS_API_KEY = os.getenv("ODDS_API_KEY")
SEASON = "2026-27"
LOG_PATH = "data/nba_paper_log.csv"
TOTAL_STD = 12.5
MIN_EDGE = 0.02
NAME_FIX = {"LA Clippers": "Los Angeles Clippers"}

def fetch_stats(last_n_games=0):
    for attempt in range(3):
        try:
            df = leaguedashteamstats.LeagueDashTeamStats(
                season=SEASON,
                last_n_games=last_n_games,
                measure_type_detailed_defense="Advanced",
                per_mode_detailed="Per100Possessions",
                season_type_all_star="Regular Season",
                timeout=30,
            ).get_data_frames()[0]
            return {
                NAME_FIX.get(r["TEAM_NAME"], r["TEAM_NAME"]): (
                    float(r["OFF_RATING"]), float(r["DEF_RATING"]), float(r["PACE"])
                )
                for _, r in df.iterrows()
            }
        except Exception as e:
            if attempt == 2:
                raise e
            time.sleep(4 * (attempt + 1))

def blend_stats():
    season_s = fetch_stats(0)
    last10_s = fetch_stats(10)
    out = {}
    for team, (so, sd, sp) in season_s.items():
        lo, ld, lp = last10_s.get(team, (so, sd, sp))
        out[team] = (0.6 * so + 0.4 * lo, 0.6 * sd + 0.4 * ld, 0.6 * sp + 0.4 * lp)
    return out

def fetch_odds():
    if not ODDS_API_KEY:
        raise RuntimeError("ODDS_API_KEY mancante nei Secrets.")
    r = requests.get(
        "https://api.the-odds-api.com/v4/sports/basketball_nba/odds",
        params={"regions": "eu", "markets": "totals", "oddsFormat": "decimal", "apiKey": ODDS_API_KEY},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()

def run():
    os.makedirs("data", exist_ok=True)
    stats, odds = blend_stats(), fetch_odds()
    now = datetime.now(timezone.utc).isoformat()
    exists = os.path.exists(LOG_PATH)
    rows = 0
    with open(LOG_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(["timestamp", "commence_time", "home", "away", "proj_total", "line", "side", "bookmaker", "odds", "p_model", "edge"])
        for ev in odds:
            h, a = ev["home_team"], ev["away_team"]
            if h not in stats or a not in stats:
                continue
            ho, hd, hp = stats[h]
            ao, ad, ap = stats[a]
            pace = (hp + ap) / 2.0
            proj = (pace / 100.0) * (((ho + ad) / 2.0) + ((ao + hd) / 2.0))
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
                            w.writerow([now, ev["commence_time"], h, a, round(proj, 2), line, side, bm["key"], price, round(p, 4), round(edge, 4)])
                            rows += 1
    print(f"Salvati {rows} segnali NBA in {LOG_PATH}")

if __name__ == "__main__":
    run()
