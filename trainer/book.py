"""Opening book: the named lines from Lichess's chess-openings database (CC0),
bundled in trainer/book/*.tsv. A move is a "book move" while every position so
far is part of some named line; book moves are theory, never mistakes."""
import io
from functools import lru_cache
from pathlib import Path

import chess
import chess.pgn

BOOK_DIR = Path(__file__).parent / "book"
# The book also names known-bad lines (Damiano, Blackburne-Shilling...). A book move
# that loses this much is still flagged, so real mistakes don't hide behind a name.
DUBIOUS_CP = 100  # mainline theory rarely costs more than ~0.8 at our depth


@lru_cache(maxsize=1)
def positions() -> dict:
    """EPD -> opening name ('' for positions only passed through on the way)."""
    out: dict[str, str] = {}
    for f in sorted(BOOK_DIR.glob("*.tsv")):
        for line in f.read_text(encoding="utf-8").splitlines()[1:]:
            _, name, pgn = line.split("\t")
            board = chess.Board()
            for san in pgn.split():
                if san[0].isdigit():  # move numbers like "1." or "3..."
                    continue
                board.push_san(san)
                out.setdefault(board.epd(), "")
            out[board.epd()] = name
    return out


@lru_cache(maxsize=1)
def lines() -> list[tuple]:
    """Every named book line as a tuple of SAN moves."""
    return [tuple(s for s in line.split("\t")[2].split() if not s[0].isdigit())
            for f in sorted(BOOK_DIR.glob("*.tsv"))
            for line in f.read_text(encoding="utf-8").splitlines()[1:]]


def popularity(prefix: list[str]) -> int:
    """How many named book lines start with these moves: a rough measure of how often it's played."""
    p, n = tuple(prefix), len(prefix)
    return sum(1 for l in lines() if l[:n] == p)


def book_names(game: chess.pgn.Game) -> list[str]:
    """Opening name for each leading book ply of the game (stops at the first
    move that leaves the book). Unnamed in-between positions inherit the last name."""
    book, board, names, name = positions(), game.board(), [], ""
    for move in game.mainline_moves():
        board.push(move)
        if board.epd() not in book:
            break
        name = book[board.epd()] or name
        names.append(name)
    return names


def is_book_move(board: chess.Board, move: chess.Move) -> bool:
    b = board.copy(stack=False)
    b.push(move)
    return b.epd() in positions()


def apply_to_reviews(conn) -> None:
    """One-off: mark book moves in reviews and remove drill cards made from
    book moves (reviews and drills made before the book existed)."""
    from .db import get_meta, set_meta
    if get_meta(conn, "book_v1"):
        return
    for (gid,) in conn.execute("SELECT DISTINCT game_id FROM move_evals").fetchall():
        pgn = conn.execute("SELECT pgn FROM games WHERE id = ?", (gid,)).fetchone()[0]
        for ply, name in enumerate(book_names(chess.pgn.read_game(io.StringIO(pgn)))):
            conn.execute("UPDATE move_evals SET book = ?, "
                         "theme = CASE WHEN loss < ? THEN NULL ELSE theme END, "
                         "verdict = CASE WHEN mine = 1 AND loss < ? THEN 'book' ELSE verdict END "
                         "WHERE game_id = ? AND ply = ?", (name, DUBIOUS_CP, DUBIOUS_CP, gid, ply))
    for card in conn.execute("SELECT id, fen, played_san FROM cards WHERE cp_loss < ?",
                             (DUBIOUS_CP,)).fetchall():
        board = chess.Board(card["fen"])
        try:
            move = board.parse_san(card["played_san"])
        except ValueError:
            continue
        if is_book_move(board, move):
            conn.execute("DELETE FROM cards WHERE id = ?", (card["id"],))
            conn.execute("DELETE FROM mistakes WHERE fen = ? AND played = ?",
                         (board.epd(), card["played_san"]))
    set_meta(conn, "book_v1", 1)
    conn.commit()
