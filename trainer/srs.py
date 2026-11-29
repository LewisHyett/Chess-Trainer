"""SM-2 spaced repetition (the SuperMemo/Anki classic).

Grades: 5 = correct instantly, 4 = correct, 3 = correct but hard,
        <3 = wrong (card resets and comes back today).
"""
import datetime as dt


def schedule(card: dict, grade: int, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    ease, interval, reps, lapses = (card["ease"], card["interval"],
                                    card["reps"], card["lapses"])
    if grade < 3:
        reps, interval, lapses = 0, 0, lapses + 1
    else:
        reps += 1
        if reps == 1:
            interval = 1
        elif reps == 2:
            interval = 3
        else:
            interval = round(interval * ease)
    ease = max(1.3, ease + 0.1 - (5 - grade) * (0.08 + (5 - grade) * 0.02))
    due = today + dt.timedelta(days=interval)
    return {"ease": round(ease, 3), "interval": interval, "reps": reps,
            "lapses": lapses, "due": due.isoformat()}
