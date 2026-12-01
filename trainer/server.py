"""Tiny FastAPI app serving the drill page and a JSON API."""
import datetime as dt
import io
import json
import os
import re
import tempfile
import threading
from pathlib import Path

import chess
import chess.pgn
import chess.polyglot
from fastapi import FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

from . import db, srs

STATIC = Path(__file__).parent / "static"
DEFAULT_MAX_GAMES = 600  # ~30 minutes of analysis on a first sync


def _streak(c, today: dt.date) -> int:
    """Days in a row with drills, ending today (or yesterday if today isn't drilled yet)."""
    drilled = lambda d: c.execute("SELECT 1 FROM drill_log WHERE day = ?", (d.isoformat(),)).fetchone()
    d = today if drilled(today) else today - dt.timedelta(days=1)
    n = 0
    while drilled(d):
        n, d = n + 1, d - dt.timedelta(days=1)
    return n


def _max_games(c) -> int:
    return int(db.get_meta(c, "max_games", DEFAULT_MAX_GAMES))


USERNAME = re.compile(r"[A-Za-z0-9_-]{1,30}")
LOCAL_HOSTS = ["127.0.0.1", "localhost"]


class Job(BaseModel):
    action: str          # "sync" | "import" | "analyse"
    username: str = ""
    pgn: str = ""        # file contents for "import"
    max_games: int | None = None  # use only your newest N games (0 = all); None = keep the saved setting

    @field_validator("username")
    @classmethod
    def _username(cls, v: str) -> str:
        v = v.strip()
        if v and not USERNAME.fullmatch(v):
            raise ValueError("usernames use only letters, numbers, _ and -")
        return v


class ProfileId(BaseModel):
    id: str = ""  # "" = your own (main) profile

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        v = v.strip().lower()
        if v and not USERNAME.fullmatch(v):
            raise ValueError("bad user name")
        return v


