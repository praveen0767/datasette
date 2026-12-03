"""Exercise a running demo and temporary edge-case snapshots in real Chrome.

From demos/recommendation, run the server first, then: python ui/verify_ui.py
Playwright is a verification dependency. The page itself only needs Datasette.
"""

import argparse
from contextlib import closing, contextmanager
from pathlib import Path
import json
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

DEMO = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8016"
EXHAUSTED = 9223372036854775806


def read_json(url):
    with urlopen(url, timeout=4) as response:
        assert response.status == 200
        return json.load(response)


def read_rows(path, sql, params=()):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?immutable=1", uri=True)) as db:
        return db.execute(sql, params).fetchall()


def fixture(folder):
    source = folder / "ratings.db"
    target = folder / "fixture with spaces.db"
    events = [(0, 100, 5, 0), (2, 100, 4, 0), (2, 200, 4, 0)]
    events.extend((u, i, 5, 0) for u in (3, 4) for i in range(1, 12))
    events += [(0, 200, 4, 1)] + [(EXHAUSTED, i, 1, 1) for i in range(1, 10)]
    events.extend((EXHAUSTED, i, 1, 2) for i in (10, 11, 100, 200))
    events.extend((u, -100, 2, 2) for u in (5, 6, 7, 8, 9))
    with closing(sqlite3.connect(source)) as db:
        db.execute("create table events(user_id integer,item_id integer,rating integer,ts integer)")
        db.executemany("insert into events values(?,?,?,?)", events)
        db.commit()
    subprocess.run([sys.executable, "-B", str(DEMO / "recommendation_trial.py"), "--replay",
                    "--sqlite", str(source), "--publish", str(target)], check=True, capture_output=True)
    return target


@contextmanager
def server(*snapshots):
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [sys.executable, "-B", "-m", "datasette", "serve", "--host", "127.0.0.1",
               "-p", str(port), "--template-dir", str(DEMO / "ui/templates"),
               "--static", "recommender-assets:" + str(DEMO / "ui/assets")]
    for path in snapshots:
        command.extend(["-i", str(path)])
    proc = subprocess.Popen(command, cwd=DEMO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                read_json(base + "/-/databases.json")
                break
            except (URLError, TimeoutError):
                if proc.poll() is not None:
                    raise RuntimeError("Temporary Datasette server exited")
                time.sleep(0.15)
        else:
            raise RuntimeError("Temporary Datasette server did not start")
        yield base
    finally:
        if sys.platform == "win32" and proc.poll() is None:
            # Windows venvs can launch the interpreter through a redirector process.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           check=True, capture_output=True)
        elif proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)


def lookup(page, user):
    page.locator("#user-id").fill(str(user))
    page.locator("#user-id").press("Enter")


def check_user(page, snapshot, user):
    profile = read_rows(snapshot, "select past_ratings, positives from user_profiles where user_id=?", (user,))
    if profile:
        rows = read_rows(snapshot, """
            select coalesce(i.title,'Item '||r.item_id) from recommendations r
            left join item_labels i on i.item_id=r.item_id where r.user_id=? order by rank
        """, (user,))
    else:
        rows = read_rows(snapshot, """
            select coalesce(i.title,'Item '||p.item_id) from popular_items p
            left join item_labels i on i.item_id=p.item_id order by rank
        """)
    expect(page.locator("#result-heading")).to_have_text(f"User {user}")
    expect(page.locator("#past")).to_have_text(str(profile[0][0] if profile else 0))
    expect(page.locator("#positive")).to_have_text(str(profile[0][1] if profile else 0))
    names = page.locator(".item-name")
    expect(names).to_have_count(len(rows))
    assert names.all_text_contents() == [r[0] for r in rows]
    if not profile:
        expect(page.locator("#lookup-status")).to_have_text("This user has no history. Showing the global popularity list.")
    expect(page.locator("#trace-user")).to_have_text(str(user))
    expect(page.locator("#trace-seen")).to_have_text(str(profile[0][0] if profile else 0))
    user_json = read_json(page.locator("#user-json").get_attribute("href"))
    assert str(user) == user_json["query"]["params"]["user"]
    assert len(user_json["rows"]) == len(profile)
    if rows:
        expect(page.locator("#ev-user")).to_have_text(str(user))
        expect(page.locator("#ev-item")).to_have_text(rows[0][0])
        record = next(iter(read_json(page.locator("#ev-link").get_attribute("href")).values()))
        assert record["rank"] == 1
        assert record["supporting_count"] == int(page.locator("#ev-support").inner_text().replace(",", ""))
        if profile:
            assert record["user_id"] == user
        else:
            assert "user_id" not in record
    else:
        expect(page.locator("#ev-link")).to_be_hidden()
        expect(page.locator("#selected-json")).to_be_hidden()


