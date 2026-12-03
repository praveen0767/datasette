# Run the Datasette Recommendation Engine dashboard

From the repository root in PowerShell, start the installed Datasette 0.65.6 server.

```powershell
Set-Location .\demos\recommendation
$python = '..\..\.venv\Scripts\python.exe'
& $python -B .\serve_recommender.py
```

Open [the local dashboard](http://127.0.0.1:8016/recommender). The launcher mounts `synthetic-ui-v1.db` and, when present, `movielens-v1.db` using `-i`. It serves the local page template and its CSS and JavaScript on loopback. With multiple snapshots, use the **Dataset snapshot** selector. The header shows the published dataset name and a prefix of the immutable database hash.

## Load another source

In the same directory, choose one build command. The included SQLite file is a small timestamped ratings example. For your own data, substitute your SQLite path or MovieLens 100K ZIP path. Each output filename must be fresh.

```powershell
& $python -B .\recommendation_trial.py --replay --sqlite .\hand-events.db --publish .\my-ratings-v1.db
& $python -B .\recommendation_trial.py --replay --movielens .\ml-100k.zip --publish .\my-movies-v1.db
```

To explore the SQLite example immediately on a second port, run the following command and open [the second explorer](http://127.0.0.1:8017/recommender).

```powershell
& $python -B .\serve_recommender.py --port 8017 .\my-ratings-v1.db
```

For a foreground server, Ctrl+C stops it. To restart with a different set of snapshots on port 8016, pass their paths as positional arguments. For example, after building both examples, run the following command.

```powershell
& $python -B .\serve_recommender.py .\my-ratings-v1.db .\my-movies-v1.db
```

## A 90-second walkthrough

1. **0–20 seconds.** Open the synthetic snapshot. User 0 has 30 positive ratings. Expand the reason on the first row, item 37. Item 17 is the strongest contributing like and 20 historical users liked both. **Inspect rows** opens the filtered Datasette table.
2. **20–35 seconds.** Enter `-9999` and select **Load user**. The cold-start list begins with item 7. Expand its reason to see 27 positive users.
3. **35–60 seconds.** Choose `movielens-v1`. User 1 appears with 272 ratings and 163 positives. Select *Schindler's List (1993)* to inspect its evidence. The contributor is item 64, *Shawshank Redemption, The (1994)*. The shared count is 160.
4. **60–90 seconds.** Open **Historical replay** and select **Window 3**. Item neighbors won validation 51/112 to 48/112. On the later test it recorded 36/97 versus 46/97 for Popularity, a loss of 10.3 percentage points. Select **Inspect scores** to check the stored counts.

The browser reads Datasette JSON for the selected snapshot. Select an item title to update the evidence panel or expand its reason inline. The JSON row link opens the stored recommendation, including its rank and support. For an unknown user it opens the matching global popularity row. The engine computes rankings, reasons, and hit counts when building the database. The page calculates the displayed rates and percentage-point differences from those counts.

## Read the trace

Candidate items are the distinct items ranked by the full-data model before eligibility filters. The seen count comes from the published user profile, which counts distinct previously rated items. The source field reports the reasons present in the returned rows, including a mixture of personalized scores and popularity fallback when applicable.

Query time sums the two Datasette response fields named `query_ms`. A missing measurement appears as “not recorded.” Response time uses the browser’s elapsed clock from the start of the lookup through preparing the displayed result. Both timings describe reading the published recommendations.

## Repeat browser verification

Start the default two-snapshot server first. This checkout has Playwright in the virtual environment and Chrome installed locally.

```powershell
& $python -B .\ui\verify_ui.py --output ..\..\output
```

The desktop, 390px mobile, and replay screenshots are written under the repository’s `output` directory. The verification script compares the rendered rows with SQLite, exercises delayed and failed requests, and starts temporary fixture servers for exhausted users, zero similarity, ties, unavailable scores, and older or missing snapshots.
