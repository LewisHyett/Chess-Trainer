"""Find the openings that cost you the most points, and your repeat mistakes."""
import io

import chess.pgn


def _node():
    return {"games": 0, "win": 0, "draw": 0, "loss": 0, "kids": {}}


def opening_tree(conn, color: str, max_plies: int = 10) -> dict:
    """Tree of the actual moves in your games as `color`, with W/D/L per branch."""
    root = _node()
    for r in conn.execute("SELECT result, pgn FROM games WHERE user_color = ?", (color,)):
        game = chess.pgn.read_game(io.StringIO(r["pgn"]))
        if game is None:
            continue
        board, node = game.board(), root
        node["games"] += 1
        node[r["result"]] += 1
        for ply, move in enumerate(game.mainline_moves()):
            if ply >= max_plies:
                break
            san = board.san(move)
            board.push(move)
            node = node["kids"].setdefault(san, _node())
            node["games"] += 1
            node[r["result"]] += 1
    return root


def print_tree(conn, color: str, max_plies: int = 10, min_games: int = 2,
               start: str = ""):
    node, path = opening_tree(conn, color, max_plies), start.split()
    for san in path:
        if san not in node["kids"]:
            print(f"No {color} games reach {format_line(start)}")
            return
        node = node["kids"][san]
    print(f"\nYour games as {color}" + (f" after {format_line(start)}" if path else "")
          + f" (branches with {min_games}+ games, score = your points %):\n")

    def walk(n, ply, depth):
        for san, k in sorted(n["kids"].items(), key=lambda kv: -kv[1]["games"]):
            if k["games"] < min_games:
                continue
            num = f"{ply // 2 + 1}." if ply % 2 == 0 else f"{ply // 2 + 1}..."
            score = (k["win"] + 0.5 * k["draw"]) / k["games"]
            flag = "  <-- weak" if score < 0.4 and k["games"] >= 3 else ""
            label = "  " * depth + num + san
            print(f"{label:34} {k['games']:>3} games  {score:>4.0%}  "
                  f"(W{k['win']} D{k['draw']} L{k['loss']}){flag}")
            walk(k, ply + 1, depth + 1)

    walk(node, len(path), 0)
    print()


def _family(name: str | None) -> str:
    if not name:
        return "Unknown"
    # Lichess: "Sicilian Defense: Najdorf Variation" -> "Sicilian Defense"
    # Chess.com names have no colon: cut after the first "Defense"/"Opening"/... word
    # ("Caro-Kann Defense Advance Variation" -> "Caro-Kann Defense"), else 3 words.
    if ":" in name:
        return name.split(":", 1)[0].strip()
    words = name.split()
    for i, w in enumerate(words):
        if w in ("Defense", "Defence", "Opening", "Game", "Gambit", "Attack", "System"):
            return " ".join(words[:i + 1])
    return " ".join(words[:3])


def opening_stats(conn, min_games: int = 3, detailed: bool = False) -> list[dict]:
    rows = conn.execute("SELECT user_color, opening, result FROM games").fetchall()
    groups: dict[tuple, dict] = {}
    for r in rows:
        name = (r["opening"] or "Unknown") if detailed else _family(r["opening"])
        g = groups.setdefault((r["user_color"], name),
                              {"color": r["user_color"], "opening": name,
                               "games": 0, "win": 0, "draw": 0, "loss": 0})
        g["games"] += 1
        g[r["result"]] += 1

    out = []
    for g in groups.values():
        if g["games"] < min_games:
            continue
        points = g["win"] + 0.5 * g["draw"]
        g["score"] = points / g["games"]
        # Points dropped vs. a 50% baseline: rewards fixing frequent, bad openings.
        g["pain"] = g["games"] * 0.5 - points
        out.append(g)
    return sorted(out, key=lambda g: g["pain"], reverse=True)


def format_line(line: str | None) -> str:
    if not line:
        return "(start)"
    out = []
    for i, san in enumerate(line.split()):
        out.append(f"{i // 2 + 1}.{san}" if i % 2 == 0 else san)
    return " ".join(out)


def repeat_mistakes(conn, limit: int = 10) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT id, opening, color, line, played_san, best_san, cp_loss, occurrences
           FROM cards WHERE occurrences > 1 AND played_san != best_san ORDER BY occurrences DESC, cp_loss DESC LIMIT ?""", (limit,))]


def print_report(conn, min_games: int = 3, detailed: bool = False, top: int = 10):
    total = conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
    cards = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    print(f"\n{total} games, {cards} drill cards\n")

    stats = opening_stats(conn, min_games, detailed)
    print(f"Openings costing you the most points (min {min_games} games):")
    print(f"{'Colour':6}  {'Opening':42} {'G':>4} {'W':>4} {'D':>4} {'L':>4} {'Score':>6} {'Lost':>6}")
    for g in stats[:top]:
        print(f"{g['color']:6}  {g['opening'][:42]:42} {g['games']:>4} {g['win']:>4} "
              f"{g['draw']:>4} {g['loss']:>4} {g['score']:>6.0%} {g['pain']:>6.1f}")

    reps = repeat_mistakes(conn, top)
    if not reps:
        print("\nNo repeated mistakes yet: you haven't gone wrong in the same position twice.")
    else:
        print("\nMistakes you keep repeating:")
        for m in reps:
            print(f"  x{m['occurrences']}  {m['color']:5}  after {format_line(m['line'])}")
            print(f"        you played {m['played_san']}, better was {m['best_san']} "
                  f"(-{m['cp_loss']} cp)  [{m['opening'] or '?'}]")
    print()
