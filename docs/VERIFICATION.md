# CAUSALIS Ahmedabad 2.4.0
## Verification after the correction | 13 December 2026

This release supports local pilot evaluation. All traffic results below come from synthetic demand. No result measures actual Ahmedabad traffic, ambulance response or forecast accuracy.

## What changed

Previously, a test journey could detour while the sampled population contained no trips entering the affected direction during the closure. This was a sampling problem. A separate timing mismatch could also move aggregate metrics without any baseline users. The corrected model adds local origin and destination pairs derived from the street network, synchronizes routing updates across policies, and limits managed guidance to affected trips. It reports actual modeled exposure per seed and warns about missing exposure. It never inserts traffic just to produce a difference. Dashboard travel durations use minutes and seconds. Raw numbers in the CSV and JSON retain decimal minutes.

## Results on the corrected engine

| Test group | Closures | Baseline users and changed metrics | Zero users and identical metrics |
|---|---:|---:|---:|
| Original cases, same configurations | 96 | 73 | 23 |
| Additional roads from separate OSM ways | 32 | 18 | 14 |
| Total, first seed | 128 | 91 | 37 |

The original study had 51 cases with baseline use and 53 with aggregate differences. Of its 43 unchanged cases, 25 now have baseline use and a different aggregate. Those 25 include 17 of the 25 previous test-journey reroutes and 8 previous no-path cases. The other 18 still had no exposure on the first seed. Three previously exposed roads now had zero users under the new synthetic demand. The two previous differences without exposure in Sardarnagar and Bapunagar disappeared.

Each comparison used the same departure hash across all three policies and checked vehicle accounting, replay totals and closure timing. Equality compares the full reported baseline and ordinary closure metric dictionaries. A difference can be small. In 31 of the 91 exposed runs only one to four trips entered the target. Do not interpret this test as a prediction success rate.

All 37 zero-use cases were repeated with the original seed and two further seeds. Seventeen had exposure on at least one further seed. Eleven had a possible dry crossing pair but no baseline entrants across the three seeds. Nine had no dry crossing pair in the generated demand. This leaves 20 inconclusive cases. Neither zero volume nor disconnection in the real city follows from these results. Inspect direction, timing, local connectivity and candidate trips. Import representative departures if available. Do not select a seed to create a preferred result.

## Independent software checks

- Checked direction resolution on 89,979 links and rejection of 16,788 wrong-way selections against the imported graph. This checks implementation consistency only.
- Removed a directed arc in each of 2,000 additional routing tests. Of these, 1,397 endpoint pairs had another path and 603 had no remaining path between the exact endpoints. These are graph checks. The first 32 were also used for traffic comparisons. The sampler excludes the original ways and the three familiar demo names.
- 78 Python tests and 9 frontend tests passed. Type checking, optimized Next.js build and web assembly completed. A Node Pyodide comparison on a single fixture matched native Python across three policies and 129 replay frames. Server-rendered React views and the print brief rendered for Lambha Mandir Road.
- Local HTTP check via the launcher on Lambha Mandir Road recorded 93 baseline users in a two-hour window, an exact cache hit on repeat and a fresh 75-minute calculation with 63 users. These are modeled counts.
- Median elapsed time for a warmed engine comparison across the 128 cases was 4.07 s under concurrent testing. One two-hour closure with a 255-minute study and 4,282 detailed links took 108.97 s under concurrent load. Timings differ across hardware and load. Allow for slow cases.

## How to reproduce

Use START_HERE.txt to install and start the API. In a second PowerShell window from Causalis_AI run the following commands. The full matrix is optional and can take considerable time. The two output files are new runs. The sparse script uses the bundled zero-use case list unless given two paths to UTF-8 JSONL results.

```powershell
.\.venv\Scripts\python.exe scripts\verify_local.py
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts\check_roads.py | Out-File -Encoding ascii replay-local.jsonl
.\.venv\Scripts\python.exe scripts\check_roads.py --fresh | Out-File -Encoding ascii fresh-local.jsonl
.\.venv\Scripts\python.exe scripts\check_sparse.py replay-local.jsonl fresh-local.jsonl
```

See docs/checks for input configurations, run identifiers, model hashes, timings, logs and comparison.csv. The old columns identify previous results only for the original sample. Baseline users are distinct simulated entrants. The three time columns report elapsed time per start including elapsed time for unfinished trips at cutoff. Additional seed fields apply only to initial zero-use rows. The managed_available field counts guided trials. Results files are verification records and are never fed to the simulation engine as predictions.

## Remaining release gates

The engine routes on the imported network and simulates a detailed subset per study. It does not continuously simulate every trip across Ahmedabad. Its geography uses a 2016 AMC boundary and only two explicit turn restrictions. Review current roads, restrictions and detours. Validate model behavior on independent real closures and traffic counts. Test live providers with credentials. The Windows launcher, interactive browser behavior, laptop offline operation, production deployment and resilience under operational load still require verification. See docs/ENGINE.md for import formats, assumptions and validation instructions. Retire numerical screenshots from previous builds.
