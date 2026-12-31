# DEMO SCRIPT (about 90 seconds)

Silent screen recording with captions, in this order. Start with `docker compose up -d && python run.py` already running and the live feed connected.

| Time | Beat |
|---|---|
| 0:00 | Open `/`. Score panel: read the four numbers out loud: precision, recall, mean delay, faults injected. |
| 0:08 | Uninjected runs. Point at the clean replay: real trades, **zero incidents**. This is the false-positive record, and it sits beside the score, not below it. |
| 0:16 | Click the injection run. The price path with every incident marked at its event time. Then the trade-flow graph under it: the dips are missing trades, the flat gaps are silence. |
| 0:26 | Find a MISSING_TRADES row. Read the id range and the count from the evidence column. It is exact: ids are sequential, so a jump is proof. |
| 0:36 | The delay column. Explain it runs from the trade that carried the fault to the trade that revealed it, in exchange time, not from when the process noticed. A stale window's delay is the silence itself. |
| 0:46 | Press **Generate review token**, then accept one incident and reject another with a token each (a token is single use, so mint a second). A person judges each one; rejections count against precision. Go back to the dashboard and show the reviewed precision drop. |
| 0:58 | Alert log. One alert per incident, repeats folded in as suppressed, rate limited per rule. |
| 1:08 | Press **Inject and score**. New seed, new faults, new numbers, no hand-waving. |
| 1:20 | Back to the dashboard. One line on what is next (multi-venue arbitration; a committed test suite). |

## Notes

- Read the limits aloud or caption them: one symbol, one venue; 12 injected faults is a demonstration of method, not a benchmark; thresholds are hand-set from a short sample; the live run only reports the minutes it ran.
- The injection run is deterministic for seed 7 (the seeded one). Every press of the button uses a new time-based seed, so those numbers differ per press. If a take needs the same numbers twice, show the seeded run.
- The live feed card on the dashboard is real: its counts keep rising during the recording.
- To start again from scratch: `docker compose down -v && docker compose up -d && python run.py`.
- Never say that it uses models, training or prediction, that it is production-ready, or that any part comes from an employer's code. It is six hand-written rules and a measurement harness.
