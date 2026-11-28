# Exam report

Generated 2026-11-28T09:16:13.244648+00:00 from stored runs in `C:\Users\LVST\Desktop\Codebases\Splice\gateway\evals\runs`.

All cost numbers are **simulated**: NVIDIA's free tier does not bill per token, so real spend is $0. `simulated_cost_usd` uses the price table in `app/config.py`.

| Policy | Run | Tasks | Pass rate | Simulated cost (USD) | Avg latency (ms) | Fallbacks | Errors | Requests |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| always_cheap | 20261128T091001Z | 30 | 66.7% | 0.009391 | 4493.0 | 0 | 0 | 66 |
| always_strong | 20261128T091240Z | 30 | 60.0% | 0.104970 | 2262.7 | 0 | 0 | 63 |
| router | 20261128T091354Z | 30 | 63.3% | 0.022773 | 4243.9 | 0 | 0 | 65 |


Router vs always_strong: simulated cost change -78.3%, pass-rate change +3.3 points

![chart](chart.png)
