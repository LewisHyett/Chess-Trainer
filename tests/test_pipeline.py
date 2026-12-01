"""End-to-end test with mocked Chess.com API responses.

Run: python -m tests.test_pipeline   (needs Stockfish installed and pip install httpx2)
"""
import json
import os
import tempfile

import chess

from fastapi.testclient import TestClient

from trainer import db, fetch
from trainer.analyse import analyse_games, find_stockfish
from trainer.report import opening_stats, opening_tree, print_report
from trainer.server import create_app

USER = "TestPlayer"


def pgn(white, black, result, eco, eco_url, moves):
    return (f'[Event "Live Chess"]\n[Site "Chess.com"]\n[White "{white}"]\n'
            f'[Black "{black}"]\n[Result "{result}"]\n[ECO "{eco}"]\n'
            f'[ECOUrl "https://www.chess.com/openings/{eco_url}"]\n\n{moves} {result}\n')


BLACKBURNE = ("Italian-Game-Blackburne-Shilling-Gambit-4.Nxe5",
              "1. e4 e5 2. Nf3 Nc6 3. Bc4 Nd4 4. Nxe5 Qg5 5. Nxf7 Qxg2 "
              "6. Rf1 Qxe4+ 7. Be2 Nf3#")
DAMIANO = ("Damiano-Defense-3.Nxe5",
           "1. e4 e5 2. Nf3 f6 3. Nxe5 fxe5 4. Qh5+ Ke7 5. Qxe5+ Kf7 6. Bc4+ d5 "
           "7. Bxd5+ Kg6 8. h4 h5 9. Bxb7 Bxb7 10. Qf5+ Kh6 11. d4+ g5 12. Qf7")
QGD = ("Queens-Gambit-Declined-4.Bg5",
       "1. d4 d5 2. c4 e6 3. Nc3 Nf6 4. Bg5 Be7 5. e3 O-O 6. Nf3 h6 7. Bh4 b6")

GAMES = (
    [("Blackburne", USER, "opp%d" % i, "0-1", "C50", *BLACKBURNE) for i in range(3)]
    + [("Damiano", "opp%d" % i, USER, "1-0", "C40", *DAMIANO) for i in range(2)]
    + [("QGD", USER, "opp%d" % i, "1-0", "D53", *QGD) for i in range(3)]
)


class FakeResp:
    def __init__(self, data):
        self.data, self.status_code = data, 200

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def fake_get(url, **kw):
    if url.endswith("/games/archives"):
        return FakeResp({"archives": [
            "https://api.chess.com/pub/player/testplayer/games/2026/10",
            "https://api.chess.com/pub/player/testplayer/games/2026/11"]})
    month = url.rsplit("/", 1)[-1]
    games = []
    for i, (_, w, b, res, eco, url_slug, moves) in enumerate(GAMES):
        if (i % 2 == 0) != (month == "10"):
            continue
        games.append({
            "url": f"https://www.chess.com/game/live/{month}{i:04d}",
            "pgn": pgn(w, b, res, eco, url_slug, moves),
            "end_time": 1_790_000_000 + i, "time_class": "blitz", "rules": "chess",
            "white": {"username": w}, "black": {"username": b},
        })
    return FakeResp({"games": games})


class FakeLichess:
    """Fake Lichess stream: honours since, sort and max like the real API."""
    def __init__(self, params):
        created = [1_000, 2_000, 3_000]
        created = [c for c in created if c >= params.get("since", 0)]
        if params.get("sort") != "dateAsc":
            created.reverse()
        self.lines = [json.dumps({
            "id": f"g{c}", "createdAt": c, "speed": "blitz", "winner": "white",
            "players": {"white": {"user": {"name": USER}}, "black": {"user": {"name": "opp"}}},
            "pgn": f'[White "{USER}"]\n[Black "opp"]\n[Result "1-0"]\n\n1. e4 e5 1-0\n',
        }).encode() for c in created][:params.get("max")]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def raise_for_status(self):
        pass

    def iter_lines(self):
        return iter(self.lines)


def check_lichess_cap():
    """--max-games must not skip games: two capped runs get all three."""
    conn = db.connect(os.path.join(tempfile.mkdtemp(), "l.db"))
    fetch.SESSION.get = lambda url, params, **kw: FakeLichess(params)
    assert fetch.fetch_lichess(conn, USER, max_games=2) == 2
    assert fetch.fetch_lichess(conn, USER, max_games=2) == 1, "capped run skipped a game"
    assert fetch.fetch_lichess(conn, USER, max_games=2) == 0
    print("lichess: capped runs fetched every game")


def check_chesscom_cap():
    """A capped first sync downloads and analyses only the newest games."""
    conn = db.connect(os.path.join(tempfile.mkdtemp(), "c.db"))
    assert fetch.fetch_chesscom(conn, USER, max_games=3) == 3
    ids = {r[0] for r in conn.execute("SELECT id FROM games")}
    assert ids == {"chesscom:110007", "chesscom:110005", "chesscom:110003"}, ids
    assert analyse_games(conn, find_stockfish(), depth=8, newest=2, progress=None)["games"] == 2
    left = [r[0] for r in conn.execute("SELECT id FROM games WHERE analysed = 0")]
    assert left == ["chesscom:110003"], left
    # later syncs add every new game; the newest month is read again in full
    assert fetch.fetch_chesscom(conn, USER, max_games=3) == 1
    print("chess.com: capped sync kept the newest games")


