"""Replay the opening phase of each game, evaluate with Stockfish, record
mistakes, and turn them into drill cards.

All scores are centipawns from the side-to-move's point of view, clamped to
+/-CLAMP so that "already winning/losing" positions don't produce huge losses.
"""
import datetime as dt
import glob
import json
import io
import os
import shutil
import subprocess
import sys

import chess
import chess.engine
import chess.pgn

from .book import DUBIOUS_CP, book_names, is_book_move

CLAMP = 1000
MATE = 10000
# Newest games first; imported PGN games have no date and count as newest
NEWEST_FIRST = "played_at IS NULL DESC, played_at DESC, rowid DESC"


def _bundled_stockfish() -> str | None:
    """Stockfish shipped inside the release build (see .github/workflows/release.yml)."""
    base = getattr(sys, "_MEIPASS", None)
    for name in ("stockfish.exe", "stockfish"):
        if base and os.path.isfile(p := os.path.join(base, "stockfish", name)):
            return p
    return None


def find_stockfish(explicit: str | None = None) -> str:
    if explicit is None and (bundled := _bundled_stockfish()):
        return bundled
    for cand in (explicit, shutil.which("stockfish"), "/usr/games/stockfish",
                 "/opt/homebrew/bin/stockfish", "/usr/local/bin/stockfish"):
        if cand and shutil.which(cand):
            return shutil.which(cand)
    # Windows builds (winget, zip download) are named e.g. stockfish-windows-x86-64-avx2.exe
    for d in os.environ.get("PATH", "").split(os.pathsep):
        hits = glob.glob(os.path.join(d, "stockfish*.exe"))
        if hits:
            return hits[0]
    raise SystemExit(
        "Stockfish not found. Install it (Windows: winget install Stockfish.Stockfish, "
        "then open a new terminal) or pass --stockfish C:\\path\\to\\stockfish.exe"
    )


def _clamp(cp: int) -> int:
    return max(-CLAMP, min(CLAMP, cp))


class Evaluator:
    """Stockfish wrapper with a persistent per-position cache in SQLite."""

    def __init__(self, conn, engine_path: str, depth: int, multipv: int = 3,
                 threads: int = 2, hash_mb: int = 128):
        self.conn, self.depth, self.multipv = conn, depth, multipv
        self.engine_args = engine_path, {"Threads": threads, "Hash": hash_mb}
        self.engine = None    # started on the first cache miss
        self.hits = self.misses = 0
        self.want_pv = False  # review asks for the engine line; old cache entries lack it
        self.store = True     # False: analyse without saving (free analysis board)

    def close(self):
        if self.engine:
            self.engine.quit()

    def lines(self, board: chess.Board) -> list[dict]:
        """Top moves for the side to move: [{"uci": str, "cp": int}, ...]."""
        if board.is_checkmate():
            return [{"uci": None, "cp": -MATE}]
        if board.is_game_over():
            return [{"uci": None, "cp": 0}]

        key = board.epd()
        row = self.conn.execute(
            "SELECT lines FROM evals WHERE fen = ? AND depth >= ? "
            "ORDER BY depth DESC LIMIT 1", (key, self.depth)).fetchone()
        if row:
            cached = json.loads(row["lines"])
            enough = len(cached) >= min(self.multipv, board.legal_moves.count())
            if enough and (not self.want_pv or not cached or "pv" in cached[0]):
                self.hits += 1
                return cached

        self.misses += 1
        if self.engine is None:
            path, options = self.engine_args
            # No console window per engine start (the Windows app has no console to share)
            no_window = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            self.engine = chess.engine.SimpleEngine.popen_uci(path, **no_window)
            self.engine.configure(options)
        infos = self.engine.analyse(board, chess.engine.Limit(depth=self.depth),
                                    multipv=self.multipv)
        out = []
        for info in infos:
            if "pv" not in info:
                continue
            cp = info["score"].pov(board.turn).score(mate_score=MATE)
            out.append({"uci": info["pv"][0].uci(), "cp": cp,
                        "pv": [m.uci() for m in info["pv"][:6]]})
        if self.store:
            self.conn.execute(
                "INSERT OR REPLACE INTO evals(fen, depth, lines) VALUES (?, ?, ?)",
                (key, self.depth, json.dumps(out)))
            # save now: holding the write lock for a whole game blocks drill answers
            self.conn.commit()
        return out