def check_replay(page, path):
    rows = read_rows(path, """
        select w.window_id,w.selected_method,s.period,s.method,s.hit_users,s.eligible_users
        from replay_windows w join replay_scores s using(window_id)
        order by w.window_id,s.period,s.method
    """)
    windows = sorted({r[0] for r in rows})
    controls = page.locator("#window-rows button")
    expect(controls).to_have_count(len(windows))
    for index, wid in enumerate(windows):
        controls.nth(index).click()
        tr = controls.nth(index).locator("..").locator("..")
        records = [r for r in rows if r[0] == wid]
        assert (records[0][1] or "Unavailable") in tr.locator("td").nth(4).inner_text()
        for _, _, period, method, hits, eligible in records:
            count = f"{hits}/{eligible}" if hits is not None and eligible else "Unavailable"
            if period == "test":
                expect(tr.locator("td").nth(5 if method == "Popularity" else 6)).to_contain_text(count)
                group = page.locator("#window-chart .chart-group").nth(index)
                expect(group.locator(".score-line").filter(has_text=method)).to_contain_text(count)
                if method == records[0][1]:
                    expect(tr.locator("td").nth(7)).to_have_text(count)
            panel = page.locator(".period").nth(0 if period == "validation" else 1)
            line = panel.locator(".score-line").filter(has_text=method)
            expect(line).to_contain_text(count)


