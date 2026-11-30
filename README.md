# Chess opening trainer

Pulls your Chess.com games, finds the openings where you drop the most points,
and turns the moves you got wrong into spaced-repetition drills on a board in
your browser.

![Game review: a mistake explained, with best-move arrow, eval graph and clocks](docs/images/review.png)

## Download (no setup)

Get the latest version from the [Releases page](https://github.com/LewisHyett/Chess-Trainer/releases/latest):

- **Windows:** `ChessTrainer-Windows.exe`. Double-click it. If Windows says "Windows protected
  your PC", click **More info → Run anyway** (the app isn't code-signed).
- **Mac (Apple Silicon):** `ChessTrainer-macOS.zip`. Unzip, drag **Chess Trainer** to Applications
  and open it. The first time, macOS blocks it: go to **System Settings → Privacy & Security**
  and click **Open Anyway**.

Stockfish is included, so there's nothing else to install. Every push to `main` that
changes code builds both downloads and publishes a new release (`v1.0.N`), see
[.github/workflows/release.yml](.github/workflows/release.yml). Pushing your own tag
such as `v2.0.0` releases under that name instead.

## Run from source

### What you need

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

## Windows app

Download **ChessTrainer-Windows.exe** from the Releases page (see Download above):
a single file you can copy anywhere and double-click. The trainer opens in its own
window, with Stockfish included. It keeps itself up to date: when a newer release is
out it downloads it in the background, and the new version starts the next time you
open the app (hover the **?** button to see your version). To build your own, click "Run workflow" on the
repository's Actions tab and download the files from that run. To try changes before
pushing them, double-click **`Test app.bat`**: it opens the same window from the code in
this folder (needs a `.venv` with `pip install -r requirements.txt pywebview`).

On Windows the app and the browser version share one database,
`%LOCALAPPDATA%\ChessTrainer\trainer.db` (an old `trainer.db` in the project folder is
copied there the first time). Opening reps progress and the theme and sound settings
are stored there too.

## In the browser (easiest)

Double-click **`Open trainer.bat`** (or run `python -m trainer serve`). The browser
opens by itself, and new Chess.com games are fetched and analysed in the background
each time it starts. Analysis takes about 3 seconds a game, so only your newest 600
games are used: change this under "Your games" on the Drills page (0 = every game).
The pages:

### Drills

Positions from your games where you went wrong, on a spaced-repetition schedule.
Find the move you should have played. Buttons to get new games, analyse, or import a PGN.

![Drills page](docs/images/drills.png)

### Opening reps

Learn the main line of 9 popular openings, 10 moves deep. Each rep starts from
move 1; one new move is explained per rep. The hint highlights the piece to move.

- **Review schedule:** a learned line comes back after 1, 3, 7, 21 and 60 days
  (a slip resets it to tomorrow). Due lines are listed first and linked from Drills.
- **Your games:** shows where your own games left the line, with a button to drill that move.
- **Sidelines:** your opponent leaves the line (moves from your games and the opening
  book); find a good answer and Stockfish judges it.
- **Your repertoire:** moves saved with ★ in game review become lines you can rep.
- **Weak spots:** moves you miss turn red in the move strip; "Practise your weakest
  move" runs just that part of the line.
- **After the line:** a short plan for the middlegame and "Play on vs Stockfish".

![Opening reps page](docs/images/reps.png)

### Review a game

Every move with best-move arrows, an eval bar and graph, clock times, mistake
types, "add to drills", repertoire buttons, and play-on vs Stockfish. The
screenshot at the top of this page shows a review. The **Analysis board** button
lets you explore any position without saving anything.

### Weak areas

Worst openings, mistakes by game stage and type, time trouble, repeated
mistakes, drill history and your repertoire, with a short "what to work on" list.

![Weak areas page](docs/images/weak.png)

Everything works offline once installed (the board libraries are bundled).

## Day to day

Run `sync` to fetch new games and analyse them in one step. Only new games
are downloaded and analysed, so it's quick:

```bash
python -m trainer sync --chesscom YOUR_USERNAME
```

Put that in Windows Task Scheduler or cron to run daily, then open the drill
page whenever you like.

## Example output

`python -m trainer report` ranks your openings by points lost and lists repeated mistakes:

```
109 games, 252 drill cards

Openings costing you the most points (min 3 games):
Colour  Opening                                       G    W    D    L  Score   Lost
black   Caro Kann Defense                            16    5    1   10    34%    2.5
white   Scandinavian Defense Mieses                   4    1    0    3    25%    1.0
white   Caro Kann Defense                             3    1    1    1    50%    0.0
black   Van t Kruijs                                  3    2    0    1    67%   -0.5
white   Queens Pawn Opening                           3    2    0    1    67%   -0.5

Mistakes you keep repeating:
  x2  white  after 1.e4 e5 2.Nf3 Bc5
        you played Bb5, better was Nxe5 (-168 cp)  [Kings Pawn Opening Kings Knight Variation]
```

`python -m trainer tree --color black --start "e4 c6"` shows how each branch of
an opening goes for you:

```
Your games as black after 1.e4 c6 (branches with 2+ games, score = your points %):

2.d4                                 4 games   62%  (W2 D1 L1)
  2...d5                             4 games   62%  (W2 D1 L1)
    3.e5                             2 games   25%  (W0 D1 L1)
      3...Bf5                        2 games   25%  (W0 D1 L1)
2.Nf3                                3 games    0%  (W0 D0 L3)  <-- weak
  2...d5                             3 games    0%  (W0 D0 L3)  <-- weak
2.Bc4                                2 games    0%  (W0 D0 L2)
  2...d5                             2 games    0%  (W0 D0 L2)
    3.exd5                           2 games    0%  (W0 D0 L2)
      3...cxd5                       2 games    0%  (W0 D0 L2)
```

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