class ProfileName(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not USERNAME.fullmatch(v):
            raise ValueError("usernames use only letters, numbers, _ and -")
        return v


class MoveRef(BaseModel):
    game_id: str
    ply: int
    which: str = "best"  # repertoire: "best" or "played"


class KV(BaseModel):
    key: str             # "reps:..." (Opening reps progress) or "ui:..." (theme, sound)
    value: str


class Answer(BaseModel):
    card_id: int
    move: str            # UCI, e.g. "e2e4" or "e7e8q"
    elapsed_ms: int = 0
    hinted: bool = False  # used the hint: right answers count as "hard"


def _stockfish():
    from .analyse import find_stockfish
    try:
        return find_stockfish()
    except SystemExit as e:  # find_stockfish is CLI-style; don't let it kill the server
        raise HTTPException(500, str(e))


def create_app(db_path: str, autosync: bool = False, extra_hosts: tuple = ()) -> FastAPI:
    app = FastAPI(title="Chess opening trainer")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    # Only answer requests addressed to this machine (blocks DNS rebinding), and refuse
    # browser requests that come from another site's page.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS + list(extra_hosts))

    @app.middleware("http")
    async def same_origin(request, call_next):
        origin = request.headers.get("origin")
        if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def revalidate(request, call_next):
        # Pages and scripts change as the app is updated: make browsers re-check
        # (a cheap 304 when unchanged) so a normal refresh is always enough.
        resp = await call_next(request)
        if not request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    # Each person (you, a friend you look up) is a profile with its own database file, so
    # games, drills and stats never mix. The main profile is `db_path` itself.
    base = Path(db_path)
    profiles_dir = base.parent / "profiles"
    state = {"profile": "", "path": str(db_path)}

    def profile_path(pid: str) -> str:
        return str(base) if not pid else str(profiles_dir / f"p-{pid}.db")

    def conn():
        return db.connect(state["path"])

    def kv_conn(key: str):
        return db.connect(str(base)) if key.startswith("ui:") else conn()  # theme/sound follow you

    from .book import apply_to_reviews
    from .fetch import tidy_existing_names
    apply_to_reviews(conn())  # one-off: older reviews/drills predate the opening book
    tidy_existing_names(conn())  # one-off: "Caro Kann" -> "Caro-Kann" etc.

    @app.get("/reps")
    def reps_page():
        return FileResponse(STATIC / "reps.html")

    @app.get("/weak")
    def weak_page():
        return FileResponse(STATIC / "weak.html")

    @app.get("/today")
    def today_page():
        return FileResponse(STATIC / "today.html")

    @app.get("/api/today")
    def today():
        """Everything the Today page shows: drills left, what's next, your weakest opening, latest game."""
        from .report import opening_stats
        c, day = conn(), dt.date.today()
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
        latest = c.execute("SELECT id, user_color, result, opening, played_at, pgn FROM games "
                           "ORDER BY played_at DESC LIMIT 1").fetchone()
        if latest:
            h = chess.pgn.read_headers(io.StringIO(latest["pgn"]))
            latest = {k: latest[k] for k in ("id", "user_color", "result", "opening", "played_at")} |                 {"opponent": h.get("Black" if latest["user_color"] == "white" else "White", "?"),
                 "reviewed": bool(q("SELECT COUNT(*) FROM move_evals WHERE game_id = ?", latest["id"]))}
        worst = opening_stats(c, min_games=5)
        return {
            "games": q("SELECT COUNT(*) FROM games"),
            "due": q("SELECT COUNT(*) FROM cards WHERE due <= ?", day.isoformat()),
            "done_today": q("SELECT COUNT(*) FROM drill_log WHERE day = ?", day.isoformat()),
            "streak": _streak(c, day),
            "next": [dict(r) for r in c.execute(
                "SELECT opening, occurrences, reps FROM cards WHERE due <= ? "
                "ORDER BY due, occurrences DESC, cp_loss DESC LIMIT 4", (day.isoformat(),))],
            "worst": worst[0] if worst else None,
            "latest": latest,
        }

    @app.get("/tree")
    def tree_page():
        return FileResponse(STATIC / "tree.html")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/stats")
    def stats():
        c = conn()
        today = dt.date.today().isoformat()
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
        return {
            "games": q("SELECT COUNT(*) FROM games"),
            "cards": q("SELECT COUNT(*) FROM cards"),
            "due": q("SELECT COUNT(*) FROM cards WHERE due <= ?", today),
            "new": q("SELECT COUNT(*) FROM cards WHERE reps = 0 AND lapses = 0"),
            "done_today": q("SELECT COUNT(*) FROM drill_log WHERE day = ?", today),
        }

    # Small per-user settings and Opening reps progress, kept in the database so the
    # browser and the Windows app (whose window storage doesn't persist) share them.
    @app.get("/api/kv")
    def kv_all():
        rows = {r[0][3:]: r[1] for r in conn().execute("SELECT key, value FROM meta WHERE key LIKE 'kv:%'")}
        rows.update({r[0][3:]: r[1] for r in kv_conn("ui:").execute(
            "SELECT key, value FROM meta WHERE key LIKE 'kv:ui:%'")})
        return rows

    @app.post("/api/kv")
    def kv_set(kv: KV):
        if not re.fullmatch(r"(reps|ui):[\w:.-]{1,80}", kv.key) or len(kv.value) > 2000:
            raise HTTPException(400, "bad key or value")
        c = kv_conn(kv.key)
        db.set_meta(c, "kv:" + kv.key, kv.value)
        c.commit()
        return {"ok": True}

    @app.get("/api/next")
    def next_card(exclude: int | None = None, opening: str | None = None):
        c = conn()
        today = dt.date.today().isoformat()
        sql = "SELECT * FROM cards WHERE due <= ? AND id != ?"
        args: list = [today, exclude or -1]
        if opening:
            sql += " AND opening LIKE ?"
            args.append(f"%{opening}%")
        # Overdue first, then the mistakes you repeat most, then the costliest.
        sql += " ORDER BY due, occurrences DESC, cp_loss DESC LIMIT 1"
        row = c.execute(sql, args).fetchone()
        if row is None and exclude:
            row = c.execute("SELECT * FROM cards WHERE id = ? AND due <= ?",
                            (exclude, today)).fetchone()
        if row is None:
            return {"card": None}
        return {"card": {k: row[k] for k in
                         ("id", "fen", "color", "opening", "line", "occurrences",
                          "played_san", "reps")} | {"hint_from": row["best_uci"][:2]}}

    @app.post("/api/answer")
    def answer(a: Answer):
        c = conn()
        row = c.execute("SELECT * FROM cards WHERE id = ?", (a.card_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "card not found")
        accepted = set(json.loads(row["accepted"])) | {row["best_uci"]}
        correct = a.move in accepted
        grade = (3 if a.hinted else 5 if a.elapsed_ms < 8000 else 4) if correct else 1
        new = srs.schedule(dict(row), grade)
        c.execute("UPDATE cards SET ease=:ease, interval=:interval, reps=:reps, "
                  "lapses=:lapses, due=:due WHERE id=:id", {**new, "id": a.card_id})
        c.execute("INSERT INTO drill_log (card_id, day, correct) VALUES (?, ?, ?)",
                  (a.card_id, dt.date.today().isoformat(), int(correct)))
        c.commit()
        return {"correct": correct, "best_san": row["best_san"],
                "best_uci": row["best_uci"], "played_san": row["played_san"],
                "cp_loss": row["cp_loss"], "next_due": new["due"],
                "interval": new["interval"]}

    # One background job at a time (fetching + Stockfish can take minutes).
    job = {"running": False, "log": []}

    def run_job(j: Job):
        from .analyse import analyse_games, find_stockfish, review_all
        from .fetch import fetch_chesscom, import_pgn
        log = job["log"].append
        c = db.connect(state["path"])  # sqlite connections can't cross threads
        cap = _max_games(c) or None
        try:
            if j.action == "sync":
                log(f"Downloading new games for {j.username}…")
                log(f"Chess.com: {fetch_chesscom(c, j.username, max_games=cap)} new games")
            elif j.action == "import":
                with tempfile.NamedTemporaryFile("w", suffix=".pgn", delete=False,
                                                 encoding="utf-8") as f:
                    f.write(j.pgn)
                try:
                    log(f"Imported {import_pgn(c, f.name, j.username)} games "
                        f"(only games where {j.username} is White or Black count)")
                finally:
                    os.unlink(f.name)
            log("Analysing new games with Stockfish…")
            r = analyse_games(c, find_stockfish(), newest=cap, progress=log)
            log(f"Opening check: {r['games']} games, {r['mistakes']} new drill positions.")
            log("Full-game review for the Weak areas page (about 3s a game)…")
            n = review_all(c, find_stockfish(), newest=cap, progress=log)
            log(f"Done. {n} games fully reviewed.")
        except SystemExit as e:  # find_stockfish's "not installed" message
            log(f"Error: {e}")
        except Exception as e:
            log(f"Error: {e!r}")
        finally:
            c.close()
            job["running"] = False

    @app.post("/api/job")
    def start_job(j: Job):
        if j.action not in ("sync", "import", "analyse"):
            raise HTTPException(400, "unknown action")
        if j.action != "analyse" and not j.username.strip():
            raise HTTPException(400, "enter your Chess.com username first")
        if job["running"]:
            raise HTTPException(409, "a job is already running")
        if j.max_games is not None and j.max_games < 0:
            raise HTTPException(400, "the number of games can't be negative")
        j.username = j.username.strip()
        c = conn()
        saved = db.get_meta(c, "username")
        if (j.action != "analyse" and saved and saved.lower() != j.username.lower()
                and c.execute("SELECT 1 FROM games LIMIT 1").fetchone()):
            raise HTTPException(409, f"This profile is for {saved}. To look at {j.username}, "
                                     "add them as a user (Users panel on Home) so the games stay separate.")
        if j.username:
            db.set_meta(c, "username", j.username)
        if j.max_games is not None:
            db.set_meta(c, "max_games", j.max_games)
        c.commit()
        job.update(running=True, log=[])
        threading.Thread(target=run_job, args=(j,), daemon=True).start()
        return job

    if autosync:
        @app.on_event("startup")
        def _autosync():
            c = conn()
            last = c.execute("SELECT username FROM games WHERE site = 'chesscom' "
                             "ORDER BY played_at DESC LIMIT 1").fetchone()
            user = db.get_meta(c, "username") or (last and last[0])
            if user:  # quietly fetch + analyse anything new since last time
                start_job(Job(action="sync", username=user))
            elif c.execute("SELECT 1 FROM games LIMIT 1").fetchone():
                start_job(Job(action="analyse"))

    @app.get("/api/job")
    def job_status():
        from .analyse import find_stockfish
        try:
            sf = bool(find_stockfish())
        except SystemExit:
            sf = False
        c = conn()
        from .version import VERSION
        return job | {"username": db.get_meta(c, "username", ""), "stockfish": sf,
                      "max_games": _max_games(c), "version": VERSION,
                      "update": getattr(app.state, "update_note", ""),
                      "update_ready": hasattr(app.state, "update_now")}

    @app.post("/api/update")
    def update_now():
        """Close the desktop app and restart into the downloaded version."""
        if not hasattr(app.state, "update_now"):
            raise HTTPException(404, "no update downloaded")
        app.state.update_now()
        return {"ok": True}

    @app.get("/api/profiles")
    def profiles_list():
        ids = [""] + sorted(p.stem[2:] for p in profiles_dir.glob("p-*.db"))
        out = []
        for pid in ids:
            c = db.connect(profile_path(pid))
            try:
                out.append({"id": pid, "games": c.execute("SELECT COUNT(*) FROM games").fetchone()[0],
                            "name": db.get_meta(c, "username") or ("Me" if not pid else pid)})
            finally:
                c.close()
        return {"active": state["profile"], "profiles": out}

    def switch_to(pid: str):
        from .book import apply_to_reviews
        from .fetch import tidy_existing_names
        state.update(profile=pid, path=profile_path(pid))
        tree_index.clear()
        job["log"] = []
        c = conn()
        apply_to_reviews(c)
        tidy_existing_names(c)
        c.close()

    def idle():
        if job["running"]:
            raise HTTPException(409, "wait for the running download/analysis to finish first")

    @app.post("/api/profiles")
    def profile_add(p: ProfileName):
        """Add someone to look at (a friend, another account) and switch to them."""
        idle()
        pid = p.name.lower()
        main = db.connect(str(base))
        mine = (db.get_meta(main, "username") or "").lower()
        main.close()
        if pid == mine:
            switch_to("")
            return {"active": ""}
        path = Path(profile_path(pid))
        if not path.exists():
            profiles_dir.mkdir(parents=True, exist_ok=True)
            c = db.connect(str(path))
            db.set_meta(c, "username", p.name)
            c.commit()
            c.close()
        switch_to(pid)
        return {"active": pid}

    @app.post("/api/profiles/switch")
    def profile_switch(p: ProfileId):
        idle()
        if p.id and not Path(profile_path(p.id)).exists():
            raise HTTPException(404, "no such user")
        switch_to(p.id)
        return {"active": p.id}

    @app.delete("/api/profiles/{pid}")
    def profile_remove(pid: str):
        """Delete one added user and all their games. Your own (main) profile can't be removed."""
        try:
            pid = ProfileId(id=pid).id  # validates the name: it becomes part of a file name
        except ValueError:
            raise HTTPException(400, "bad user name")
        idle()
        path = Path(profile_path(pid))
        if not pid or not path.exists():
            raise HTTPException(404, "no such user")
        if state["profile"] == pid:
            switch_to("")
        import gc
        gc.collect()  # let go of any sqlite connection still open on the file
        try:
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(path) + suffix).unlink(missing_ok=True)
        except OSError as e:
            raise HTTPException(500, f"couldn't delete the file: {e}")
        return {"active": state["profile"]}

    @app.get("/review")
    def review_page():
        return FileResponse(STATIC / "review.html")

    @app.get("/api/games")
    def games():
        rows = conn().execute(
            "SELECT id, user_color, result, opening, time_class, played_at, pgn, "
            "(SELECT COUNT(*) FROM mistakes m WHERE m.game_id = g.id) AS mistakes "
            "FROM games g ORDER BY played_at DESC LIMIT 1000").fetchall()
        out = []
        for r in rows:
            h = chess.pgn.read_headers(io.StringIO(r["pgn"]))
            opp = h.get("Black" if r["user_color"] == "white" else "White", "?")
            out.append({k: r[k] for k in ("id", "user_color", "result", "opening",
                                          "time_class", "played_at", "mistakes")}
                       | {"opponent": opp})
        return out

    @app.get("/api/weak/detail")
    def weak_detail(kind: str, value: str = "", color: str = ""):
        """The games or moves behind one number on the Weak areas page."""
        from .report import _family
        c = conn()
        bad = "e.verdict IN ('mistake', 'blunder')"
        move_sql = ("SELECT e.game_id, e.ply, e.san, e.best_san, e.verdict, e.loss, e.theme, "
                    "e.phase, e.clock FROM move_evals e WHERE e.mine = 1 AND {} "
                    "ORDER BY e.loss DESC")
        if kind == "opening":
            ids = [r["id"] for r in c.execute("SELECT id, opening FROM games WHERE user_color = ?",
                                              (color,)) if _family(r["opening"]) == value]
            moves = []
        elif kind == "phase":
            moves = c.execute(move_sql.format(f"{bad} AND e.phase = ?"), (value,)).fetchall()
        elif kind == "theme":
            moves = c.execute(move_sql.format(f"{bad} AND e.theme = ?"), (value,)).fetchall()
        elif kind == "clock":
            cond = "e.clock < 30" if value == "low" else "e.clock >= 30"
            moves = c.execute(move_sql.format(f"{bad} AND {cond}")).fetchall()
        elif kind == "repeat":
            card = c.execute("SELECT fen FROM cards WHERE id = ?", (int(value),)).fetchone()
            epd = " ".join(card["fen"].split()[:4]) if card else ""
            moves = c.execute("SELECT game_id, ply, played AS san, best AS best_san, "
                              "'mistake' AS verdict, cp_loss AS loss FROM mistakes WHERE fen = ?",
                              (epd,)).fetchall()
        else:
            raise HTTPException(400, "unknown kind")
        if kind != "opening":
            ids = list(dict.fromkeys(m["game_id"] for m in moves))
        games = {}
        for r in c.execute(f"SELECT id, user_color, result, opening, played_at, pgn FROM games "
                           f"WHERE id IN ({','.join('?' * len(ids))})", ids):
            h = chess.pgn.read_headers(io.StringIO(r["pgn"]))
            games[r["id"]] = {k: r[k] for k in ("id", "user_color", "result", "opening", "played_at")} | \
                {"opponent": h.get("Black" if r["user_color"] == "white" else "White", "?")}
        if kind == "opening":
            return {"games": sorted(games.values(), key=lambda g: -(g["played_at"] or 0)), "moves": []}
        return {"games": list(games.values()),
                "moves": [dict(m) | {"game": games.get(m["game_id"])} for m in moves[:300]]}

    @app.get("/api/review")
    def review(id: str):
        from .analyse import review_game
        c = conn()
        g = c.execute("SELECT user_color FROM games WHERE id = ?", (id,)).fetchone()
        if g is None:
            raise HTTPException(404, "game not found")
        moves = review_game(c, _stockfish(), id)
        reps = {r[0] for r in c.execute("SELECT fen FROM repertoire")}
        before = chess.STARTING_FEN
        for m in moves:  # flag positions (before the move) already in your repertoire
            m["in_repertoire"] = " ".join(before.split()[:4]) in reps
            before = m["fen"]
        return {"color": g["user_color"], "moves": moves}

    @app.post("/api/cards")
    def add_card(r: MoveRef):
        from .analyse import card_from_move
        card_from_move(conn(), r.game_id, r.ply)
        return {"ok": True}

    @app.post("/api/repertoire")
    def add_rep(r: MoveRef):
        from .analyse import add_repertoire
        if r.which not in ("best", "played"):
            raise HTTPException(400, "which must be best or played")
        return {"san": add_repertoire(conn(), r.game_id, r.ply, r.which)}

    @app.delete("/api/cards")
    def del_card(id: int):
        c = conn()
        c.execute("DELETE FROM cards WHERE id = ?", (id,))
        c.commit()
        return {"ok": True}

    @app.delete("/api/repertoire/line")
    def del_rep_line(color: str, moves: str):
        """Remove a rep line built from your repertoire: every ★ move along it."""
        line, c = moves.split(), conn()
        for r in c.execute("SELECT fen, line, move_san FROM repertoire WHERE color = ?", (color,)).fetchall():
            mv = (r["line"] or "").split() + [r["move_san"]]
            if line[:len(mv)] == mv:
                c.execute("DELETE FROM repertoire WHERE fen = ?", (r["fen"],))
        c.commit()
        return {"ok": True}

    @app.get("/api/repertoire")
    def list_rep():
        return [dict(r) for r in conn().execute(
            "SELECT * FROM repertoire ORDER BY color, line")]

    @app.delete("/api/repertoire")
    def del_rep(fen: str):
        c = conn()
        c.execute("DELETE FROM repertoire WHERE fen = ?", (fen,))
        c.commit()
        return {"ok": True}

    @app.get("/api/bestmove")
    def bestmove(fen: str, depth: int = 12):
        from .analyse import Evaluator
        try:
            board = chess.Board(fen)
        except ValueError:
            raise HTTPException(400, "bad FEN")
        c = conn()
        ev = Evaluator(c, _stockfish(), min(depth, 18), multipv=1)
        try:
            line = ev.lines(board)[0]
        finally:
            ev.close()
            c.commit()
        if not line["uci"]:
            return {"uci": None, "san": None, "cp": line["cp"]}
        return {"uci": line["uci"], "cp": line["cp"],
                "san": board.san(chess.Move.from_uci(line["uci"]))}

    @app.get("/api/lines")
    def lines(fen: str, n: int = 3, depth: int = 14, save: bool = True):
        """Top engine moves for the side to move, for the analysis board."""
        from .analyse import Evaluator
        from .book import positions
        try:
            board = chess.Board(fen)
        except ValueError:
            raise HTTPException(400, "bad FEN")
        c = conn()
        ev = Evaluator(c, _stockfish(), min(depth, 18), multipv=max(1, min(n, 5)))
        ev.want_pv = True
        ev.store = save
        try:
            found = ev.lines(board)
        finally:
            ev.close()
            c.commit()
        out = []
        for ln in found:
            if not ln["uci"]:
                continue
            b, pv = board.copy(), []
            for u in ln.get("pv", [ln["uci"]])[:6]:
                mv = chess.Move.from_uci(u)
                if mv not in b.legal_moves:
                    break
                pv.append(b.san(mv))
                b.push(mv)
            out.append({"uci": ln["uci"], "san": pv[0] if pv else ln["uci"], "pv": " ".join(pv),
                        "cp": ln["cp"] if board.turn == chess.WHITE else -ln["cp"]})  # White's view
        book = positions()
        return {"lines": out, "over": board.is_game_over(),
                "opening": book.get(board.epd()) or None}

    # ---------- Opening reps: your games, opponent sidelines, your repertoire ----------
    sans_cache: dict[str, list[str]] = {}
    hash_cache: dict[str, list[int]] = {}  # position hash after 0, 1, 2... moves

    def game_sans(gid: str, pgn: str) -> list[str]:
        if gid not in sans_cache:
            g = chess.pgn.read_game(io.StringIO(pgn))
            b, out = g.board(), []
            hashes = [chess.polyglot.zobrist_hash(b)]
            for mv in g.mainline_moves():
                out.append(b.san(mv))
                b.push(mv)
                hashes.append(chess.polyglot.zobrist_hash(b))
            sans_cache[gid], hash_cache[gid] = out, hashes
        return sans_cache[gid]

    tree_index: dict[str, tuple] = {}

    def game_index(color: str) -> dict:
        """Your games as `color`, and every position they passed through (by position, so
        transpositions count as the same line). Rebuilt when games are added."""
        c = conn()
        stamp = tuple(c.execute("SELECT COUNT(*), MAX(rowid) FROM games WHERE user_color = ?", (color,)).fetchone())
        if tree_index.get(color, (None,))[0] != stamp:
            games, at = {}, {}
            for r in c.execute("SELECT id, pgn, result, played_at, time_class FROM games "
                               "WHERE user_color = ?", (color,)):
                game_sans(r["id"], r["pgn"])
                h = dict(re.findall(r'\[(\w+) "([^"]*)"\]', r["pgn"].split("\n\n", 1)[0]))
                me, them = ("White", "Black") if color == "white" else ("Black", "White")
                num = lambda k: int(h[k]) if h.get(k, "").isdigit() else None
                games[r["id"]] = {"id": r["id"], "result": r["result"], "played_at": r["played_at"],
                                  "time_class": r["time_class"], "opponent": h.get(them, "?"),
                                  "my_elo": num(me + "Elo"), "opp_elo": num(them + "Elo")}
                seen = set()
                for ply, ph in enumerate(hash_cache[r["id"]]):
                    if ph not in seen:  # a position repeated within one game counts once
                        seen.add(ph)
                        at.setdefault(ph, []).append((r["id"], ply))
            tree_index[color] = (stamp, {"games": games, "at": at})
        return tree_index[color][1]

    @app.get("/api/reps/info")
    def reps_info(side: str, moves: str):
        """Where your games (as `side`) left this line, and the opponent moves
        that leave it (from your games and the opening book)."""
        from .book import popularity, positions
        line = moves.split()
        mine = (lambda i: i % 2 == 0) if side == "white" else (lambda i: i % 2 == 1)
        left: dict[tuple, dict] = {}
        opp: dict[int, dict[str, int]] = {}
        followed = 0
        for r in conn().execute("SELECT id, pgn FROM games WHERE user_color = ?", (side,)):
            sans = game_sans(r["id"], r["pgn"])
            i = 0
            while i < len(line) and i < len(sans) and sans[i] == line[i]:
                i += 1
            if i < 2:  # never entered this opening
                continue
            followed += 1
            if i >= len(line) or i >= len(sans):
                continue
            if mine(i):
                e = left.setdefault((i, sans[i]), {"ply": i, "played": sans[i], "games": []})
                e["games"].append(r["id"])
            else:
                opp.setdefault(i, {}).setdefault(sans[i], 0)
                opp[i][sans[i]] += 1
        book, b, alts = positions(), chess.Board(), {}
        for i, san in enumerate(line):
            if not mine(i) and i >= 1:
                cands = {s: {"san": s, "games": n, "book": None} for s, n in opp.get(i, {}).items()}
                for mv in b.legal_moves:
                    s = b.san(mv)
                    b.push(mv)
                    if s != san and b.epd() in book:
                        cands.setdefault(s, {"san": s, "games": 0, "book": None})["book"] = book[b.epd()]
                    b.pop()
                # moves your opponents played first, then the most-studied book moves
                ranked = sorted(cands.values(), key=lambda c: (-c["games"], -popularity(line[:i] + [c["san"]])))
                if ranked:
                    alts[i] = ranked[:3]
            b.push_san(san)
        return {"followed": followed,
                "you_left": sorted(({**e, "count": len(e["games"]), "games": e["games"][:5]}
                                    for e in left.values()), key=lambda e: -e["count"]),
                "opp_alts": alts}

    @app.get("/api/tree")
    def tree(color: str, moves: str = ""):
        """Your games as `color` that reach this position (however they got there), the moves
        played next with your results and engine-checked mistakes, and the games themselves."""
        from .book import positions
        line = moves.split()
        b = chess.Board()
        try:
            for s in line:
                b.push_san(s)
        except ValueError:
            raise HTTPException(400, "illegal moves")
        c, idx = conn(), game_index(color)
        hits = idx["at"].get(chess.polyglot.zobrist_hash(b), [])
        yours = (b.turn == chess.WHITE) == (color == "white")  # whose move comes next
        bad = ("mistake", "blunder")
        evals: dict[str, dict[int, dict]] = {}  # your engine-checked moves, per game
        for i in range(0, len(hits), 500):
            part = [g for g, _ in hits[i:i + 500]]
            for r in c.execute("SELECT game_id, ply, san, best_san, loss, verdict, theme FROM move_evals "
                               f"WHERE mine = 1 AND game_id IN ({','.join('?' * len(part))})", part):
                evals.setdefault(r["game_id"], {})[r["ply"]] = dict(r)
        zero = lambda: {"games": 0, "win": 0, "draw": 0, "loss": 0}
        here, vs = zero(), {"higher": zero(), "lower": zero()}
        kids: dict[str, dict] = {}
        listed, errors, flawed = [], {}, []
        for gid, ply in hits:
            g, sans, ev = idx["games"][gid], sans_cache[gid], evals.get(gid)
            res = g["result"]
            here["games"] += 1
            here[res] += 1
            if g["my_elo"] and g["opp_elo"]:
                grp = vs["higher" if g["opp_elo"] > g["my_elo"] else "lower"]
                grp["games"] += 1
                grp[res] += 1
            if ply < len(sans):
                k = kids.setdefault(sans[ply], {"san": sans[ply], **zero(), "evaluated": 0, "cp": 0, "bad": 0})
                k["games"] += 1
                k[res] += 1
                if yours and ev and ply in ev:
                    k["evaluated"] += 1
                    k["cp"] += ev[ply]["loss"]
                    k["bad"] += ev[ply]["verdict"] in bad
            # the first mistake you made from here on in this game
            err = next((ev[p] for p in sorted(ev) if p >= ply and ev[p]["verdict"] in bad), None) if ev else None
            if err:
                flawed.append(err["ply"] // 2 + 1)
                e = errors.setdefault((err["ply"], err["san"], err["best_san"]),
                                      {"ply": err["ply"], "san": err["san"], "best_san": err["best_san"],
                                       "theme": err["theme"], "count": 0, "total_loss": 0})
                e["count"] += 1
                e["total_loss"] += err["loss"]
            listed.append({k: g[k] for k in ("id", "result", "played_at", "time_class", "opponent", "opp_elo")}
                          | {"ply": ply, "reviewed": bool(ev),
                             "error": {k: err[k] for k in ("ply", "san", "best_san", "verdict", "loss")}
                             if err else None})
        book = positions()
        for k in kids.values():
            mv = b.parse_san(k["san"])
            k["uci"] = mv.uci()
            b.push(mv)
            k["opening"] = book.get(b.epd()) or None
            b.pop()
            k["cp_loss"] = round(k.pop("cp") / k["evaluated"]) if k["evaluated"] else None
        themes: dict[str, int] = {}
        for e in errors.values():
            if e["theme"]:
                themes[e["theme"]] = themes.get(e["theme"], 0) + e["count"]
        repeats = sorted(errors.values(), key=lambda e: (-e["count"], -e["total_loss"]))[:3]
        flawed.sort()
        listed.sort(key=lambda g: -(g["played_at"] or 0))
        return {"fen": b.fen(), "opening": book.get(b.epd()) or None, **here, "yours": yours,
                "kids": sorted(kids.values(), key=lambda k: -k["games"]),
                "vs_higher": vs["higher"], "vs_lower": vs["lower"],
                "trouble": {"reviewed": sum(1 for g, _ in hits if g in evals), "flawed": len(flawed),
                            "median_move": flawed[len(flawed) // 2] if flawed else None,
                            "themes": sorted(themes.items(), key=lambda t: -t[1])[:3],
                            "repeats": [{k: v for k, v in e.items() if k != "total_loss"}
                                        | {"avg_loss": round(e["total_loss"] / e["count"])} for e in repeats]},
                "game_list": listed[:40]}

    book_cache: dict[str, list[tuple[int, str]]] = {}

    def game_book(gid: str, pgn: str) -> list[tuple[int, str]]:
        """(ply, name) for every named book position this game passed through."""
        if gid not in book_cache:
            from .book import positions
            book, b, out = positions(), chess.Board(), []
            for i, san in enumerate(game_sans(gid, pgn)):
                b.push_san(san)
                name = book.get(b.epd())
                if name is None:  # left the book
                    break
                if name:
                    out.append((i + 1, name))
            book_cache[gid] = out
        return book_cache[gid]

    @app.get("/api/tree/openings")
    def tree_openings(color: str):
        """Named openings your games as `color` reached, with your results and the usual moves."""
        found: dict[str, dict] = {}
        for r in conn().execute("SELECT id, pgn, result FROM games WHERE user_color = ?", (color,)):
            sans, first = game_sans(r["id"], r["pgn"]), {}
            for ply, name in game_book(r["id"], r["pgn"]):
                first.setdefault(name, ply)  # a name can span several moves: count the game once
            for name, ply in first.items():
                e = found.setdefault(name, {"name": name, "games": 0, "win": 0, "draw": 0,
                                            "loss": 0, "lines": {}})
                e["games"] += 1
                e[r["result"]] += 1
                line = " ".join(sans[:ply])
                e["lines"][line] = e["lines"].get(line, 0) + 1
        out = []
        for e in found.values():
            e["moves"] = max(e.pop("lines").items(), key=lambda kv: kv[1])[0]  # most common move order
            out.append(e)
        return sorted(out, key=lambda e: -e["games"])

    @app.get("/api/reps/mine")
    def reps_mine():
        """Your repertoire (★ moves from game review) as rep lines."""
        import hashlib
        from .book import positions
        book = positions()
        rows = [dict(r) for r in conn().execute("SELECT color, line, move_san FROM repertoire")]
        lines = [(r["color"], (r["line"] or "").split() + [r["move_san"]]) for r in rows]
        out = []
        for color, mv in lines:
            if any(c == color and len(o) > len(mv) and o[:len(mv)] == mv for c, o in lines):
                continue  # a longer line already covers this one
            b, name = chess.Board(), ""
            for s in mv:
                b.push_san(s)
                name = book.get(b.epd()) or name
            mine_ply = lambda i: (i % 2 == 0) == (color == "white")
            out.append({
                "id": "mine-" + hashlib.sha1((color + " ".join(mv)).encode()).hexdigest()[:8],
                "name": f"{name or 'Your line'}: …{' '.join(mv[-3:])}", "side": color, "mine": True,
                "moves": [[s, "Your ★ repertoire move." if i == len(mv) - 1
                           else "What you played in that game." if mine_ply(i)
                           else "Your opponent's move in that game."] for i, s in enumerate(mv)]})
        return out

    @app.get("/api/weak")
    def weak():
        from .report import opening_stats, repeat_mistakes
        c = conn()
        q = lambda sql, *a: [dict(r) for r in c.execute(sql, a)]
        bad = "verdict IN ('mistake', 'blunder')"
        today = dt.date.today()
        days = {r["day"]: r for r in q(
            "SELECT day, COUNT(*) AS total, SUM(correct) AS correct FROM drill_log "
            "WHERE day >= ? GROUP BY day", (today - dt.timedelta(days=29)).isoformat())}
        return {
            "openings": opening_stats(c, min_games=3)[:8],
            "reviewed": q("SELECT COUNT(DISTINCT game_id) AS n FROM move_evals")[0]["n"],
            "games": q("SELECT COUNT(*) AS n FROM games")[0]["n"],
            "phases": q(f"SELECT phase, COUNT(DISTINCT game_id) AS games, COUNT(*) AS moves, "
                        f"SUM({bad}) AS bad, ROUND(AVG(loss)) AS avg_loss FROM move_evals "
                        f"WHERE mine = 1 AND verdict != 'book' GROUP BY phase"),
            "themes": q(f"SELECT theme, COUNT(*) AS n FROM move_evals WHERE mine = 1 AND {bad} "
                        f"GROUP BY theme ORDER BY n DESC"),
            "clock": q(f"SELECT clock < 30 AS low, COUNT(*) AS moves, SUM({bad}) AS bad "
                       f"FROM move_evals WHERE mine = 1 AND verdict != 'book' AND clock IS NOT NULL GROUP BY low"),
            "repeats": repeat_mistakes(c, 10),
            "history": [{"day": (today - dt.timedelta(days=i)).isoformat(),
                         **{k: (days.get((today - dt.timedelta(days=i)).isoformat()) or {}).get(k, 0)
                            for k in ("total", "correct")}} for i in range(29, -1, -1)],
            "streak": _streak(c, today),
        }

    return app
