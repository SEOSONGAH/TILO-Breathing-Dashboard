# Actual pilot session examples (pseudonymized)

These are real recordings, not generated sample measurements. Two participants are represented by P01/P02, each with a 5-minute baseline and their second test (5-minute reading, Static). The name-to-code key is deliberately absent.

This directory is an **additive** upload under `pilot-example/raw-sessions/`; existing `pilot-example/README.md` and aggregate JSON must not be replaced. The P01/P02 mapping was verified against the pre-existing `../pilot-summary.json` respiratory rate, cycle period and EDA aggregates.

## Files per participant

- `baseline/baseline_log.csv`, `baseline_metadata.json`
- `test2-reading/test_log.csv`, `metadata.json`, `events.jsonl`, `task_results.json`
- In each session: `sensor_segments/breathing.csv`, `hr.csv`, `interval.json`, `e4_observations.jsonl`

Four sessions contain 28 data files. `manifest.json` lists every file, record count and SHA-256. Dashboard CSV columns and row order are preserved; metadata keys are retained except identifiers/content noted below.

## Privacy transformations

- Names, session names and IDs become consistent P01/P02 placeholders. No identity key is supplied.
- Machine absolute paths become `source/P01` or `source/P02`; `baseline_path` is `../baseline`. These are portable placeholders, not live recording paths. Hardware IDs are not retained.
- All wall-clock/Unix/source/event timestamps shift by a constant **per participant**, with each baseline starting at the synthetic date 2000-01-01 UTC. Within-participant session gaps and intervals remain intact; cross-participant absolute timing does not. ISO strings retain their original timezone offset, so local strings can show 09:00 while UTC is 00:00. LSL timestamps shift to that participant's first baseline breathing sample. Small floating-point roundoff may occur in shifted timestamps; elapsed durations and sensor values are unchanged.
- E4 observations retain receive time, GSR `seen`/`counts`, status and latest `eda_us`. PPG, overlapping EDA arrays and other modality buffers are omitted. They must not be reconstructed by concatenating snapshots.
- `ecg.csv` is omitted because this example concerns breathing/EDA and dashboard linkage. The interval file inventory is updated to match. `ecg_source_time` in dashboard logs remains as a shifted timing field for schema compatibility; it does not imply ECG samples are supplied.
- Task JSON is linked by exact original session ID, participant, task type and measurement start before IDs are replaced. Question/passage/options/parameters, content URLs, random seed and pending-trial content are removed. Numeric forced-choice responses, correctness, reaction times and timing events remain. No free-text responses are retained.
- No separate task CSV was found in the selected results tree; none was fabricated or converted from JSON.

Pseudonymization removes direct identifiers here; it is not a guarantee that physiological signals cannot be linked to other data. Keep the data in the requested private repository.

## Reading the files

`breathing.csv`: `wall_time` is receive time in shifted Unix seconds (can repeat); `lsl_time` is sample time in shifted LSL seconds; `breathing` is the original waveform in unverified arbitrary units, about 17.86 Hz. Use LSL for cycle intervals; retain real artifacts. P01 Test 2 includes one original backwards timestamp step; this example deliberately does not reorder rows.

`hr.csv`: original device heart/respiration estimates, about 1 Hz. `respiration_rate` is breaths/min; `hr_low_quality` is the original device quality flag. Dashboard logs are repeated state observations at about 9 Hz, not independent raw sensor samples.

`e4_observations.jsonl`: latest conductance `eda_us` is in the logged microSiemens units. Deduplicate by `seen.gsr` for updates. No raw calibrated EDA packet stream or phasic/SCR reconstruction is claimed.

Both tests have `use_tilo=false`, phase `static`, cycle 0 and no motor position feedback. Targets are configuration references (baseline rate reduced by 30%), not proof of delivered TILO rhythm. Do not compute actual TILO phase locking from these files.

These files reproduce the saved **recording format**, not a live sensor connection. Configure actual machine paths/devices separately; the placeholders will not open live BioSync sessions. Baseline target columns can be empty because those values were only computed at its end; use baseline metadata.

No statistical generalization is warranted for n=2. Task/order/time effects are inseparable. The original files remain unchanged on the source PC.

## Repository checks

The repository was verified private with main as its default branch before this addition. Existing `pilot-example/README.md` and `pilot-summary.json` are unchanged. The prepared archive data files were checked against their SHA-256 manifest before committing; original PC recordings were not altered. This addition does not change repository visibility or grant new access.
