"""Build and evaluate a timestamped top-ten recommendation snapshot offline."""

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile

import numpy as np
from scipy.sparse import csr_matrix

from recommendation_snapshot import publish

METHODS = ("Popularity", "Item neighbors")
CATALOG_LIMIT = 2500


@dataclass
class Dataset:
    events: np.ndarray
    label: str
    kind: str
    clock_type: str
    titles: dict


class Recommendation(NamedTuple):
    item_id: int
    reason_code: str
    strongest_contributing_item_id: int | None
    supporting_count: int


def read_events(args):
    if args.movielens:
        with ZipFile(args.movielens) as archive:
            with archive.open("ml-100k/u.data") as f:
                events = np.loadtxt(f, dtype=np.int64, converters=int, ndmin=2)
            titles = {}
            if "ml-100k/u.item" in archive.namelist():
                with archive.open("ml-100k/u.item") as metadata:
                    for line in metadata:
                        item, title, *_ = line.rstrip(b"\r\n").split(b"|")
                        titles[int(item)] = title.decode("latin-1") or None
        return Dataset(events, "MovieLens 100K", "movielens", "unix_seconds", titles)
    if args.sqlite:
        uri = args.sqlite.resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            rows = conn.execute(
                "SELECT user_id,item_id,rating,ts FROM events"
            ).fetchall()
        if not rows or not all(type(x) is int for row in rows for x in row):
            raise ValueError(
                "The events table needs integer IDs, ratings and timestamps"
            )
        return Dataset(
            np.array(rows, dtype=np.int64),
            args.sqlite.name,
            "sqlite",
            args.clock_type or "integer",
            {},
        )
    rng = np.random.default_rng(6556)
    rows = []
    for user in range(240):
        # Of 320 possible items, a user likes 30 from a group of 40.
        picks = rng.choice(40, size=30, replace=False) + 40 * (user % 8)
        for t, item in enumerate(picks):
            rows.append((user, item, 5, t))
    return Dataset(
        np.array(rows, dtype=np.int64),
        "Synthetic clustered preferences",
        "synthetic",
        "sequence_steps",
        {},
    )


def validate(events):
    if (
        events.ndim != 2
        or events.shape[1] != 4
        or len(events) < 5
        or not np.issubdtype(events.dtype, np.integer)
        or not np.all((events[:, 2] >= 1) & (events[:, 2] <= 5))
    ):
        raise ValueError(
            "Expected at least five integer rows with four columns and ratings on a 1-5 scale"
        )
    if len(np.unique(events[:, :2], axis=0)) != len(events):
        raise ValueError(
            "This explicit-feedback demo expects one rating per user/item pair"
        )
    if len(np.unique(events[:, 1])) > CATALOG_LIMIT:
        raise ValueError(
            "This small dense item-similarity prototype supports up to 2,500 items"
        )


class Rankings:
    def __init__(self, train):
        self.users, user_index = np.unique(train[:, 0], return_inverse=True)
        self.items, item_index = np.unique(train[:, 1], return_inverse=True)
        if len(self.items) > CATALOG_LIMIT:
            raise ValueError(
                "This small dense item-similarity prototype supports up to 2,500 items"
            )
        liked = train[:, 2] >= 4
        matrix = csr_matrix(
            (np.ones(int(liked.sum())), (user_index[liked], item_index[liked])),
            shape=(len(self.users), len(self.items)),
        )
        matrix.sort_indices()  # Equal contributions resolve to the smallest item ID.
        self.history = matrix
        self.user_rows = {int(user): row for row, user in enumerate(self.users)}
        self.seen = defaultdict(set)
        for user, item, rating, ts in train:
            self.seen[user].add(item)
        self.positions = {item: i for i, item in enumerate(self.items)}
        self.popularity = np.asarray(matrix.sum(axis=0)).ravel()
        co = (matrix.T @ matrix).toarray()
        self.shared = co
        magnitude = np.sqrt(np.outer(self.popularity, self.popularity))
        cosine = np.divide(co, magnitude, out=np.zeros_like(co), where=magnitude > 0)
        # Downweight relationships supported by very few shared likes.
        self.similarity = cosine * co / (co + 10)
        np.fill_diagonal(self.similarity, 0)

    def ranked_positions(self, row, method):
        score = self.popularity
        if row is not None and method == "Item neighbors":
            score = np.asarray(self.history.getrow(row) @ self.similarity).ravel()
        order = np.lexsort((self.items, -self.popularity, -score))
        eligible = self.popularity > 0
        if row is not None:
            seen = self.seen[self.users[row]]
            eligible[[self.positions[item] for item in seen]] = False
        return order[eligible[order]][:10]

    def top_ten(self, row, method):
        return self.items[self.ranked_positions(row, method)]

    def recommendations_for(self, user, method):
        row = self.user_rows.get(user)
        liked = None
        if row is not None and method == "Item neighbors":
            start, end = self.history.indptr[row : row + 2]
            liked = self.history.indices[start:end]
        result = []
        for column in self.ranked_positions(row, method):
            item = int(self.items[column])
            if liked is not None and len(liked):
                contributions = self.similarity[liked, column]
                best = int(np.argmax(contributions))
                if contributions[best] > 0:
                    contributor = liked[best]
                    result.append(
                        Recommendation(
                            item,
                            "strongest_contributor",
                            int(self.items[contributor]),
                            int(self.shared[contributor, column]),
                        )
                    )
                    continue
            reason = "popularity" if liked is None else "zero_similarity"
            result.append(
                Recommendation(item, reason, None, int(self.popularity[column]))
            )
        return result


