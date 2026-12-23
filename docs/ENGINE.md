# Ahmedabad 2.4 | controlled evaluation

## Movement and assumptions

The same seeded departures are compared across open, closure and managed policies. Each minute, the model interpolates a synthetic IST weekday or weekend profile. Regional trip rates start at 0.14 per minute times a bounded population proxy and exp(−0.035 × dry minutes). Local trip rates start at 0.009 per minute times a road access proxy and exp(−0.28 × dry minutes). A morning and evening tilt of 35% changes the local direction mix. Starts are Poisson draws. These coefficients have no field calibration. Changing the study area changes the sampled population. Compare policies within a run.

The local model assigns an activity centre to each eligible 1.6 km grid cell using road types, junction degree, proximity to cell centre and a mapped hospital indicator. Candidate access points near the study area connect to at most two nearby centres within 2.8 km. Each direction must have a turn-aware dry route of at most five minutes. The centre selection is independent of the closure and test journey. No trip is forced to use the closed segment.

Optional CSV weights under Advanced settings use header `node,home,activity`. Each row supplies two relative multipliers from 0 to 4, with 1 as default. Home applies at the access point and activity at the centre. Use up to 5,000 unique mapped nodes. Check unused rows. These weights cannot be combined with the O-D count import. Weights describe scenarios and do not constitute verified demand.

Check the exposure panel before interpreting differences. For each seed it counts distinct baseline trips entering a selected direction during the closure window. Directional entries can count a vehicle several times across a stretch. A test journey is a separate route query and carries no volume. A dry path through the site establishes potential for exposure only. Zero users means the trial cannot establish traffic impact. Low counts and inconsistent exposure across seeds warrant more data. Decimal minutes remain in exports for calculations.

The server stores exact modeled repeats in SQLite or optional PostgreSQL. The browser worker runs Python locally. Text planning is deterministic parsing. No active LLM or learned travel demand model. Full graph searches supply dry baseline paths, a sample of affected detours and O-D/hospital probes. The detailed simulation uses an extracted neighborhood and selected routes. Detour containment checks inserted paths only. It cannot show completeness. A held trip can reflect a truncated graph. Outside this area probes use free-flow travel times. Only two explicit turn restrictions exist in the bundled map. Its ward vintage is 2016. Review all locally relevant turns, one-ways, closures, lanes and street access before use.

FIFO admission uses a headway of one divided by effective vehicles per minute. Travel events retain fractions of minutes. Weather, background load and a heuristic junction shift affect capacity. A vehicle in a downstream queue occupies its previous road until admitted. Origins wait externally. No-path trips wait separately and retry at routing refreshes. There is no forced override of storage. Severe loads can gridlock. Routing uses turn-aware shortest paths with all strategies refreshing at both closure boundaries and every ten simulated minutes. Trips replan on blocked next links. Managed guidance considers only trips exposed in the paired baseline. Compliance is deterministic by trip ID. Only designated roads receive a routing discount. The capacity shift does not implement field signal cycles. Do not infer an optimal diversion from it.

Queue delay integrates FIFO waiting, excluding no-path time (reported separately). Transfer holds are a subset of queued vehicles. Red spillback means a waiting transfer in this model. Peak queue and blocked-link minutes use minute-end samples. Replay labels name the minute sampled. Recovery compares first-seed queue excess with max(5 vehicles, rounded 5% of peak excess) through the cutoff, requiring five samples except for minimal excess. Recovery does not prove network clearance.

Elapsed/start sums completed durations and elapsed time of every remaining trip divided by all starts. It is censored at the horizon. Matched mean uses IDs finishing in all three policies per seed. Completed-only means can be biased. Compare counts, delay and held time together. Replicate intervals are descriptive P10-P90 across seeds, not calibrated prediction intervals. The first seed supplies maps and route probes. Hospital times are point estimates for road access only. Nearest targets can differ across policies.

## Import aggregate O-D departures

Use Advanced settings and paste CSV with this header. This synthetic format example uses two map nodes. Check the origin/destination IDs in the dashboard.

```csv
minute,origin,destination,count
45,n_11693538815,n_3737073725,10
46,n_11693538815,n_3737073725,12
```

The first minute of warm-up is 0. With a 17:30 start and 45-minute warm-up, 45 means 17:30. Each row gives trips departing at that minute. Missing minutes are zero. Supply the entire study period, including recovery, and use unique combinations of minute and endpoints. Server config field od_counts takes arrays in that order with integer minute and count. Limit 32 pairs, 2,000 rows and 15,000 starts. Imports replace synthetic arrivals and background load. Clear the field to restore synthetic demand. Counts are unverified. Directional junction counts alone are not O-D departures. Never count the same trip once per intersection. Use a separately estimated O-D matrix or vetted survey. Runs and JSON exports include these inputs.

## Check independent data

Use observed baseline trips for an open-road policy, and recorded closure conditions for the corresponding policy. Hold back validation dates from calibration. Export JSON. Prepare a CSV with header:

```
policy,phase,kind,time_ist,origin,destination,observed_minutes
```

Use baseline, closure or managed_diversion, phase before_closure, during_closure or after_reopen, and kind od or hospital. For time_ist use YYYY-MM-DD HH:MM matching the exact snapshot (warm-up start plus probe minute). Use the node IDs from od_endpoints and, for hospital, the actual probe hospital_id. One independent aggregate per exact combination. Run python scripts/validate_observations.py export.json observations.csv for mean absolute error and signed bias. It compares point estimates, not all vehicles or ambulance response. Coordinate field surveys and agree on holdout criteria with officers. No observations were supplied here.

## Release gates

Keep this on loopback with non-sensitive inputs. A public service still needs authorized data use, authentication, role separation, TLS, resource limits, monitoring, backups and restore exercises, load tests, real provider checks and field validation. No PostgreSQL, Docker, commercial map or live speed test is claimed. TomTom tests used fixtures including partial failure and stale expiry. Matched speeds are static directional inputs, not counts. The time shown is retrieval time when the measurement timestamp is unavailable. Applying congestion on top of observed speeds can double count delay. Rain is a scenario setting. Production incident management is outside this build.
