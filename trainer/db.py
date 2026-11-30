"""SQLite storage: games, cached engine evals, mistakes and drill cards."""
import os
import shutil
import sqlite3
import sys
from pathlib import Path

# One database for the browser version and the desktop app. On Windows and macOS it lives
# in the user's profile (the app's own folder may be read-only); elsewhere in the current folder.
if os.name == "nt":
    DEFAULT_DB = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ChessTrainer" / "trainer.db"
elif sys.platform == "darwin":
    DEFAULT_DB = Path.home() / "Library" / "Application Support" / "ChessTrainer" / "trainer.db"
else:
    DEFAULT_DB = Path("trainer.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS games (
    id          TEXT PRIMARY KEY,          -- e.g. 'lichess:abcd1234'
    site        TEXT NOT NULL,             -- lichess | chesscom | pgn
    username    TEXT NOT NULL,             -- the player we're training
    user_color  TEXT NOT NULL,             -- white | black
    result      TEXT NOT NULL,             -- win | loss | draw (user's POV)
    eco         TEXT,
    opening     TEXT,
    time_class  TEXT,
    played_at   INTEGER,                   -- unix seconds
    pgn         TEXT NOT NULL,
    analysed    INTEGER NOT NULL DEFAULT 0
);

-- Engine results cached per position (EPD, no move counters) so that
-- transpositions and repeated openings are only analysed once.
CREATE TABLE IF NOT EXISTS evals (
    fen    TEXT NOT NULL,
    depth  INTEGER NOT NULL,
    lines  TEXT NOT NULL,                  -- JSON [{"uci":..,"cp":..}] side-to-move POV
    PRIMARY KEY (fen, depth)
);

CREATE TABLE IF NOT EXISTS mistakes (
    game_id   TEXT NOT NULL REFERENCES games(id),
    ply       INTEGER NOT NULL,
    fen       TEXT NOT NULL,
    played    TEXT NOT NULL,               -- SAN of the move played
    best      TEXT NOT NULL,               -- SAN of engine best move
    cp_loss   INTEGER NOT NULL,
    PRIMARY KEY (game_id, ply)
);

CREATE TABLE IF NOT EXISTS cards (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fen         TEXT NOT NULL UNIQUE,      -- full FEN to set the board up
    color       TEXT NOT NULL,             -- side the user plays
    best_uci    TEXT NOT NULL,
    best_san    TEXT NOT NULL,
    accepted    TEXT NOT NULL,             -- JSON list of UCI moves also accepted
    played_san  TEXT NOT NULL,             -- the mistake you made
    cp_loss     INTEGER NOT NULL,
    opening     TEXT,
    line        TEXT,                      -- SAN moves leading to the position
    occurrences INTEGER NOT NULL DEFAULT 1,
    -- SM-2 state
    ease        REAL NOT NULL DEFAULT 2.5,
    interval    INTEGER NOT NULL DEFAULT 0, -- days
    reps        INTEGER NOT NULL DEFAULT 0,
    lapses      INTEGER NOT NULL DEFAULT 0,
    due         TEXT NOT NULL               -- ISO date
);
CREATE INDEX IF NOT EXISTS cards_due ON cards(due);

-- Full-game review: one row per move (both sides), filled on demand or by sync.
CREATE TABLE IF NOT EXISTS move_evals (
    game_id   TEXT NOT NULL REFERENCES games(id),
    ply       INTEGER NOT NULL,
    mine      INTEGER NOT NULL,            -- 1 = the user's move
    san       TEXT NOT NULL,
    uci       TEXT NOT NULL,
    fen       TEXT NOT NULL,               -- position AFTER the move
    eval      INTEGER NOT NULL,            -- cp after the move, mover's POV
    loss      INTEGER NOT NULL,            -- cp worse than the engine's best
    best_san  TEXT,
    best_uci  TEXT,
    verdict   TEXT,                        -- good | inaccuracy | mistake | blunder (user only)
    theme     TEXT,                        -- rough mistake type (user mistakes only)
    phase     TEXT NOT NULL,               -- opening | middlegame | endgame
    clock     REAL,                        -- mover's seconds left after the move
    best_why  TEXT,                        -- what the best move does, in words
    reply_san TEXT,                        -- opponent's best answer to the move played
    reply_why TEXT,
    pv        TEXT,                        -- engine line after the best move (SAN)
    book      TEXT,                        -- opening name if this is a book move, else NULL
    PRIMARY KEY (game_id, ply)
);

-- Moves you've chosen to play; leaving them in a game makes a drill card.
CREATE TABLE IF NOT EXISTS repertoire (
    fen       TEXT PRIMARY KEY,            -- EPD of the position, your move to play
    color     TEXT NOT NULL,
    move_uci  TEXT NOT NULL,
    move_san  TEXT NOT NULL,
    line      TEXT                         -- SAN moves leading here
);

CREATE TABLE IF NOT EXISTS drill_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id  INTEGER NOT NULL,
    day      TEXT NOT NULL,                -- ISO date
    correct  INTEGER NOT NULL
);
"""


def connect(path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    if Path(path) == DEFAULT_DB and not DEFAULT_DB.exists():
        DEFAULT_DB.parent.mkdir(parents=True, exist_ok=True)
        if DEFAULT_DB != Path("trainer.db") and Path("trainer.db").exists():
            shutil.copy2("trainer.db", DEFAULT_DB)  # first run after the move: bring old data along
    # timeout: background sync and page requests write to the same file
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(move_evals)")}
    if "pv" not in cols:  # reviews made before move explanations existed: redo them
        conn.execute("DROP TABLE move_evals")
        conn.executescript(SCHEMA)
    elif "book" not in cols:  # added with the opening book; filled by book.apply_to_reviews
        conn.execute("ALTER TABLE move_evals ADD COLUMN book TEXT")
    return conn


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