@dataclass
class Period:
    train_events: int
    events: int
    eligible_users: int
    hits: dict
    reason: str | None


def evaluate(train, future):
    """Score both rankings at the start of one period. An unavailable hit count is NULL."""
    if len(train) == 0 or len(future) == 0:
        reason = "empty_interval" if len(future) == 0 else "no_training_history"
        return Period(len(train), len(future), 0, dict.fromkeys(METHODS), reason)
    model = Rankings(train)
    targets = defaultdict(set)
    for user, item, rating, ts in future:
        if rating >= 4:
            targets[user].add(item)
    users = 0
    hits = dict.fromkeys(METHODS, 0)
    for row, user in enumerate(model.users):
        if model.history.indptr[row] == model.history.indptr[
            row + 1
        ] or not targets.get(user):
            continue
        users += 1
        for method in METHODS:
            if targets[user].intersection(model.top_ten(row, method)):
                hits[method] += 1
    if not users:
        return Period(
            len(train), len(future), 0, dict.fromkeys(METHODS), "no_eligible_users"
        )
    return Period(len(train), len(future), users, hits, None)


@dataclass
class Window:
    window_id: int
    validation_start: int
    test_start: int
    test_end: int | None
    validation: Period
    test: Period
    selected_method: str | None


def replay(events, all_windows):
    timestamp = events[:, 3]
    times = np.sort(timestamp)
    fractions = (0.2, 0.4, 0.6, 0.8) if all_windows else (0.6, 0.8)
    boundaries = [int(times[int(f * len(times))]) for f in fractions] + [None]
    periods = []
    for start, end in zip(boundaries, boundaries[1:]):
        mask = timestamp >= start
        if end is not None:
            mask &= timestamp < end
        periods.append(evaluate(events[timestamp < start], events[mask]))
    # Adjacent windows share a scored interval at the same model cutoff.
    windows = []
    for index, (validation, test) in enumerate(zip(periods, periods[1:])):
        selected = (
            max(METHODS, key=validation.hits.get) if validation.eligible_users else None
        )
        window_id = index + 1 if all_windows else 3
        windows.append(
            Window(
                window_id, *boundaries[index : index + 3], validation, test, selected
            )
        )
    return windows


def serving_choice(windows):
    for window in reversed(windows):
        if window.selected_method is not None:
            return window.selected_method, window.window_id
    return METHODS[0], None


def run(args):
    if args.clock_type is not None and not args.sqlite:
        raise ValueError("--clock-type applies to a SQLite source")
    if args.publish and args.publish.exists():
        raise ValueError(
            f"Output already exists: {args.publish}. Choose a new versioned filename."
        )
    dataset = read_events(args)
    validate(dataset.events)
    windows = replay(dataset.events, args.replay)
    for window in windows:
        if args.replay:
            print(
                f"Window {window.window_id} | validation from {window.validation_start}, "
                f"test from {window.test_start}, end {window.test_end if window.test_end is not None else 'EOF'}"
            )
        print(
            f"{dataset.label}: {window.validation.train_events} train, "
            f"{window.validation.events} validation, {window.test.events} test rows"
        )
        for name, period in (("validation", window.validation), ("test", window.test)):
            for method, hits in period.hits.items():
                if hits is None:
                    print(
                        f"{name} | {method}: unavailable ({period.reason}, {period.eligible_users} eligible)"
                    )
                else:
                    print(
                        f"{name} | {method}: {hits}/{period.eligible_users} users with a hit "
                        f"in top 10 ({hits / period.eligible_users:.1%})"
                    )
        print(
            f"Method selected on validation: {window.selected_method or 'unavailable'}"
        )
    selected, selection_window = serving_choice(windows)
    if args.publish:
        publish(
            args.publish,
            dataset,
            Rankings(dataset.events),
            windows,
            selected,
            selection_window,
        )
        print(
            f"Published {args.publish} | {selected} | selection window {selection_window}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--movielens", type=Path)
    inputs.add_argument("--sqlite", type=Path)
    parser.add_argument(
        "--publish", type=Path, help="Write results into a new SQLite file"
    )
    parser.add_argument(
        "--replay",
        action="store_true",
        help="Evaluate all three expanding-history windows",
    )
    parser.add_argument(
        "--clock-type",
        choices=("integer", "sequence_steps", "unix_seconds"),
        help="Clock used by SQLite event timestamps (default: integer)",
    )
    args = parser.parse_args()
    try:
        run(args)
    except (ValueError, OSError, sqlite3.Error, BadZipFile, KeyError) as error:
        parser.exit(1, f"{error}\n")
