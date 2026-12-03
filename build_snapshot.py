"""Build the synthetic retail snapshot used by the permission-checker demo."""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


DEFAULT_OUTPUT = Path(__file__).resolve().parent / "snapshots" / "v1" / "retail.db"
COURSES = [(1, "Store Onboarding"), (2, "Customer Service"), (3, "Stock Handling")]
KPIS = [(101, "Demo Store A", 7), (102, "Demo Store B", 12)]


def write_database(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE courses (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
        db.execute(
            "CREATE TABLE store_kpis (store_id INTEGER PRIMARY KEY, "
            "store_name TEXT NOT NULL, completions INTEGER NOT NULL CHECK (completions >= 0))"
        )
        db.executemany("INSERT INTO courses (id, title) VALUES (?, ?)", COURSES)
        db.executemany("INSERT INTO store_kpis VALUES (?, ?, ?)", KPIS)


def verify_database(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        checks = [
            ("PRAGMA integrity_check", [("ok",)]),
            ("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' "
             "ORDER BY name", [("courses",), ("store_kpis",)]),
            ("SELECT id, title FROM courses ORDER BY id", COURSES),
            ("SELECT store_id, store_name, completions FROM store_kpis ORDER BY store_id", KPIS),
            ("SELECT (SELECT count(*) FROM courses), count(*), sum(completions) FROM store_kpis",
             [(3, 2, 19)]),
        ]
        for query, expected in checks:
            actual = db.execute(query).fetchall()
            if actual != expected:
                raise ValueError(f"{query}: expected {expected!r}, got {actual!r}")


def build(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(output):
        print(f"Already exists, preserved: {output}")
        return

    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / "retail.db"
        write_database(staged)
        verify_database(staged)
        try:
            # Publish the complete file atomically, only if the name is still free.
            os.link(staged, output)
        except FileExistsError:
            print(f"Already exists, preserved: {output}")
            return

    verify_database(output)
    print(f"Created and verified: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    build(parser.parse_args().output.absolute())