def _upsert_card(conn, board, color, best_uci, accepted, played_san, cp_loss,
                 opening, line_san, seen=1):
    """seen=1: the mistake happened in a game (counts as a repeat); 0: added by hand."""
    best_san = board.san(chess.Move.from_uci(best_uci))
    today = dt.date.today().isoformat()
    existing = conn.execute("SELECT id, cp_loss FROM cards WHERE fen = ?",
                            (board.fen(),)).fetchone()
    if existing:
        conn.execute(
            "UPDATE cards SET occurrences = occurrences + ?, "
            "cp_loss = MAX(cp_loss, ?), due = MIN(due, ?) WHERE id = ?",
            (seen, cp_loss, today, existing["id"]))  # repeat mistake -> due again now
    else:
        conn.execute(
            """INSERT INTO cards (fen, color, best_uci, best_san, accepted,
                   played_san, cp_loss, opening, line, due)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (board.fen(), color, best_uci, best_san, json.dumps(accepted),
             played_san, cp_loss, opening, " ".join(line_san), today))


def win_chance(cp: int) -> float:
    """0..1 chance of winning from the mover's side (Lichess's formula)."""
    import math
    return 1 / (1 + math.exp(-0.00368208 * cp))


def _verdict(before_cp: int, after_cp: int) -> str:
    """Judge by how much the move cut your winning chances, not raw pawns:
    dropping 0.7 pawns at +8.5 changes nothing, at 0.0 it matters."""
    drop = win_chance(before_cp) - win_chance(after_cp)
    if drop >= 0.30: return "blunder"
    if drop >= 0.20: return "mistake"
    if drop >= 0.10: return "inaccuracy"
    return "good"


NAMES = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
         chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}
CENTRE = {chess.C4, chess.D4, chess.E4, chess.C5, chess.D5, chess.E5}


def _hanging(board: chess.Board, color: bool) -> set:
    """Squares of `color`'s pieces (not pawns/king) attacked and not defended."""
    return {sq for sq, p in board.piece_map().items()
            if p.color == color and p.piece_type not in (chess.PAWN, chess.KING)
            and board.is_attacked_by(not color, sq) and not board.is_attacked_by(color, sq)}


def describe(board: chess.Board, move: chess.Move, ply: int) -> str:
    """What a move does, in a few plain words. board = position before the move."""
    piece = board.piece_at(move.from_square)
    me = board.turn
    if board.is_castling(move):
        return "castles, getting the king safe and the rook into play"
    after = board.copy()
    after.push(move)
    if after.is_checkmate():
        return "is checkmate"
    parts = []
    if board.is_en_passant(move):
        parts.append("captures a pawn en passant")
    elif (taken := board.piece_at(move.to_square)):
        free = not board.is_attacked_by(not me, move.to_square) or             PIECE_VALUE[taken.piece_type] > PIECE_VALUE[piece.piece_type]
        parts.append(f"{'wins' if free else 'takes'} the {NAMES[taken.piece_type]}")
    if move.promotion:
        parts.append(f"promotes to a {NAMES[move.promotion]}")
    if after.is_check():
        parts.append("gives check")
    targets = [after.piece_at(sq) for sq in after.attacks(move.to_square)]
    targets = [t for t in targets if t and t.color != me and t.piece_type != chess.KING
               and PIECE_VALUE[t.piece_type] >= 3
               and PIECE_VALUE[t.piece_type] > PIECE_VALUE[piece.piece_type] - 1]
    if len(targets) >= 2:
        parts.append("attacks the " + " and the ".join(NAMES[t.piece_type] for t in targets[:2]) + " at once")
    elif targets:
        parts.append(f"attacks the {NAMES[targets[0].piece_type]}")
    saved = _hanging(board, me) - _hanging(after, me) - {move.from_square}
    if saved and not parts:
        parts.append(f"protects the loose {NAMES[board.piece_at(saved.pop()).piece_type]}")
    if not parts and board.is_attacked_by(not me, move.from_square) and piece.piece_type != chess.PAWN             and not after.is_attacked_by(not me, move.to_square):
        parts.append(f"moves the {NAMES[piece.piece_type]} out of danger")
    if not parts:
        home = chess.BB_RANK_1 if me == chess.WHITE else chess.BB_RANK_8
        if piece.piece_type in (chess.KNIGHT, chess.BISHOP) and ply < 24 and \
                chess.BB_SQUARES[move.from_square] & home:
            parts.append(f"develops the {NAMES[piece.piece_type]}")
        elif piece.piece_type == chess.PAWN and move.to_square in CENTRE:
            parts.append("fights for the centre")
        elif piece.piece_type == chess.PAWN:
            parts.append("pushes a pawn to gain space")
        elif piece.piece_type == chess.KING:
            parts.append("moves the king to a safer square")
        else:
            parts.append(f"repositions the {NAMES[piece.piece_type]}")
    return " and ".join(parts)