def check_update():
    """Auto-update: version compare, verified download, swap after exit."""
    import hashlib, sys, time
    from pathlib import Path
    from trainer import update
    assert update.newer("v1.0.10", "v1.0.9") and not update.newer("v1.0.4", "v1.0.4")
    assert not update.newer("v9.0.0", None), "running from source never updates"
    if sys.platform != "win32":
        return
    exe = Path(tempfile.mkdtemp()) / "Chess Trainer.exe"
    exe.write_bytes(b"old app")
    body = b"new app"
    asset = {"name": update.ASSET, "size": len(body), "browser_download_url": update.DOWNLOAD_PREFIX + "v1.0.9/app.exe",
             "digest": "sha256:" + hashlib.sha256(body).hexdigest()}
    rel = {"tag_name": "v1.0.9", "assets": [asset]}
    fetch.SESSION.get = lambda url, **kw: FakeResp(rel) if url == update.LATEST else type("R", (), {"content": body})()
    note, new = update.download(exe, current="v1.0.3")
    assert new and new.read_bytes() == body and "v1.0.9" in note, note
    assert update.download(exe, current="v1.0.9") == ("", None), "already newest"
    asset["digest"] = "sha256:00"
    assert update.download(exe, current="v1.0.3") == ("", None), "corrupt download is ignored"
    del asset["digest"]
    assert update.download(exe, current="v1.0.3") == ("", None), "unverifiable download is ignored"
    asset["digest"] = "sha256:" + hashlib.sha256(body).hexdigest()
    asset["browser_download_url"] = "https://evil.example/app.exe"
    assert update.download(exe, current="v1.0.3") == ("", None), "foreign download URL is ignored"
    update.swap_on_exit(new, exe)
    for _ in range(50):
        if exe.read_bytes() == body:
            break
        time.sleep(0.2)
    assert exe.read_bytes() == body and not new.exists(), "swap didn't happen"
    print("update: download checked and swapped in")


