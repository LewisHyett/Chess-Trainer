"""Command line: python -m trainer <command> [options]

  fetch    --chesscom USER [--lichess USER] download new games
  import   FILE.pgn --user NAME             import a local PGN
  analyse  [--depth 14 --plies 24]          run Stockfish over new games
  report   [--min-games 3 --detailed]       weakest openings + repeat mistakes
  tree     --color black [--start "e4 c6"]  your opening tree, W/D/L per move
  serve    [--port 8000]                    open the drill page
  sync     --chesscom USER ...               fetch + analyse in one go (for a daily schedule)
"""
import argparse
import sys

from . import db


def _fetch(conn, a):
    from .fetch import fetch_chesscom, fetch_lichess
    if not (a.lichess or a.chesscom):
        sys.exit("Give --lichess USER and/or --chesscom USER")
    if a.lichess:
        n = fetch_lichess(conn, a.lichess, token=a.lichess_token,
                          max_games=a.max_games, perf=a.perf)
        print(f"Lichess: {n} new games")
    if a.chesscom:
        n = fetch_chesscom(conn, a.chesscom, max_months=a.max_months)
        print(f"Chess.com: {n} new games")


def _analyse(conn, a):
    from .analyse import analyse_games, find_stockfish
    sf = find_stockfish(a.stockfish)
    r = analyse_games(conn, sf, depth=a.depth, max_plies=a.plies,
                      threshold=a.threshold, lost_cutoff=a.lost_cutoff,
                      newest=a.limit)
    print(f"Analysed {r['games']} games, found {r['mistakes']} opening mistakes")


def main(argv=None):
    p = argparse.ArgumentParser(prog="trainer", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=str(db.DEFAULT_DB), help=f"SQLite file (default {db.DEFAULT_DB})")
    sub = p.add_subparsers(dest="cmd", required=True)

    def fetch_args(sp):
        sp.add_argument("--lichess", metavar="USER")
        sp.add_argument("--lichess-token", help="optional, raises rate limits")
        sp.add_argument("--perf", help="Lichess speeds, e.g. blitz,rapid")
        sp.add_argument("--max-games", type=int, help="Lichess: cap per run")
        sp.add_argument("--chesscom", metavar="USER")
        sp.add_argument("--max-months", type=int, help="Chess.com: only the last N months")

    def analyse_args(sp):
        sp.add_argument("--stockfish", help="path to Stockfish binary")
        sp.add_argument("--depth", type=int, default=14)
        sp.add_argument("--plies", type=int, default=24,
                        help="half-moves to check from the start (24 = 12 moves)")
        sp.add_argument("--threshold", type=int, default=80,
                        help="centipawn loss that counts as a mistake")
        sp.add_argument("--lost-cutoff", type=int, default=250,
                        help="ignore positions where you're already down this many cp")
        sp.add_argument("--limit", type=int, help="only analyse your newest N games")

    fetch_args(sub.add_parser("fetch", help="download games"))

    sp = sub.add_parser("import", help="import a local PGN file")
    sp.add_argument("file")
    sp.add_argument("--user", required=True)

    analyse_args(sub.add_parser("analyse", help="run Stockfish over new games"))

    sp = sub.add_parser("report", help="weakest openings")
    sp.add_argument("--min-games", type=int, default=3)
    sp.add_argument("--detailed", action="store_true", help="split by variation")
    sp.add_argument("--top", type=int, default=10)

    sp = sub.add_parser("tree", help="opening tree of your games, move by move")
    sp.add_argument("--color", choices=("white", "black"), required=True)
    sp.add_argument("--start", default="", help='moves to zoom in on, e.g. "e4 c6"')
    sp.add_argument("--plies", type=int, default=10, help="half-moves deep (default 10)")
    sp.add_argument("--min-games", type=int, default=2)

    sp = sub.add_parser("serve", help="run the drill web page")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sp.add_argument("--no-browser", action="store_true", help="don't open the browser")

    sp = sub.add_parser("sync", help="fetch + analyse")
    fetch_args(sp)
    analyse_args(sp)

    a = p.parse_args(argv)
    conn = db.connect(a.db)
    from .fetch import tidy_existing_names
    tidy_existing_names(conn)

    if a.cmd == "fetch":
        _fetch(conn, a)
    elif a.cmd == "import":
        from .fetch import import_pgn
        print(f"Imported {import_pgn(conn, a.file, a.user)} games")
    elif a.cmd == "analyse":
        _analyse(conn, a)
    elif a.cmd == "report":
        from .report import print_report
        print_report(conn, a.min_games, a.detailed, a.top)
    elif a.cmd == "tree":
        from .report import print_tree
        print_tree(conn, a.color, len(a.start.split()) + a.plies, a.min_games, a.start)
    elif a.cmd == "sync":
        _fetch(conn, a)
        _analyse(conn, a)
    elif a.cmd == "serve":
        import uvicorn
        from .server import create_app
        import threading, webbrowser
        url = f"http://{a.host}:{a.port}"
        print(f"Trainer running at {url}  (close this window to stop)")
        if not a.no_browser:
            threading.Timer(1.5, webbrowser.open, (url + "/today",)).start()
        loopback = a.host in ("127.0.0.1", "localhost")
        if not loopback:
            print(f"WARNING: --host {a.host} exposes this unauthenticated app to your network.")
        uvicorn.run(create_app(a.db, autosync=True, extra_hosts=() if loopback else ("*",)),
                    host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
