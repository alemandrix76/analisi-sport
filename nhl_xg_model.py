import pandas as pd
import requests
from io import StringIO

# URL diretto MoneyPuck per le statistiche di squadra NHL (stagione 2026-2027)
MONEYPUCK_TEAMS_URL = (
    "https://moneypuck.com/moneypuck/playerData/seasonSummary/2026/regular/teams.csv"
)

def load_nhl_xg_data(url=MONEYPUCK_TEAMS_URL):
    headers = {"User-Agent": "Mozilla/5.0"}
    response = requests.get(url, headers=headers, timeout=20)
    response.raise_for_status()
    df = pd.read_csv(StringIO(response.text))
    # Filtriamo su "all" situations (include 5v5, Power Play e Penalty Kill)
    df = df[df["situation"] == "all"].copy()
    df["xGF_per_game"] = df["xGoalsFor"] / df["games_played"]
    df["xGA_per_game"] = df["xGoalsAgainst"] / df["games_played"]
    return df[["team", "games_played", "xGF_per_game", "xGA_per_game"]].set_index("team")

def project_match_total(df, home_team, away_team):
    home = df.loc[home_team]
    away = df.loc[away_team]

    # Media lega xG per squadra a partita
    league_avg_xg = df["xGF_per_game"].mean()

    # Proiezione gol attesi (attacco vs difesa incrociati)
    home_proj = (home["xGF_per_game"] * away["xGA_per_game"]) / league_avg_xg
    away_proj = (away["xGF_per_game"] * home["xGA_per_game"]) / league_avg_xg
    total_xg = home_proj + away_proj

    # Linea dinamica arrotondata al mezzo punto (es. 5.5, 6.0, 6.5)
    dynamic_line = round(total_xg * 2) / 2

    return {
        "home": home_team,
        "away": away_team,
        "home_xG": round(home_proj, 2),
        "away_xG": round(away_proj, 2),
        "total_xG": round(total_xg, 2),
        "dynamic_line": dynamic_line,
    }

if __name__ == "__main__":
    stats = load_nhl_xg_data()
    print(f"Dati caricati per {len(stats)} squadre NHL.\n")
    print(stats.sort_values("xGF_per_game", ascending=False).head(5).round(2))
    print("\nEsempio proiezione (CAR vs TOR):")
    print(project_match_total(stats, "CAR", "TOR"))
