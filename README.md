# Chess opening trainer

Pulls your Chess.com games, finds the openings where you drop the most points,
and turns the moves you got wrong into spaced-repetition drills on a board in
your browser.

## What you need

- **Python 3.10+**
- **Stockfish** (free chess engine)
  - Windows: `winget install Stockfish.Stockfish` (or download from https://stockfishchess.org/download/)
  - macOS: `brew install stockfish`
  - Linux: `sudo apt install stockfish`
- Python packages: `pip install -r requirements.txt`

No account or API key is needed: Chess.com's game archive is public.

## Quick start

```bash
cd chess-trainer
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# 1. Download your games (start with the last few months to keep the first run quick)
python -m trainer fetch --chesscom YOUR_USERNAME --max-months 6

# 2. Run Stockfish over the opening phase of each game
python -m trainer analyse

# 3. See which openings are costing you
python -m trainer report

# 4. Drill
python -m trainer serve
#    -> open http://127.0.0.1:8000
```

If Stockfish isn't on your PATH (common on Windows), point to it:
`python -m trainer analyse --stockfish "C:\path\to\stockfish.exe"`

## In the browser (easiest)

Double-click **`Open trainer.bat`** (or run `python -m trainer serve`). The browser
opens by itself, and new Chess.com games are fetched and analysed in the background
each time it starts. The pages:

- **Drills**: positions from your games where you went wrong, on a spaced-repetition
  schedule. Buttons to get new games, analyse, or import a PGN.
- **Opening reps**: learn the main line of 9 popular openings, 10 moves deep. Each rep
  starts from move 1; one new move is explained per rep. Hint button included.
- **Review a game**: every move with best-move arrows, an eval bar and graph, clock
  times, mistake types, "add to drills", repertoire buttons, and play-on vs Stockfish.
- **Weak areas**: worst openings, mistakes by game stage and type, time trouble,
  repeated mistakes, drill history and your repertoire.

Everything works offline once installed (the board libraries are bundled).

## Day to day

Run `sync` to fetch new games and analyse them in one step. Only new games
are downloaded and analysed, so it's quick:

```bash
python -m trainer sync --chesscom YOUR_USERNAME
```

Put that in Windows Task Scheduler or cron to run daily, then open the drill
page whenever you like.

## How it works

| Step | What happens |
|---|---|
| **fetch** | Reads `api.chess.com/pub/player/<you>/games/archives` and each monthly archive, saving standard-chess games with your colour, result and opening (from the `ECO`/`ECOUrl` PGN tags) to `trainer.db`. |
| **analyse** | Replays the first 12 moves (24 plies) of each game. For each of your moves, Stockfish finds the best moves (top 3) and evaluates your move. A loss of 80 centipawns or more is a mistake. Evaluations are cached per position, so openings you play often get faster to analyse. Positions where you were already losing by 2.5+ pawns are skipped as noise. |
| **report** | Groups games by opening family and colour. It ranks them by *points lost compared with a 50% score*, so a frequent, poor opening ranks above a rare disaster. It also lists positions where you've made the same mistake more than once. |
| **drills** | Each mistake becomes a card showing the position, the moves that led to it, and what you played. Any engine move within 30 cp of the best is accepted. Cards are scheduled with SM-2: right answers come back after 1 day, 3 days, then increasingly long gaps; wrong answers come back the same day. Repeating a mistake in a new game makes the card due again immediately. |

## Useful options

```
analyse --depth 16        stronger but slower analysis (default 14)
analyse --plies 30        check further into the opening (default 24 = 12 moves)
analyse --threshold 60    stricter about what counts as a mistake (default 80 cp)
report  --detailed        split by variation, not just opening family
report  --min-games 5     ignore openings you've rarely played
tree    --color black                 your moves branch by branch, W/D/L per move
tree    --color black --start "e4 c6" zoom in on one line (here the Caro-Kann)
```

The drill page has an opening filter: type "Sicilian" to drill just those
positions. Press Enter or Space to go to the next card.

## Files

```
trainer/db.py        SQLite schema
trainer/fetch.py     Chess.com (and Lichess / local PGN) import
trainer/analyse.py   Stockfish analysis, mistake detection, card creation
trainer/report.py    weakest openings + repeat mistakes
trainer/srs.py       SM-2 scheduling
trainer/server.py    FastAPI drill API
trainer/static/      drill page (chessboard.js + chess.js, loaded from CDN)
tests/               end-to-end test with mocked Chess.com responses
```

## Ideas for v2

- Opening-tree view: browse your repertoire move by move, with win rate per branch
- Use FSRS instead of SM-2 for better scheduling
- Drill whole lines (play the full sequence) rather than single positions
- Weight mistakes by rating band or time control

## Credits

Bundled in `trainer/static/vendor/` so the app works offline:
[chessboard.js](https://chessboardjs.com) (MIT), [jQuery](https://jquery.com) (MIT),
[chess.js](https://github.com/jhlywa/chess.js) (BSD-2-Clause), and the chess piece images by
Colin M.L. Burnett from Wikimedia Commons (CC BY-SA 3.0). Opening names and book moves come from
[lichess-org/chess-openings](https://github.com/lichess-org/chess-openings) (CC0), in `trainer/book/`. Analysis uses [Stockfish](https://stockfishchess.org) (GPLv3), installed separately.
