"""Serve the recommendation explorer with one or more immutable snapshots."""

import argparse
from pathlib import Path

from datasette.cli import cli

DEMO = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", nargs="*", type=Path, help="Published SQLite snapshot paths")
    parser.add_argument("--port", default=8016, type=int)
    args = parser.parse_args()
    snapshots = args.snapshot
    if not snapshots:
        snapshots = [DEMO / "synthetic-ui-v1.db"]
        movie = DEMO / "movielens-v1.db"
        if movie.is_file():
            snapshots.append(movie)
    options = ["serve", "--host", "127.0.0.1", "--port", str(args.port),
               "--template-dir", str(DEMO / "ui" / "templates"),
               "--static", "recommender-assets:" + str(DEMO / "ui" / "assets")]
    for path in snapshots:
        if not path.is_file():
            parser.error(f"Snapshot file does not exist: {path}")
        options.extend(["-i", str(path.resolve())])
    print(f"Recommendation explorer: http://127.0.0.1:{args.port}/recommender", flush=True)
    cli.main(args=options, prog_name="datasette")


if __name__ == "__main__":
    main()
