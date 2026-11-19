# Scaling benchmark `smoke`

4 identical jobs per run, 1 repetitions per level. Values: mean ± std.

| workers | makespan (s) | episodes/min | sim steps/s | speed-up | efficiency | busy % | episode (s) | CPU % | deterministic |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 31.50 ± 0.00 | 7.61 ± 0.00 | 78.70 ± 0.00 | 1.00 ± 0.00 | 1.00 ± 0.00 | 99.90 ± 0.00 | 7.88 ± 0.00 | 99.00 ± 0.00 | yes |
| 2 | 20.00 ± 0.00 | 11.98 ± 0.00 | 124 ± 0 | 1.57 ± 0.00 | 0.79 ± 0.00 | 96.60 ± 0.00 | 9.67 ± 0.00 | 149 ± 0 | yes |
