"""Stage a self-contained Datasette snapshot and publish it without replacement."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile


def write_replay(db, windows):
    for window in windows:
        issues = []
        for name, period in (("validation", window.validation), ("test", window.test)):
            if period.reason:
                issues.append(f"{name}: {period.reason}")
        status = ("ok", "partial", "unavailable")[len(issues)]
        db.execute(
            "INSERT INTO replay_windows VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                window.window_id,
                window.validation_start,
                window.test_start,
                window.test_end,
                window.validation.train_events,
                window.validation.events,
                window.test.events,
                window.selected_method,
                status,
                "; ".join(issues) or None,
            ),
        )
        for name, period in (("validation", window.validation), ("test", window.test)):
            db.executemany(
                "INSERT INTO replay_scores VALUES (?,?,?,?,?,?)",
                (
                    (
                        window.window_id,
                        name,
                        method,
                        period.eligible_users,
                        hits,
                        period.reason,
                    )
                    for method, hits in period.hits.items()
                ),
            )
    db.execute(
        """INSERT INTO scores (period,method,eligible_users,hits)
           SELECT period,method,eligible_users,hit_users FROM replay_scores WHERE window_id=3"""
    )


def publish(path, dataset, model, windows, selected, selection_window):
    if path.exists():
        raise ValueError(
            f"Output already exists: {path}. Choose a new versioned filename."
        )
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "staged.db"
        with closing(sqlite3.connect(staged)) as db, db:
            db.executescript(
                Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
            )
            write_replay(db, windows)
            db.execute(
                "INSERT INTO model VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    dataset.label,
                    selected,
                    len(dataset.events),
                    2,
                    dataset.kind,
                    len(model.users),
                    len(model.items),
                    selection_window,
                    int(dataset.events[:, 3].max()),
                    dataset.clock_type,
                ),
            )
            item_ids = sorted(set(map(int, model.items)).union(dataset.titles))
            db.executemany(
                "INSERT INTO item_labels VALUES (?,?)",
                ((item, dataset.titles.get(item)) for item in item_ids),
            )
            for row, user_id in enumerate(model.users):
                user = int(user_id)
                positives = int(
                    model.history.indptr[row + 1] - model.history.indptr[row]
                )
                db.execute(
                    "INSERT INTO user_profiles VALUES (?,?,?)",
                    (user, len(model.seen[user]), positives),
                )
                db.executemany(
                    "INSERT INTO recommendations VALUES (?,?,?,?,?,?)",
                    (
                        (user, rank, *result)
                        for rank, result in enumerate(
                            model.recommendations_for(user, selected), 1
                        )
                    ),
                )
            db.executemany(
                "INSERT INTO popular_items VALUES (?,?,?,?)",
                (
                    (rank, result.item_id, result.reason_code, result.supporting_count)
                    for rank, result in enumerate(
                        model.recommendations_for(None, "Popularity"), 1
                    )
                ),
            )
        with closing(
            sqlite3.connect(staged.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Staged snapshot failed SQLite integrity_check")
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("Staged snapshot contains an invalid reference")
        # Creating a hard link fails atomically if a concurrent publisher won.
        os.link(staged, path)