def main():
    check_update()
    check_lichess_cap()
    fetch.SESSION.get = fake_get
    fetch.time.sleep = lambda s: None
    check_chesscom_cap()
    path = os.path.join(tempfile.mkdtemp(), "t.db")
    conn = db.connect(path)

    n = fetch.fetch_chesscom(conn, USER)
    assert n == len(GAMES), n
    assert fetch.fetch_chesscom(conn, USER) == 0, "re-fetch should add nothing"
    print(f"fetched {n} games (re-fetch added 0)")

    r = analyse_games(conn, find_stockfish(), depth=10, max_plies=24, progress=None)
    print("analysis:", r)

    stats = opening_stats(conn, min_games=2)
    assert stats[0]["opening"].startswith("Italian Game"), stats[0]
    print_report(conn, min_games=2)

    tree = opening_tree(conn, "white", max_plies=4)
    assert tree["games"] == 6 and tree["kids"]["e4"]["loss"] == 3, tree
    assert tree["kids"]["d4"]["kids"]["d5"]["win"] == 3, tree

    cards = {c["played_san"]: dict(c) for c in conn.execute("SELECT * FROM cards")}
    assert "Nxf7" in cards and cards["Nxf7"]["occurrences"] == 3, cards.keys()
    assert "f6" in cards and cards["f6"]["color"] == "black"

    client = TestClient(create_app(path), base_url="http://localhost")
    assert client.get("/api/job", headers={"Host": "evil.example"}).status_code == 400, "rebinding host refused"
    assert client.get("/api/job", headers={"Origin": "https://evil.example"}).status_code == 403, "cross-site refused"
    assert client.get("/api/job", headers={"Origin": "http://localhost"}).status_code == 200
    assert client.post("/api/job", json={"action": "sync", "username": "../x?y="}).status_code == 422
    assert client.get("/").status_code == 200
    # users: a friend gets their own empty profile; your own data is untouched; removing deletes only theirs
    db.set_meta(conn, "username", USER)
    conn.commit()
    assert client.post("/api/profiles", json={"name": "Friend_1"}).json()["active"] == "friend_1"
    assert client.get("/api/games").json() == [], "a new user starts empty"
    assert [p["id"] for p in client.get("/api/profiles").json()["profiles"]] == ["", "friend_1"]
    assert client.post("/api/profiles", json={"name": "../x"}).status_code == 422
    assert client.post("/api/profiles", json={"name": USER.upper()}).json()["active"] == "", "your own name = your profile"
    assert len(client.get("/api/games").json()) == len(GAMES)
    assert client.post("/api/job", json={"action": "sync", "username": "Someone"}).status_code == 409, "no mixing in a profile"
    assert client.delete("/api/profiles/friend_1").status_code == 200
    assert [p["id"] for p in client.get("/api/profiles").json()["profiles"]] == [""]
    assert client.delete("/api/profiles/friend_1").status_code == 404
    card = client.get("/api/next").json()["card"]
    print("first drill:", card["opening"], "|", card["line"], "| you played", card["played_san"])
    best = conn.execute("SELECT best_uci FROM cards WHERE id=?", (card["id"],)).fetchone()[0]
    ok = client.post("/api/answer", json={"card_id": card["id"], "move": best}).json()
    assert ok["correct"] and ok["interval"] == 1, ok
    nxt = client.get("/api/next", params={"exclude": card["id"]}).json()["card"]
    bad = client.post("/api/answer", json={"card_id": nxt["id"], "move": "a2a3"}).json()
    assert not bad["correct"] and bad["interval"] == 0, bad
    # Damiano games (as Black) are full of mistakes: review one of those
    gid = next(g["id"] for g in client.get("/api/games").json() if g["opening"].startswith("Damiano"))
    rv = client.get("/api/review", params={"id": gid}).json()
    mine = [m for m in rv["moves"] if m["mine"]]
    assert mine and all("verdict" in m for m in mine), rv
    assert all(m["best_san"] and m["phase"] for m in rv["moves"]), rv
    # opening book: 1.e4 is theory; the Damiano's 2...f6 is named but loses, so still flagged
    assert rv["moves"][0]["book"] == "King's Pawn Game", rv["moves"][0]
    f6 = rv["moves"][3]
    assert f6["san"] == "f6" and f6["book"] and f6["verdict"] in ("mistake", "blunder", "inaccuracy"), f6
    qgd = next(g["id"] for g in client.get("/api/games").json() if g["opening"].startswith("Queen's"))
    assert all(m["verdict"] in ("book", None) for m in
               client.get("/api/review", params={"id": qgd}).json()["moves"][:8]), "QGD theory is book"
    bad = next(m for m in rv["moves"] if m["mine"] and m["verdict"] != "good")
    fen = rv["moves"][bad["ply"] - 1]["fen"] if bad["ply"] else chess.STARTING_FEN
    seen = lambda: (conn.execute("SELECT occurrences FROM cards WHERE fen = ?", (fen,)).fetchone() or [0])[0]
    before = seen()
    assert client.post("/api/cards", json={"game_id": gid, "ply": bad["ply"]}).json()["ok"]
    rep = client.post("/api/repertoire", json={"game_id": gid, "ply": bad["ply"], "which": "best"}).json()
    assert rep["san"] == bad["best_san"], rep
    assert seen() == (before or 1), "adding a card by hand is not a repeat mistake"
    assert client.get("/api/repertoire").json()[0]["move_san"] == rep["san"]
    again = client.get("/api/review", params={"id": gid}).json()["moves"]
    assert again[bad["ply"]]["in_repertoire"], "repertoire flag should mark the position"
    weak = client.get("/api/weak").json()
    assert weak["reviewed"] == 2 and weak["phases"] and len(weak["history"]) == 30, weak
    assert weak["streak"] == 1, weak  # answered two drills today
    assert client.get("/api/bestmove", params={"fen": chess.STARTING_FEN}).json()["uci"]
    ex = client.get("/api/lines", params={"fen": chess.STARTING_FEN, "n": 3}).json()
    assert len(ex["lines"]) == 3 and all(l["san"] and l["pv"] for l in ex["lines"]), ex
    t = client.get("/api/tree", params={"color": "white"}).json()
    kids = {k["san"]: k for k in t["kids"]}
    assert t["games"] == 6 and kids["e4"]["loss"] == 3 and kids["d4"]["win"] == 3 and t["yours"], t
    assert len(t["game_list"]) == 6 and kids["d4"]["uci"] == "d2d4" and t["trouble"]["reviewed"] >= 1, t
    assert kids["e4"]["cp_loss"] is None or kids["e4"]["evaluated"], kids["e4"]
    t = client.get("/api/tree", params={"color": "white", "moves": "d4"}).json()
    assert not t["yours"] and t["kids"][0]["san"] == "d5" and t["kids"][0]["opening"], t
    assert client.get("/api/tree", params={"color": "white", "moves": "e5"}).status_code == 400
    ops = {o["name"]: o for o in client.get("/api/tree/openings", params={"color": "white"}).json()}
    qgd = next(o for n, o in ops.items() if n.startswith("Queen's Gambit Declined"))
    assert qgd["games"] == 3 and qgd["win"] == 3 and qgd["moves"].startswith("d4 d5 c4 e6"), qgd
    assert ops["King's Pawn Game"]["games"] == 3, ops.keys()
    td = client.get("/api/today").json()
    assert td["games"] == 8 and td["done_today"] == 2 and td["streak"] == 1 and td["latest"]["opponent"], td
    assert td["worst"] is None or td["worst"]["games"] >= 5, td
    for page in ("/review", "/weak", "/reps", "/tree", "/today", "/static/vendor/chess.min.js", "/static/openings.json"):
        assert client.get(page).status_code == 200, page

    # every Opening Reps line must be legal
    for o in client.get("/static/openings.json").json():
        b = chess.Board()
        for san, why in o["moves"]:
            b.push_san(san)
            assert why
    print("stats:", client.get("/api/stats").json())
    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