def check_main(page, output):
    mounted = read_json(BASE + "/-/databases.json")
    assert all(not d["is_mutable"] for d in mounted)
    sources = {read_rows(Path(d["path"]), "select dataset_type from model")[0][0]:
               (d["name"], Path(d["path"])) for d in mounted}
    synthetic, synthetic_path = sources["synthetic"]
    movie, movie_path = sources["movielens"]
    page.goto(BASE + "/recommender")
    select = page.locator("#snapshot")
    select.select_option(synthetic)
    check_user(page, synthetic_path, 0)
    expect(page.locator("#cutoff")).to_have_text("Step 29")
    for user in (1, 2, 0, -9999):
        lookup(page, user)
        check_user(page, synthetic_path, user)
    fallback = page.locator("#recommendation-rows summary").first
    fallback.click()
    expect(page.locator("#recommendation-rows details p").first).to_contain_text("Cold-start fallback: ranked by positive-user count.")
    expect(page.locator("#rows-link")).to_have_attribute("href", BASE + "/" + synthetic + "/popular_items?_sort=rank&_labels=off")
    for user, message in (("", "Enter a user ID."), ("1.5", "signed 64-bit"), ("9223372036854775808", "signed 64-bit")):
        lookup(page, user)
        expect(page.locator("#lookup-status")).to_contain_text(message)
        expect(page.locator(".item-name")).to_have_count(0)
    select.select_option(movie)
    check_user(page, movie_path, 1)
    expect(page.locator("#dataset-name")).to_have_text("MovieLens 100K")
    detail = page.locator("#recommendation-rows details").first
    detail.locator("summary").focus()
    page.keyboard.press("Enter")
    expect(detail.locator("p")).to_contain_text("160 historical users also liked both items")
    expect(detail.locator("p")).to_contain_text("Shawshank Redemption")
    expect(page.locator(".item-name").first).to_have_text("Schindler's List (1993)")
    model = read_rows(movie_path, "select user_count, item_count, events, selected_method from model")[0]
    for field, count in zip(("active-users", "candidate-items", "rating-count", "trace-candidates"), (*model[:3], model[1])):
        expect(page.locator("#" + field)).to_have_text(f"{count:,}")
    expect(page.locator("#trace-model")).to_have_text(model[3])
    for field in ("trace-query", "trace-response"):
        expect(page.locator("#" + field)).to_have_text(re.compile(r"^\d+\.\d ms$"))
    for link in page.locator(".inspection a, #db-link, #rows-link, #ev-link").all():
        response = page.request.get(link.evaluate("a => a.href"))
        assert response.ok, (response.status, response.url)
    page.locator(".item-name").nth(1).focus()
    page.keyboard.press("Enter")
    selected = next(iter(read_json(page.locator("#selected-json").get_attribute("href")).values()))
    assert (selected["user_id"], selected["rank"]) == (1, 2)
    expect(page.locator("#ev-item")).to_have_text(page.locator(".item-name").nth(1).inner_text())
    page.locator("#example-user").click()
    check_user(page, movie_path, 1)
    output.mkdir(exist_ok=True, parents=True)
    page.screenshot(path=output / "recommender-dashboard-desktop.png", full_page=True)
    page.locator("#rec-tab").focus()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#replay-tab")).to_be_focused()
    check_replay(page, movie_path)
    expect(page.locator("#window-rows tr").last).to_contain_text("−10.3 pp")
    expect(page.locator("#periods")).to_contain_text("36/97 (37.1%)")
    expect(page.locator("#periods")).to_contain_text("46/97 (47.4%)")
    page.locator("#replay-panel").screenshot(path=output / "recommender-replay.png")
    for link in ("#scores-link", "#window-link"):
        assert page.request.get(page.locator(link).get_attribute("href")).ok
    # Check both views at the requested mobile viewport.
    page.set_viewport_size({"width": 390, "height": 844})
    for tab in ("#replay-tab", "#rec-tab"):
        page.locator(tab).click()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator(".item-name").nth(1).click()
    expect(page.locator("#evidence-heading")).to_be_focused()
    expect(page.locator("#ev-rank")).to_have_text("Rank 02")
    page.locator(".item-name").first.click()
    page.locator("#evidence-heading").evaluate("heading => heading.blur()")
    page.evaluate("window.scrollTo(0, 0)")
    page.screenshot(path=output / "recommender-dashboard-mobile.png", full_page=True)
    page.locator("#recommendation-rows summary").first.click()
    expect(page.locator("#recommendation-rows details p").first).to_be_visible()
    page.set_viewport_size({"width": 1280, "height": 850})
    # Delay a real HTTP response. Switch twice while the earlier lookup is pending.
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = async (...args) => {
        const url = new URL(args[0],location.href);
        const response = await original(...args);
        if (url.searchParams.get('user') === '2' && !window.releaseUser) {
          await new Promise(resolve => { window.releaseUser = resolve; });
        }
        return response;
      };
    }""")
    lookup(page, 2)
    page.wait_for_function("typeof window.releaseUser === 'function'")
    expect(page.locator("#lookup-status")).to_have_text("Loading user…")
    expect(page.locator("#selected-json")).to_be_hidden()
    lookup(page, 3)
    check_user(page, movie_path, 3)
    lookup(page, 1)
    check_user(page, movie_path, 1)
    page.evaluate("window.releaseUser()")
    check_user(page, movie_path, 1)
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = async (...args) => {
        const response = await original(...args);
        const url = new URL(args[0], location.href);
        if (url.searchParams.get('sql')?.includes('from model limit') && !window.releaseDataset) {
          await new Promise(resolve => { window.releaseDataset = resolve; });
        }
        return response;
      };
    }""")
    select.select_option(synthetic)
    page.wait_for_function("typeof window.releaseDataset === 'function'")
    select.select_option(movie)
    check_user(page, movie_path, 1)
    page.evaluate("window.releaseDataset()")
    expect(page.locator("#dataset-name")).to_have_text("MovieLens 100K")
    check_user(page, movie_path, 1)
    select.select_option(synthetic)
    check_user(page, synthetic_path, 0)
    page.locator("#replay-tab").click()
    check_replay(page, synthetic_path)
    page.locator("#rec-tab").click()
    # Make a single lookup fail, then verify that retry uses live rows.
    def fail_profile(route):
        if "from+user_profiles+where" in route.request.url:
            route.fulfill(status=503, body="Temporarily unavailable")
        else:
            route.continue_()
    page.route("**/*.json?*", fail_profile)
    lookup(page, 1)
    expect(page.locator("#lookup-status")).to_contain_text("HTTP 503")
    expect(page.locator(".item-name")).to_have_count(0)
    expect(page.locator("#trace")).to_be_hidden()
    expect(page.locator("#evidence")).to_be_hidden()
    page.unroute("**/*.json?*", fail_profile)
    lookup(page, 1)
    check_user(page, synthetic_path, 1)
    def omit_timing(route):
        response = route.fetch()
        payload = response.json()
        payload.pop("query_ms", None)
        route.fulfill(response=response, json=payload)
    page.route("**/*.json?*", omit_timing)
    lookup(page, 2)
    check_user(page, synthetic_path, 2)
    expect(page.locator("#trace-query")).to_have_text("not recorded")
    page.unroute("**/*.json?*", omit_timing)
    print("Main demo passed: SQLite parity, evidence, cold start, replay loss, phone width, keyboard, races, validation and retry.")