PIECE_VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5,
               chess.QUEEN: 9, chess.KING: 0}


def _phase(board: chess.Board, ply: int) -> str:
    if ply < 24:  # same 12-move window the drills use
        return "opening"
    heavy = sum(PIECE_VALUE[p.piece_type] for p in board.piece_map().values()
                if p.piece_type != chess.PAWN)
    return "endgame" if heavy <= 26 else "middlegame"  # 62 at the start


def _classify(board: chess.Board, move: chess.Move, best: dict, reply: dict) -> str:
    """Rough label for a mistake. board = position before your move, best = the
    engine's best there, reply = the opponent's best answer to the move you played."""
    if best["cp"] >= MATE - 100:
        return "missed mate"
    if reply["cp"] >= MATE - 100:
        return "allowed mate"
    if reply["uci"]:
        after = board.copy()
        after.push(move)
        r = chess.Move.from_uci(reply["uci"])
        taken = after.piece_at(r.to_square)
        if taken and PIECE_VALUE[taken.piece_type] >= 3:
            return "left a piece hanging"
    if best["uci"]:
        b = chess.Move.from_uci(best["uci"])
        if board.is_capture(b):
            return "missed capture"
        b2 = board.copy()
        b2.push(b)
        targets = [sq for sq in b2.attacks(b.to_square)
                   if (p := b2.piece_at(sq)) and p.color != board.turn
                   and (p.piece_type == chess.KING or PIECE_VALUE[p.piece_type] >= 3)]
        if len(targets) >= 2:
            return "missed fork"
        if b2.is_check():
            return "missed attack"
    return "positional"


def _clock(node) -> float | None:
    try:
        return node.clock()
    except Exception:
        return None


