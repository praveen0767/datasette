"""Run with the checkout's Python using unittest discovery in this directory."""

import argparse
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

import recommendation_trial as trial


DEMO = Path(__file__).resolve().parent
FIXTURE = (DEMO / "hand_events.sql").read_text("utf-8")
POP, NEIGHBORS = trial.METHODS


def fixture_events():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(FIXTURE)
        return np.array(
            db.execute("SELECT user_id,item_id,rating,ts FROM events").fetchall()
        )


class RankingTests(unittest.TestCase):
    def test_hand_rank_and_eligible_miss(self):
        events = fixture_events()
        train, future = events[events[:, 3] == 1], events[events[:, 3] == 2]
        model = trial.Rankings(train)
        # Two people like 10. One likes 20, and that person likes both.
        self.assertAlmostEqual(
            model.similarity[model.positions[10], model.positions[20]],
            1 / (np.sqrt(2) * 11),
        )
        self.assertEqual(
            model.recommendations_for(1, NEIGHBORS),
            [(20, "strongest_contributor", 10, 1), (30, "zero_similarity", None, 1)],
        )
        # User 1 hits 20. User 3's target 40 has never appeared. New users are ineligible.
        result = trial.evaluate(train, future)
        self.assertEqual(
            (result.eligible_users, result.hits), (2, {POP: 1, NEIGHBORS: 1})
        )
        miss = trial.evaluate(train, future[future[:, 0] == 3])
        self.assertEqual((miss.eligible_users, miss.hits), (1, {POP: 0, NEIGHBORS: 0}))

    def test_ties_seen_items_and_reason_counts(self):
        events = np.array(
            [
                (1, 20, 5, 0),
                (1, 10, 4, 0),
                (1, 40, 1, 0),
                (2, 10, 5, 0),
                (2, 20, 4, 0),
                (2, 30, 5, 0),
                (3, 40, 4, 0),
                (4, 50, 5, 0),
                (4, 60, 4, 0),
                (5, 50, 4, 0),
                (6, 70, 3, 0),
            ]
        )
        model = trial.Rankings(events)
        # Both liked items contribute equally to 30. Item 10 wins the reason tie.
        self.assertEqual(
            model.recommendations_for(1, NEIGHBORS),
            [
                (30, "strongest_contributor", 10, 1),
                (50, "zero_similarity", None, 2),
                (60, "zero_similarity", None, 1),
            ],
        )
        self.assertEqual(
            model.recommendations_for(1, POP),
            [
                (50, "popularity", None, 2),
                (30, "popularity", None, 1),
                (60, "popularity", None, 1),
            ],
        )
        cold = model.recommendations_for(-100, NEIGHBORS)
        self.assertEqual([r.item_id for r in cold], [10, 20, 50, 30, 40, 60])
        self.assertTrue(all(r.reason_code == "popularity" for r in cold))
        no_likes = model.recommendations_for(6, NEIGHBORS)
        self.assertEqual([r.item_id for r in no_likes], [r.item_id for r in cold])
        self.assertTrue(all(r.reason_code == "zero_similarity" for r in no_likes))

    def test_sum_ranks_items_and_strongest_edge_explains_them(self):
        # User 1 likes 10 and 20. Item 30 has two weaker edges; item 40 has one stronger edge.
        events = np.array(
            [
                (1, 10, 5, 0),
                (1, 20, 5, 0),
                (2, 10, 5, 0),
                (2, 20, 5, 0),
                (2, 30, 5, 0),
                (3, 10, 5, 0),
                (3, 40, 5, 0),
                (4, 10, 5, 0),
                (4, 40, 5, 0),
                (5, 40, 5, 0),
            ]
        )
        model = trial.Rankings(events)
        score_30 = 1 / (11 * np.sqrt(4)) + 1 / (11 * np.sqrt(2))
        score_40 = (2 / np.sqrt(12)) * (2 / 12)
        self.assertGreater(score_30, score_40)
        self.assertGreater(score_40, 1 / (11 * np.sqrt(2)))
        self.assertEqual(
            model.recommendations_for(1, NEIGHBORS),
            [
                (30, "strongest_contributor", 20, 1),
                (40, "strongest_contributor", 10, 2),
            ],
        )

    def test_exhausted_and_all_negative(self):
        model = trial.Rankings(np.array([(1, 8, 1, 0), (1, 9, 4, 0), (2, 8, 5, 1)]))
        for method in trial.METHODS:
            self.assertEqual(model.recommendations_for(1, method), [])
            self.assertEqual(
                [r.item_id for r in model.recommendations_for(999, method)], [8, 9]
            )
        model = trial.Rankings(np.array([(1, 8, 1, 0)]))
        self.assertEqual(model.recommendations_for(999, POP), [])

    def test_chronological_leakage(self):
        original = fixture_events()
        changed = original.copy()
        changed[changed[:, 3] == 5, 2] = 1
        initialize = trial.Rankings.__init__

        def observed_replay(events):
            histories = []

            def capture(model, train):
                initialize(model, train)
                ranks = tuple(
                    tuple(model.top_ten(row, method))
                    for row in range(len(model.users))
                    for method in trial.METHODS
                )
                scores = np.asarray(model.history @ model.similarity)
                histories.append(
                    (
                        tuple(model.items),
                        tuple(model.popularity),
                        ranks,
                        scores.tolist(),
                    )
                )

            with patch.object(trial.Rankings, "__init__", capture):
                return trial.replay(events, True), histories

        windows, histories = observed_replay(original)
        other, changed_histories = observed_replay(changed)
        self.assertEqual(histories, changed_histories)
        self.assertEqual(windows[:2], other[:2])
        self.assertEqual(windows[2].validation, other[2].validation)
        self.assertEqual(trial.serving_choice(windows), trial.serving_choice(other))
        self.assertNotEqual(windows[2].test, other[2].test)
        self.assertNotEqual(
            trial.Rankings(original).recommendations_for(-1, POP),
            trial.Rankings(changed).recommendations_for(-1, POP),
        )

    def test_boundaries_unavailable_and_choice(self):
        events = fixture_events()
        windows = trial.replay(events, True)
        self.assertEqual(
            [(w.validation_start, w.test_start, w.test_end) for w in windows],
            [(2, 3, 4), (3, 4, 5), (4, 5, None)],
        )
        self.assertEqual([w.validation.train_events for w in windows], [5, 10, 15])
        self.assertTrue(all(w.validation.events == w.test.events == 5 for w in windows))
        self.assertEqual(trial.serving_choice(windows), (POP, 3))
        self.assertEqual(trial.replay(events, False), windows[-1:])
        events[events[:, 3] == 4, 2] = 1
        windows = trial.replay(events, True)
        self.assertEqual(windows[-1].validation.reason, "no_eligible_users")
        self.assertIsNone(windows[-1].selected_method)
        self.assertEqual(trial.serving_choice(windows), (POP, 2))
        events[:, 3] = np.iinfo(np.int64).max
        windows = trial.replay(events, True)
        self.assertEqual(trial.serving_choice(windows), (POP, None))
        self.assertTrue(all(w.validation.reason == "empty_interval" for w in windows))
        self.assertEqual(windows[-1].test.reason, "no_training_history")
        self.assertEqual(windows[-1].test.events, len(events))
        self.assertEqual(windows[-1].test.hits, {POP: None, NEIGHBORS: None})

    def test_reject_invalid_inputs(self):
        rows = fixture_events()
        for bad in (rows[:4], rows.astype(float), np.concatenate((rows, rows[:1]))):
            with self.assertRaises(ValueError):
                trial.validate(bad)
        rows[0, 2] = 6
        with self.assertRaises(ValueError):
            trial.validate(rows)
        ids = np.arange(2501)
        with self.assertRaisesRegex(ValueError, "2,500"):
            trial.validate(np.column_stack((ids, ids, ids * 0 + 5, ids)))

    def test_archive_title_encoding_and_optional_titles(self):
        with tempfile.TemporaryDirectory() as directory:
            for has_titles in (True, False):
                path = Path(directory) / f"source-{has_titles}.zip"
                with ZipFile(path, "w") as archive:
                    archive.writestr("ml-100k/u.data", "1\t42\t5\t8\n")
                    if has_titles:
                        archive.writestr("ml-100k/u.item", b"42|Caf\xe9 (1995)|1995|\n")
                dataset = trial.read_events(argparse.Namespace(movielens=path))
                self.assertEqual(
                    dataset.titles, {42: "Caf\u00e9 (1995)"} if has_titles else {}
                )
                self.assertEqual(dataset.clock_type, "unix_seconds")

    def test_cli_publish_preservation_and_unavailable_scores(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "ratings #100%.db"
            output = Path(directory) / "snapshot.db"
            with closing(sqlite3.connect(source)) as db:
                db.executescript(FIXTURE)
                db.execute("UPDATE events SET ts=1")
                db.commit()
            command = [
                sys.executable,
                "-B",
                str(DEMO / "recommendation_trial.py"),
                "--replay",
                "--sqlite",
                str(source),
                "--clock-type",
                "unix_seconds",
                "--publish",
                str(output),
            ]
            digest = sha256(source.read_bytes()).digest()
            subprocess.run(command, check=True, capture_output=True)
            published = sha256(output.read_bytes()).digest()
            duplicate = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(duplicate.returncode, 0)
            self.assertIn("Output already exists", duplicate.stderr)
            self.assertEqual(sha256(output.read_bytes()).digest(), published)
            self.assertEqual(sha256(source.read_bytes()).digest(), digest)
            with closing(sqlite3.connect(output.as_uri() + "?mode=ro", uri=True)) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT clock_type,selection_window,selected_method FROM model"
                    ).fetchone(),
                    ("unix_seconds", None, POP),
                )
                self.assertEqual(
                    db.execute(
                        "SELECT DISTINCT eligible_users,hit_users FROM replay_scores"
                    ).fetchall(),
                    [(0, None)],
                )
                self.assertEqual(
                    db.execute("SELECT DISTINCT status FROM replay_windows").fetchall(),
                    [("unavailable",)],
                )
                self.assertEqual(
                    db.execute("PRAGMA integrity_check").fetchone(), ("ok",)
                )
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())


if __name__ == "__main__":
    unittest.main()
