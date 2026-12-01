"""Fetch games from Lichess / Chess.com, or import a local PGN file.

Fetching is incremental: the newest timestamp seen per site/user is kept in
the meta table, so re-running only downloads new games.
"""
import hashlib
import json
import re
import time
from urllib.parse import quote
import chess.pgn
import requests

USER_AGENT = "chess-opening-trainer/0.1 (personal project)"
SESSION = requests.Session()
SESSION.headers["User-Agent"] = USER_AGENT


def _result_for(user_color: str, pgn_result: str) -> str | None:
    if pgn_result == "1/2-1/2":
        return "draw"
    if pgn_result == "1-0":
        return "win" if user_color == "white" else "loss"
    if pgn_result == "0-1":
        return "win" if user_color == "black" else "loss"
    return None  # '*' or unknown -> skip


def _insert(conn, row: dict) -> bool:
    cur = conn.execute(
        """INSERT OR IGNORE INTO games
           (id, site, username, user_color, result, eco, opening,
            time_class, played_at, pgn)
           VALUES (:id, :site, :username, :user_color, :result, :eco,
                   :opening, :time_class, :played_at, :pgn)""",
        row,
    )
    return cur.rowcount == 1


# --------------------------------------------------------------------------
# Lichess: https://lichess.org/api#tag/Games/operation/apiGamesUser
# --------------------------------------------------------------------------
def fetch_lichess(conn, username: str, token: str | None = None,
                  max_games: int | None = None, perf: str | None = None) -> int:
    from .db import get_meta, set_meta

    meta_key = f"lichess_since:{username.lower()}"
    since = get_meta(conn, meta_key)
    # oldest first: with --max-games the next run carries on where this one stopped
    params = {"opening": "true", "pgnInJson": "true", "moves": "true", "sort": "dateAsc",
              "tags": "true", "clocks": "false", "evals": "false"}
    if since:
        params["since"] = int(since) + 1
    if max_games:
        params["max"] = max_games
    if perf:
        params["perfType"] = perf  # e.g. "blitz,rapid"

    headers = {"Accept": "application/x-ndjson"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = f"https://lichess.org/api/games/user/{quote(username, safe='')}"
    added, newest = 0, int(since or 0)
    with SESSION.get(url, params=params, headers=headers, stream=True,
                     timeout=60) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line:
                continue
            g = json.loads(line)
            if g.get("variant", "standard") != "standard":
                continue
            if g.get("status") in ("aborted", "noStart", "unknownFinish"):
                continue
            white = g["players"]["white"].get("user", {}).get("name", "")
            color = "white" if white.lower() == username.lower() else "black"
            winner = g.get("winner")
            result = "draw" if winner is None else ("win" if winner == color else "loss")
            opening = g.get("opening") or {}
            created_ms = g.get("createdAt", 0)
            newest = max(newest, created_ms)
            added += _insert(conn, {
                "id": f"lichess:{g['id']}",
                "site": "lichess",
                "username": username,
                "user_color": color,
                "result": result,
                "eco": opening.get("eco"),
                "opening": opening.get("name"),
                "time_class": g.get("speed"),
                "played_at": created_ms // 1000,
                "pgn": g["pgn"],
            })
    if newest:
        set_meta(conn, meta_key, newest)
    conn.commit()
    return added


# --------------------------------------------------------------------------
# Chess.com: https://www.chess.com/news/view/published-data-api
# --------------------------------------------------------------------------
def _chesscom_opening(pgn: str) -> tuple[str | None, str | None]:
    eco = re.search(r'\[ECO "([^"]+)"\]', pgn)
    url = re.search(r'\[ECOUrl "[^"]*/openings/([^"]+)"\]', pgn)
    name = None
    if url:
        # "Sicilian-Defense-Najdorf-Variation-6.Be3" -> "Sicilian Defense Najdorf Variation"
        slug = re.sub(r"-\d+\..*$", "", url.group(1))
        name = tidy_opening(slug.replace("-", " "))
    return (eco.group(1) if eco else None), name


# Chess.com's URL slugs lose apostrophes and hyphens: put the common ones back.
_NAME_FIXES = [(r"\b(King|Queen|Bird|Petrov|Owen|Alekhine|Larsen|Philidor|Bishop)s\b", r"\1's"),
               (r"\bCaro Kann\b", "Caro-Kann"), (r"\bVan t Kruijs\b", "Van 't Kruijs"),
               (r"\bMieses Kotrc\b", "Mieses-Kotrc"), (r"\bNimzo Larsen\b", "Nimzo-Larsen"),
               (r"\bO O O\b", "O-O-O"), (r"\bO O\b", "O-O")]


def tidy_opening(name: str | None) -> str | None:
    """'Caro Kann Defense Advance Variation...4.Bd3 Bxd3' -> 'Caro-Kann Defense Advance Variation'."""
    if not name:
        return name
    name = re.sub(r"(\.\.\.|\s+with\s+\d).*$", "", name)  # trailing move sequences
    for pat, rep in _NAME_FIXES:
        name = re.sub(pat, rep, name)
    return name.strip()


def tidy_existing_names(conn) -> None:
    """One-off: tidy opening names stored before tidy_opening existed."""
    from .db import get_meta, set_meta
    if get_meta(conn, "names_v1"):
        return
    for table in ("games", "cards"):
        for (old,) in conn.execute(f"SELECT DISTINCT opening FROM {table} WHERE opening IS NOT NULL").fetchall():
            if (new := tidy_opening(old)) != old:
                conn.execute(f"UPDATE {table} SET opening = ? WHERE opening = ?", (new, old))
    set_meta(conn, "names_v1", 1)
    conn.commit()


def fetch_chesscom(conn, username: str, max_months: int | None = None,
                   max_games: int | None = None) -> int:
    """max_games caps the first download to your newest games; later runs add every new game."""
    from .db import get_meta, set_meta

    user = username.lower()
    safe = quote(user, safe="")
    meta_key = f"chesscom_last_archive:{user}"
    last_archive = get_meta(conn, meta_key)

    resp = SESSION.get(f"https://api.chess.com/pub/player/{safe}/games/archives",
                       timeout=30)
    resp.raise_for_status()
    archives = [a for a in resp.json().get("archives", [])
                if a.startswith("https://api.chess.com/pub/player/")]
    if last_archive:
        # Re-fetch the last month seen (it may have grown) and anything newer.
        archives = [a for a in archives if a >= last_archive]
    if max_months:
        archives = archives[-max_months:]
    capped = bool(max_games and not last_archive)
    if capped:  # newest month first, stop once there are enough games
        archives = archives[::-1]

    added = kept = 0
    for archive in archives:
        if capped and kept >= max_games:
            break
        r = SESSION.get(archive, timeout=60)
        if r.status_code == 429:  # be polite: back off and retry once
            time.sleep(5)
            r = SESSION.get(archive, timeout=60)
        r.raise_for_status()
        games = r.json().get("games", [])
        if capped:
            games.sort(key=lambda g: -(g.get("end_time") or 0))
        for g in games:
            if capped and kept >= max_games:
                break
            if g.get("rules") != "chess" or "pgn" not in g:
                continue
            color = "white" if g["white"]["username"].lower() == user else "black"
            res = re.search(r'\[Result "([^"]+)"\]', g["pgn"])
            result = _result_for(color, res.group(1) if res else "*")
            if result is None:
                continue
            kept += 1
            eco, name = _chesscom_opening(g["pgn"])
            added += _insert(conn, {
                "id": f"chesscom:{g['url'].rsplit('/', 1)[-1]}",
                "site": "chesscom",
                "username": username,
                "user_color": color,
                "result": result,
                "eco": eco,
                "opening": name,
                "time_class": g.get("time_class"),
                "played_at": g.get("end_time"),
                "pgn": g["pgn"],
            })
        # capped: next run carries on from the newest month (archives[0] after the flip)
        set_meta(conn, meta_key, archives[0] if capped else archive)
        conn.commit()
        time.sleep(0.5)  # Chess.com asks for serial, unhurried requests
    return added


# --------------------------------------------------------------------------
# Local PGN import (useful for OTB games, other sites, or testing offline)
# --------------------------------------------------------------------------
def import_pgn(conn, path: str, username: str) -> int:
    added = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        while (game := chess.pgn.read_game(fh)) is not None:
            h = game.headers
            if h.get("White", "").lower() == username.lower():
                color = "white"
            elif h.get("Black", "").lower() == username.lower():
                color = "black"
            else:
                continue
            result = _result_for(color, h.get("Result", "*"))
            if result is None:
                continue
            exporter = chess.pgn.StringExporter(headers=True, variations=False,
                                                comments=False)
            pgn = game.accept(exporter)
            added += _insert(conn, {
                "id": "pgn:" + hashlib.sha1(pgn.encode()).hexdigest()[:16],
                "site": "pgn",
                "username": username,
                "user_color": color,
                "result": result,
                "eco": h.get("ECO"),
                "opening": h.get("Opening"),
                "time_class": h.get("TimeControl"),
                "played_at": None,
                "pgn": pgn,
            })
    conn.commit()
    return added