def review_game(conn, engine_path: str, game_id: str, depth: int = 12) -> list[dict]:
    """Every move of one game with the engine's best move, stored in move_evals.
    A game already reviewed comes straight from the database."""
    rows = conn.execute("SELECT * FROM move_evals WHERE game_id = ? ORDER BY ply",
                        (game_id,)).fetchall()
    if rows:
        return [dict(r) for r in rows]
    g = conn.execute("SELECT pgn, user_color FROM games WHERE id = ?", (game_id,)).fetchone()
    game = chess.pgn.read_game(io.StringIO(g["pgn"]))
    user_turn = chess.WHITE if g["user_color"] == "white" else chess.BLACK
    board = game.board()
    out = []
    names = book_names(game)  # leading moves that are opening theory
    ev = Evaluator(conn, engine_path, depth, multipv=1)
    ev.want_pv = True
    try:
        for ply, node in enumerate(game.mainline()):
            move = node.move
            mine = board.turn == user_turn
            best = ev.lines(board)[0]
            board.push(move)
            reply = ev.lines(board)[0]
            board.pop()
            played_cp = -reply["cp"]
            loss = max(0, _clamp(best["cp"]) - _clamp(played_cp))
            in_book = ply < len(names)
            sound = in_book and loss < DUBIOUS_CP  # theory, unless a known-bad named line
            verdict = ("book" if sound else _verdict(best["cp"], played_cp)) if mine else None
            pv, b = [], board.copy()
            for u in best.get("pv", [])[:5]:
                mv = chess.Move.from_uci(u)
                if mv not in b.legal_moves:
                    break
                pv.append(b.san(mv))
                b.push(mv)
            after = board.copy()
            after.push(move)
            r = chess.Move.from_uci(reply["uci"]) if reply["uci"] else None
            m = {"game_id": game_id, "ply": ply, "mine": int(mine),
                 "san": board.san(move), "uci": move.uci(),
                 "eval": _clamp(played_cp), "loss": loss,
                 "best_san": board.san(chess.Move.from_uci(best["uci"])) if best["uci"] else None,
                 "best_uci": best["uci"], "verdict": verdict,
                 "theme": _classify(board, move, best, reply)
                          if verdict not in (None, "good", "book") else None,
                 "book": names[ply] if in_book else None,
                 "phase": _phase(board, ply), "clock": _clock(node),
                 "best_why": describe(board, chess.Move.from_uci(best["uci"]), ply)
                             if best["uci"] else None,
                 "reply_san": after.san(r) if r else None,
                 "reply_why": describe(after, r, ply + 1) if r else None,
                 "pv": " ".join(pv)}
            board.push(move)
            m["fen"] = board.fen()
            out.append(m)
        conn.executemany(
            "INSERT OR REPLACE INTO move_evals (game_id, ply, mine, san, uci, fen, eval, "
            "loss, best_san, best_uci, verdict, theme, phase, clock, best_why, reply_san, "
            "reply_why, pv, book) VALUES (:game_id, :ply, :mine, :san, :uci, :fen, :eval, :loss, "
            ":best_san, :best_uci, :verdict, :theme, :phase, :clock, :best_why, :reply_san, "
            ":reply_why, :pv, :book)", out)
    finally:
        ev.close()
        conn.commit()
    return out


def review_all(conn, engine_path: str, newest: int | None = None, progress=print) -> int:
    """Full review of every game not yet reviewed (feeds the Weak areas page).
    newest: only look at your newest N games."""
    ids = [r[0] for r in conn.execute(
        f"SELECT id, pgn FROM games WHERE id NOT IN (SELECT DISTINCT game_id FROM move_evals) "
        f"AND id IN (SELECT id FROM games ORDER BY {NEWEST_FIRST} LIMIT ?) ORDER BY {NEWEST_FIRST}",
        (newest or -1,))
        # games that ended before a move (e.g. instant resign) never get rows: skip them
        if (g := chess.pgn.read_game(io.StringIO(r[1]))) and g.next()]
    for i, gid in enumerate(ids, 1):
        review_game(conn, engine_path, gid)
        if progress and (i % 5 == 0 or i == len(ids)):
            progress(f"  full review {i}/{len(ids)} games")
    return len(ids)


def position_at(conn, game_id: str, ply: int):
    """(board before move `ply`, SAN line leading to it, game row)."""
    g = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    game = chess.pgn.read_game(io.StringIO(g["pgn"]))
    board, line = game.board(), []
    for i, move in enumerate(game.mainline_moves()):
        if i == ply:
            return board, line, g
        line.append(board.san(move))
        board.push(move)
    raise ValueError("ply out of range")


def card_from_move(conn, game_id: str, ply: int) -> None:
    """Drill card for one reviewed move, answer = the engine's best move."""
    m = conn.execute("SELECT * FROM move_evals WHERE game_id = ? AND ply = ?",
                     (game_id, ply)).fetchone()
    board, line, g = position_at(conn, game_id, ply)
    _upsert_card(conn, board, g["user_color"], m["best_uci"], [m["best_uci"]],
                 m["san"], m["loss"], g["opening"], line, seen=0)
    conn.commit()


def _repertoire_card(conn, board, color, uci, played_san, opening, line, seen=1):
    _upsert_card(conn, board, color, uci, [uci], played_san, 0, opening, line, seen)
    conn.execute("UPDATE cards SET best_uci = ?, best_san = ?, accepted = ? WHERE fen = ?",
                 (uci, board.san(chess.Move.from_uci(uci)), json.dumps([uci]), board.fen()))


