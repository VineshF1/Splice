# Exam metrics

| Policy | Tasks | Accuracy | Answer | Tools | Steps | Cost (USD) | Cost/request | Cost/passed task | Latency p50 | Latency p95 | Tokens/request | Requests |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| always_cheap (20261128T091001Z) | 30 | 66.7% | 86.7% | 73.3% | 100.0% | 0.00939060 | 0.00014228 | 0.00046953 | 1616 ms | 5650 ms | 379 | 66 |
| always_strong (20261128T091240Z) | 30 | 60.0% | 86.7% | 66.7% | 100.0% | 0.10497000 | 0.00166619 | 0.00583167 | 903 ms | 2127 ms | 328 | 63 |
| router (20261128T091354Z) | 30 | 63.3% | 86.7% | 70.0% | 100.0% | 0.02277260 | 0.00035035 | 0.00119856 | 1593 ms | 4816 ms | 365 | 65 |

| Policy | easy | medium | hard | errors | cache hits | retries | fallbacks |
| --- | --- | --- | --- | --- | --- | --- | --- |
| always_cheap (20261128T091001Z) | 83.3% | 28.6% | 60.0% | 0 | 0 | 0 | 0 |
| always_strong (20261128T091240Z) | 77.8% | 14.3% | 60.0% | 0 | 0 | 0 | 0 |
| router (20261128T091354Z) | 77.8% | 42.9% | 40.0% | 0 | 0 | 0 | 0 |

All cost numbers are simulated.