def check_fixtures(page):
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        snapshot = fixture(folder)
        with server(snapshot) as root:
            page.goto(root + "/recommender")
            expect(page.locator("#single-name")).to_have_text(snapshot.stem)
            expect(page.locator("#snapshot")).to_be_hidden()
            check_user(page, snapshot, 0)
            lookup(page, EXHAUSTED)
            check_user(page, snapshot, EXHAUSTED)
            expect(page.locator("#lookup-status")).to_have_text("No unseen recommendations are available for this user.")
            lookup(page, 8)
            check_user(page, snapshot, 8)
            row = page.locator("#recommendation-rows details").first
            expect(row.locator("summary")).to_have_text("Popularity fallback")
            row.locator("summary").click()
            expect(row.locator("p")).to_contain_text("rated this item 4 or 5")
            page.locator("#replay-tab").click()
            check_replay(page, snapshot)
            expect(page.locator("#window-rows tr").last).to_contain_text("Unavailable")
        with server(DEMO / "sqlite-v1.db") as root:
            page.goto(root + "/recommender")
            expect(page.locator("#result-heading")).to_have_text("User 1")
            expect(page.locator("#recommendation-rows summary").first).to_have_text("Global popularity")
            page.locator("#replay-tab").click()
            expect(page.locator("#window-rows tr").last).to_contain_text("Tie · 0.0 pp")
            expect(page.locator("#window-rows tr").last).to_contain_text("Validation tie")
        old = folder / "older.db"
        with closing(sqlite3.connect(old)) as db:
            db.execute("create table model(source text, selected_method text, events integer)")
        for snapshots in ((old,), ()):
            with server(*snapshots) as root:
                page.goto(root + "/recommender")
                expect(page.locator("#app-status")).to_contain_text("No compatible immutable")
                expect(page.locator("#rebuild")).to_contain_text("published replay snapshot")
    print("Fixtures passed: single snapshot, 64-bit ID, exhaustion, zero similarity, ties, unavailable scores, older and missing snapshots.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("output"))
    args = parser.parse_args()
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        requested = []
        page.on("request", lambda request: requested.append(request.url))
        check_main(page, args.output)
        assert all(url.startswith(BASE + "/") for url in requested), "Unexpected external request"
        assert not any("/-/databases" in url for url in requested), "Path-bearing inventory requested"
        check_fixtures(page)
        assert not errors, errors
        browser.close()