def add_repertoire(conn, game_id: str, ply: int, which: str) -> str:
    """Save the best ("best") or played ("played") move here as your repertoire
    move, and make it a drill card."""
    m = conn.execute("SELECT * FROM move_evals WHERE game_id = ? AND ply = ?",
                     (game_id, ply)).fetchone()
    board, line, g = position_at(conn, game_id, ply)
    uci = m["best_uci"] if which == "best" else m["uci"]
    san = board.san(chess.Move.from_uci(uci))
    conn.execute("INSERT OR REPLACE INTO repertoire VALUES (?, ?, ?, ?, ?)",
                 (board.epd(), g["user_color"], uci, san, " ".join(line)))
    _repertoire_card(conn, board, g["user_color"], uci, m["san"], g["opening"], line, seen=0)
    conn.commit()
    return san


def analyse_games(conn, engine_path: str, depth: int = 14, max_plies: int = 24,
                  threshold: int = 80, accept_margin: int = 30,
                  lost_cutoff: int = 250,
                  newest: int | None = None, progress=print) -> dict:
    """newest: only analyse your newest N games (LIMIT -1 = no limit)."""
    games = conn.execute(
        f"SELECT * FROM games WHERE analysed = 0 AND id IN "
        f"(SELECT id FROM games ORDER BY {NEWEST_FIRST} LIMIT ?) ORDER BY played_at",
        (newest or -1,)).fetchall()
    if not games:
        return {"games": 0, "mistakes": 0}

    ev = Evaluator(conn, engine_path, depth)
    n_mistakes = 0
    try:
        for i, g in enumerate(games, 1):
            game = chess.pgn.read_game(io.StringIO(g["pgn"]))
            if game is None:
                conn.execute("UPDATE games SET analysed = 1 WHERE id = ?", (g["id"],))
                continue
            user_turn = chess.WHITE if g["user_color"] == "white" else chess.BLACK
            board = game.board()
            line_san: list[str] = []

            for ply, move in enumerate(game.mainline_moves()):
                if ply >= max_plies:
                    break
                rep = conn.execute("SELECT move_uci FROM repertoire WHERE fen = ?",
                                   (board.epd(),)).fetchone() if board.turn == user_turn else None
                if rep and move.uci() != rep["move_uci"]:
                    # You left your repertoire: drill the move you meant to play.
                    played_san = board.san(move)
                    _repertoire_card(conn, board, g["user_color"], rep["move_uci"],
                                     played_san, g["opening"], line_san)
                    n_mistakes += 1
                    line_san.append(played_san)
                elif board.turn == user_turn:
                    book_move = is_book_move(board, move)
                    before = ev.lines(board)
                    best = before[0]
                    played_san = board.san(move)
                    # Skip positions you were already clearly losing: once the
                    # game is gone, follow-up "mistakes" are noise, not opening prep.
                    if (best["uci"] and move.uci() != best["uci"]
                            and best["cp"] > -lost_cutoff):
                        board.push(move)
                        after = ev.lines(board)
                        board.pop()
                        played_cp = -after[0]["cp"]  # back to user's POV
                        loss = _clamp(best["cp"]) - _clamp(played_cp)
                        if loss >= threshold and not (book_move and loss < DUBIOUS_CP):
                            accepted = [l["uci"] for l in before
                                        if l["uci"] and l["cp"] >= best["cp"] - accept_margin]
                            conn.execute(
                                "INSERT OR IGNORE INTO mistakes VALUES (?,?,?,?,?,?)",
                                (g["id"], ply, board.epd(), played_san,
                                 board.san(chess.Move.from_uci(best["uci"])), loss))
                            _upsert_card(conn, board, g["user_color"], best["uci"],
                                         accepted, played_san, loss, g["opening"],
                                         line_san)
                            n_mistakes += 1
                    line_san.append(played_san)
                else:
                    line_san.append(board.san(move))
                board.push(move)

            conn.execute("UPDATE games SET analysed = 1 WHERE id = ?", (g["id"],))
            conn.commit()
            if progress and (i % 10 == 0 or i == len(games)):
                progress(f"  analysed {i}/{len(games)} games "
                         f"({n_mistakes} mistakes, cache {ev.hits} hit / {ev.misses} new)")
    finally:
        ev.close()
        conn.commit()
    return {"games": len(games), "mistakes": n_mistakes}
