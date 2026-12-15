# HTTP/1.1 benchmark results

Medians describe the measured trials. Brackets give the full trial range. Latency is in milliseconds, throughput counts successful requests per second and RSS is the peak sum across server processes in MiB. Drops count unsent requests. Drops and other errors are totals over all trials. CPU efficiency counts successes per server CPU second. See the [method and interpretation](README.md#benchmark-results) before comparing rows.

## Linux · Python 3.14 · chirp

[2026-12-15 artifact](artifacts/2026-12-15-main/python-3.14-process-chirp.json.gz) · 4 workers · 4 HTTP connections · 1,000 req/s target · 3 trials of 120 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 1,000 [1,000 to 1,000] | 0.329 | 0.775 [0.750 to 0.913] | 0.855 | 184.4 | 0 | 0 |
| Uvicorn | 1,000 [1,000 to 1,000] | 0.279 | 0.731 [0.708 to 0.871] | 0.819 | 233.9 | 0 | 0 |
| Hypercorn | 1,000 [1,000 to 1,000] | 0.345 | 0.751 [0.744 to 0.900] | 0.840 | 240.9 | 0 | 0 |
| Granian | 1,000 [1,000 to 1,000] | 0.329 | 0.920 [0.813 to 0.927] | 1.090 | 283.1 | 0 | 0 |

## Linux · Python 3.14 · hello

[2026-12-15 artifact](artifacts/2026-12-15-main/python-3.14-process-hello.json.gz) · 4 workers · 4 HTTP connections · 1,000 req/s target · 3 trials of 120 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 1,000 [1,000 to 1,000] | 0.354 | 0.513 [0.501 to 0.514] | 0.636 | 183.0 | 0 | 0 |
| Uvicorn | 1,000 [1,000 to 1,000] | 0.326 | 0.470 [0.439 to 0.484] | 0.605 | 159.4 | 0 | 0 |
| Hypercorn | 1,000 [1,000 to 1,000] | 0.393 | 0.567 [0.560 to 0.586] | 0.789 | 166.1 | 0 | 0 |
| Granian | 1,000 [1,000 to 1,000] | 0.323 | 0.455 [0.444 to 0.474] | 0.606 | 197.9 | 0 | 0 |

## Linux · Python 3.14t · chirp

[2026-12-15 artifact](artifacts/2026-12-15-main/python-3.14t-thread-chirp.json.gz) · 4 workers · 4 HTTP connections · 1,000 req/s target · 3 trials of 120 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 1,000 [1,000 to 1,000] | 0.368 | 0.448 [0.446 to 0.461] | 0.517 | 65.3 | 0 | 0 |
| Uvicorn | 1,000 [1,000 to 1,000] | 0.383 | 0.481 [0.460 to 0.488] | 0.531 | 312.0 | 0 | 0 |
| Hypercorn | 1,000 [1,000 to 1,000] | 0.496 | 0.590 [0.569 to 0.592] | 0.710 | 317.1 | 0 | 0 |

## Linux · Python 3.14t · hello

[2026-12-15 artifact](artifacts/2026-12-15-main/python-3.14t-thread-hello.json.gz) · 4 workers · 4 HTTP connections · 1,000 req/s target · 3 trials of 120 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 1,000 [1,000 to 1,000] | 0.291 | 0.777 [0.728 to 0.792] | 0.869 | 64.7 | 0 | 0 |
| Uvicorn | 1,000 [1,000 to 1,000] | 0.292 | 0.708 [0.640 to 0.717] | 0.851 | 220.8 | 0 | 0 |
| Hypercorn | 1,000 [1,000 to 1,000] | 0.362 | 0.758 [0.757 to 0.775] | 0.869 | 230.9 | 0 | 0 |

## macOS · Python 3.14 · chirp-10k

[2026-12-15 artifact](artifacts/2026-12-15-main/314-chirp-10k.json.gz) · 4 workers · 32 HTTP connections · 10,000 req/s target · 3 trials of 30,000 requests

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 7,485 [4,914 to 8,625] | 399.101 | 1007.377 [472.776 to 3090.366] | 1008.253 | 107.8 | 0 | 0 | 8,346 |
| Uvicorn asyncio + h11 | 9,992 [9,991 to 9,996] | 0.912 | 7.417 [2.517 to 47.080] | 11.609 | 221.5 | 0 | 0 | 7,769 |
| Uvicorn uvloop + httptools | 9,997 [9,996 to 9,998] | 0.533 | 18.100 [1.652 to 282.190] | 29.954 | 229.0 | 0 | 0 | 18,051 |
| Hypercorn | 9,642 [7,784 to 9,982] | 27.988 | 163.676 [135.192 to 975.902] | 173.871 | 226.7 | 0 | 0 | 5,987 |
| Granian | 9,988 [9,985 to 9,996] | 1.541 | 130.881 [3.715 to 205.086] | 142.554 | 242.2 | 0 | 0 | 20,530 |

## macOS · Python 3.14 · chirp-32

[2026-12-15 artifact](artifacts/2026-12-15-main/314-chirp-32.json.gz) · 4 workers · 32 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 6,702 [5,597 to 7,835] | 4.524 | 9.445 [8.847 to 15.793] | 12.487 | 88.8 | 0 | 0 | 7,960 |
| Uvicorn asyncio + h11 | 22,924 [18,771 to 47,229] | 1.123 | 5.231 [2.044 to 7.725] | 10.669 | 220.8 | 0 | 0 | 10,457 |
| Uvicorn uvloop + httptools | 91,784 [19,274 to 108,607] | 0.260 | 1.913 [0.870 to 10.893] | 5.039 | 226.1 | 0 | 0 | 33,763 |
| Hypercorn | 13,275 [3,095 to 26,744] | 2.193 | 6.780 [2.780 to 171.533] | 11.298 | 226.1 | 0 | 0 | 6,340 |
| Granian | 14,157 [6,680 to 41,058] | 0.570 | 32.551 [4.924 to 34.317] | 55.718 | 215.6 | 0 | 0 | 17,782 |

## macOS · Python 3.14 · chirp-4

[2026-12-15 artifact](artifacts/2026-12-15-main/314-chirp-4.json.gz) · 4 workers · 4 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 543 [274 to 5,235] | 2.672 | 101.201 [4.510 to 134.962] | 238.662 | 109.0 | 0 | 0 | 4,224 |
| Uvicorn asyncio + h11 | 3,338 [659 to 9,533] | 0.342 | 15.514 [2.380 to 78.605] | 43.593 | 206.5 | 0 | 0 | 6,199 |
| Uvicorn uvloop + httptools | 12,029 [6,048 to 29,240] | 0.165 | 3.042 [0.593 to 5.291] | 7.937 | 226.3 | 0 | 0 | 22,506 |
| Hypercorn | 4,078 [3,152 to 6,761] | 0.522 | 6.850 [2.599 to 8.013] | 17.239 | 200.9 | 0 | 0 | 4,431 |
| Granian | 723 [512 to 6,948] | 3.441 | 23.951 [7.883 to 44.790] | 31.107 | 210.5 | 0 | 0 | 11,938 |

## macOS · Python 3.14 · chirp-single

[2026-12-15 artifact](artifacts/2026-12-15-main/314-chirp-single.json.gz) · 1 worker · 32 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 7,644 [6,268 to 9,789] | 3.609 | 10.257 [5.891 to 11.733] | 15.448 | 41.1 | 0 | 0 | 9,640 |
| Uvicorn asyncio + h11 | 8,672 [5,767 to 18,516] | 2.820 | 9.803 [3.928 to 118.924] | 15.574 | 37.0 | 0 | 0 | 12,288 |
| Uvicorn uvloop + httptools | 23,492 [2,906 to 50,202] | 1.062 | 5.084 [1.482 to 192.787] | 26.420 | 38.7 | 0 | 0 | 33,433 |
| Hypercorn | 8,186 [5,846 to 10,499] | 2.916 | 10.887 [5.554 to 13.770] | 15.677 | 86.5 | 0 | 0 | 10,804 |
| Granian | 61,622 [50,429 to 71,161] | 0.490 | 1.126 [0.814 to 3.420] | 2.785 | 102.7 | 0 | 0 | 42,742 |

## macOS · Python 3.14 · echo-32

[2026-12-15 artifact](artifacts/2026-12-15-main/314-echo-32.json.gz) · 4 workers · 32 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 8,248 [6,546 to 9,190] | 3.460 | 10.592 [7.521 to 12.303] | 21.112 | 116.5 | 0 | 0 | 9,446 |
| Uvicorn asyncio + h11 | 36,167 [35,200 to 48,514] | 0.602 | 2.283 [1.580 to 3.773] | 4.088 | 188.0 | 0 | 0 | 11,234 |
| Uvicorn uvloop + httptools | 86,031 [56,894 to 96,362] | 0.326 | 1.199 [1.133 to 1.869] | 2.893 | 194.6 | 0 | 0 | 33,707 |
| Hypercorn | 16,461 [4,776 to 17,730] | 1.770 | 6.037 [4.078 to 48.968] | 7.532 | 195.3 | 0 | 0 | 6,096 |
| Granian | 40,457 [23,885 to 64,233] | 0.614 | 4.040 [2.120 to 12.456] | 11.002 | 187.5 | 0 | 0 | 23,877 |

## macOS · Python 3.14 · mixed

[2026-12-15 artifact](artifacts/2026-12-15-main/314-mixed.json.gz) · 4 workers · 4 HTTP connections · 500 req/s target · 3 trials of 2 s · 32 additional streams

First events precede page traffic. Rates, page latency and drops cover only page requests. First SSE p99 is the slowest of 32 starts per trial.

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | First SSE median | First SSE p99 | SSE gap p99 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 499 [396 to 500] | 1.322 | 12.924 [1.861 to 242.571] | 16.152 | 92.7 | 147 | 0 | 3.221 | 5.902 | 107.763 |
| Uvicorn asyncio + h11 | 474 [463 to 500] | 0.933 | 79.439 [2.562 to 88.165] | 109.148 | 178.2 | 127 | 0 | 5.027 | 7.908 | 107.784 |
| Uvicorn uvloop + httptools | 500 [498 to 500] | 0.639 | 1.544 [1.311 to 2.098] | 4.082 | 232.7 | 4 | 0 | 4.010 | 5.679 | 101.889 |
| Hypercorn | 500 [237 to 500] | 1.141 | 3.774 [1.883 to 232.690] | 6.199 | 206.3 | 522 | 0 | 3.363 | 5.175 | 103.161 |
| Granian | 500 [401 to 500] | 0.622 | 1.598 [1.034 to 86.374] | 2.792 | 242.9 | 176 | 0 | 3.425 | 5.619 | 103.291 |

## macOS · Python 3.14t · chirp-10k

[2026-12-15 artifact](artifacts/2026-12-15-main/314t-chirp-10k.json.gz) · 4 workers · 32 HTTP connections · 10,000 req/s target · 3 trials of 30,000 requests

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce sync | 9,994 [9,905 to 9,995] | 1.076 | 85.935 [3.452 to 396.648] | 101.327 | 50.7 | 0 | 0 | 10,191 |
| Uvicorn asyncio + h11 | 9,994 [9,334 to 9,995] | 0.661 | 23.589 [2.030 to 297.473] | 45.065 | 247.5 | 0 | 0 | 8,670 |
| Uvicorn uvloop + httptools | 9,994 [9,993 to 9,995] | 0.423 | 12.281 [1.625 to 46.481] | 15.884 | 256.6 | 0 | 0 | 17,686 |
| Hypercorn | 9,984 [7,087 to 9,994] | 13.032 | 90.073 [25.528 to 1233.695] | 93.729 | 223.5 | 0 | 0 | 4,934 |
| Granian | 9,985 [9,961 to 9,989] | 0.812 | 111.948 [6.171 to 151.956] | 125.297 | 57.5 | 0 | 0 | 19,016 |
| Pounce async | 9,804 [9,488 to 9,996] | 1.466 | 164.703 [57.176 to 218.687] | 176.043 | 58.2 | 0 | 0 | 6,812 |

## macOS · Python 3.14t · chirp-32

[2026-12-15 artifact](artifacts/2026-12-15-main/314t-chirp-32.json.gz) · 4 workers · 32 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce sync | 25,425 [20,486 to 38,027] | 1.161 | 3.053 [1.537 to 10.124] | 5.902 | 53.7 | 0 | 0 | 11,041 |
| Uvicorn asyncio + h11 | 38,368 [37,221 to 43,300] | 0.770 | 2.156 [1.809 to 5.094] | 5.404 | 247.3 | 0 | 0 | 12,340 |
| Uvicorn uvloop + httptools | 41,356 [17,752 to 81,444] | 0.451 | 7.399 [1.703 to 15.973] | 21.254 | 257.2 | 0 | 0 | 28,372 |
| Hypercorn | 3,452 [3,171 to 22,187] | 5.617 | 58.860 [3.331 to 66.432] | 122.050 | 251.2 | 0 | 0 | 4,767 |
| Granian | 30,467 [8,807 to 47,508] | 0.590 | 8.238 [3.220 to 38.004] | 20.489 | 64.3 | 0 | 0 | 20,367 |
| Pounce async | 13,948 [3,610 to 30,224] | 1.696 | 12.730 [3.331 to 46.437] | 30.387 | 65.5 | 0 | 0 | 6,278 |

## macOS · Python 3.14t · chirp-4

[2026-12-15 artifact](artifacts/2026-12-15-main/314t-chirp-4.json.gz) · 4 workers · 4 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce sync | 18,025 [3,050 to 18,703] | 0.192 | 0.918 [0.549 to 14.888] | 2.314 | 53.5 | 0 | 0 | 10,844 |
| Uvicorn asyncio + h11 | 6,955 [5,919 to 21,334] | 0.277 | 2.793 [0.375 to 7.418] | 21.201 | 247.1 | 0 | 0 | 8,460 |
| Uvicorn uvloop + httptools | 34,035 [21,387 to 38,113] | 0.098 | 0.449 [0.272 to 1.212] | 2.272 | 256.7 | 0 | 0 | 18,417 |
| Hypercorn | 7,591 [5,989 to 9,648] | 0.426 | 2.166 [1.225 to 3.150] | 6.999 | 252.1 | 0 | 0 | 4,290 |
| Granian | 23,237 [14,819 to 25,970] | 0.145 | 0.791 [0.318 to 1.691] | 1.620 | 61.2 | 0 | 0 | 13,149 |
| Pounce async | 16,954 [14,004 to 18,449] | 0.214 | 0.640 [0.623 to 1.145] | 1.762 | 49.9 | 0 | 0 | 7,259 |

## macOS · Python 3.14t · chirp-single

[2026-12-15 artifact](artifacts/2026-12-15-main/314t-chirp-single.json.gz) · 1 worker · 32 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce | 7,113 [3,764 to 8,312] | 4.326 | 9.335 [8.288 to 26.768] | 13.168 | 45.5 | 0 | 0 | 7,852 |
| Uvicorn asyncio + h11 | 8,427 [4,640 to 12,808] | 3.506 | 10.139 [5.071 to 43.096] | 18.847 | 45.9 | 0 | 0 | 10,529 |
| Uvicorn uvloop + httptools | 25,804 [20,024 to 26,294] | 0.885 | 6.009 [3.893 to 12.183] | 18.017 | 47.8 | 0 | 0 | 36,358 |
| Hypercorn | 5,027 [4,527 to 7,733] | 6.137 | 12.012 [8.901 to 15.770] | 17.161 | 107.9 | 0 | 0 | 6,224 |
| Granian | 20,916 [20,187 to 35,608] | 1.017 | 8.221 [5.214 to 9.652] | 17.723 | 54.1 | 0 | 0 | 27,351 |

## macOS · Python 3.14t · echo-32

[2026-12-15 artifact](artifacts/2026-12-15-main/314t-echo-32.json.gz) · 4 workers · 32 HTTP connections · uncapped · 3 trials of 3 s

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | Req/CPU s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce sync | 33,112 [30,125 to 37,578] | 0.866 | 2.068 [1.328 to 2.974] | 3.913 | 53.0 | 0 | 0 | 14,404 |
| Uvicorn asyncio + h11 | 41,215 [8,128 to 47,650] | 0.697 | 2.140 [2.020 to 68.375] | 3.484 | 215.1 | 0 | 0 | 12,204 |
| Uvicorn uvloop + httptools | 4,514 [3,196 to 124,070] | 3.154 | 53.378 [0.683 to 61.643] | 71.789 | 197.5 | 0 | 0 | 20,705 |
| Hypercorn | 2,942 [2,096 to 17,969] | 6.744 | 51.444 [4.163 to 83.782] | 183.732 | 192.0 | 0 | 0 | 5,924 |
| Granian | 40,887 [29,371 to 47,509] | 0.466 | 4.649 [3.017 to 6.704] | 9.297 | 53.1 | 0 | 0 | 17,710 |
| Pounce async | 23,617 [16,336 to 26,695] | 1.037 | 3.929 [3.320 to 12.673] | 8.401 | 59.9 | 0 | 0 | 7,558 |

## macOS · Python 3.14t · mixed

[2026-12-15 artifact](artifacts/2026-12-15-main/314t-mixed.json.gz) · 4 workers · 4 HTTP connections · 500 req/s target · 3 trials of 2 s · 32 additional streams

First events precede page traffic. Rates, page latency and drops cover only page requests. First SSE p99 is the slowest of 32 starts per trial.

| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors | First SSE median | First SSE p99 | SSE gap p99 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Pounce sync | 448 [430 to 487] | 1.135 | 87.514 [32.096 to 194.707] | 126.053 | 48.2 | 213 | 0 | 7.997 | 11.483 | 135.230 |
| Uvicorn asyncio + h11 | 404 [370 to 500] | 3.923 | 60.054 [2.204 to 80.949] | 73.660 | 250.0 | 444 | 0 | 8.301 | 14.917 | 111.498 |
| Uvicorn uvloop + httptools | 500 [500 to 500] | 0.745 | 1.489 [1.162 to 3.695] | 5.275 | 262.0 | 0 | 0 | 0.739 | 2.179 | 103.100 |
| Hypercorn | 500 [495 to 500] | 0.966 | 2.570 [1.897 to 34.386] | 4.131 | 255.0 | 10 | 0 | 1.440 | 3.390 | 101.760 |
| Granian | 500 [90 to 500] | 0.914 | 11.172 [2.759 to 1231.081] | 19.122 | 61.9 | 747 | 0 | 0.995 | 2.128 | 103.300 |
| Pounce async | 500 [494 to 500] | 1.122 | 5.445 [3.377 to 29.835] | 6.594 | 52.4 | 11 | 0 | 1.592 | 3.608 | 103.284 |
