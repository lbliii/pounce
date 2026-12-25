# Maintenance Baseline (60-Day GitHub Actions Snapshot)

Captured on **2026-12-24** from lbliii/pounce GitHub Actions history. 902 stored workflow runs were collected, created from 2026-10-25 06:37 UTC (2:37 AM ET) to 2026-12-24 15:18 UTC (10:18 AM ET). CI, Changelog, Pages, and Issue closure gate runs start on 2026-12-05. Use this for weekly flaky-test, CI-speed, and tech-debt maintenance.

## 1. CI workflow duration baseline (p50 / p90)

Durations are measured from run_started_at to updated_at for completed runs with conclusion success or failure.

| Workflow | Event | Sampled (success+failure / all) | Created window (UTC) | Success / Failure / Cancelled | Reruns (attempt > 1) | p50 | p90 |
|---|---|---:|---|---|---:|---:|---:|
| CI | pull_request | 96/109 | 2026-12-05 .. 2026-12-24 | 87 / 9 / 13 | 8 | 4.4m (265s) | 5.8m (350s) |
| CI | push | 70/74 | 2026-12-05 .. 2026-12-21 | 65 / 5 / 4 | 1 | 4.3m (259s) | 5.5m (331s) |
| Changelog | pull_request | 64/109 | 2026-12-05 .. 2026-12-24 | 63 / 1 / 1 | 1 | 0.3m (16s) | 0.5m (32s) |
| Issue closure gate | pull_request | 143/143 | 2026-12-05 .. 2026-12-24 | 140 / 3 / 0 | 1 | 0.2m (12s) | 0.4m (25s) |
| Steward network | pull_request | 104/104 | 2026-12-10 .. 2026-12-24 | 103 / 1 / 0 | 0 | 0.2m (11s) | 0.3m (18s) |
| Steward network | push | 72/72 | 2026-12-10 .. 2026-12-21 | 72 / 0 / 0 | 0 | 0.2m (11s) | 0.4m (22s) |
| Stream endurance and worker recovery | pull_request | 69/69 | 2026-12-14 .. 2026-12-24 | 69 / 0 / 0 | 0 | 0.7m (43s) | 1.0m (62s) |
| Stream endurance and worker recovery | schedule | 11/11 | 2026-12-14 .. 2026-12-24 | 11 / 0 / 0 | 0 | 20.6m (1239s) | 20.9m (1254s) |
| Stream endurance and worker recovery | workflow_dispatch | 2/2 | 2026-12-14 .. 2026-12-14 | 1 / 1 / 0 | 0 | 20.6m (1234s) | 20.6m (1234s) |
| Deploy to GitHub Pages | push | 74/74 | 2026-12-05 .. 2026-12-21 | 71 / 3 / 0 | 0 | 1.4m (82s) | 2.1m (127s) |
| Railway Main Canary | push | 50/52 | 2026-12-14 .. 2026-12-21 | 44 / 6 / 2 | 0 | 0.5m (30s) | 2.9m (173s) |
| Railway Main Canary | schedule | 41/41 | 2026-10-25 .. 2026-12-24 | 37 / 4 / 0 | 0 | 0.2m (14s) | 0.5m (29s) |
| Railway Main Canary | workflow_dispatch | 1/1 | 2026-12-14 .. 2026-12-14 | 1 / 0 / 0 | 1 | 0.4m (22s) | 0.4m (22s) |
| Free-threaded GUI soak | schedule | 14/14 | 2026-12-11 .. 2026-12-24 | 14 / 0 / 0 | 0 | 10.5m (630s) | 10.6m (634s) |
| Benchmark Evidence | schedule | 7/7 | 2026-10-26 .. 2026-12-21 | 7 / 0 / 0 | 0 | 24.7m (1484s) | 24.8m (1488s) |
| Benchmark Evidence | release | 2/2 | 2026-12-15 .. 2026-12-20 | 2 / 0 / 0 | 0 | 24.6m (1473s) | 24.6m (1477s) |
| Benchmark Evidence | workflow_dispatch | 2/2 | 2026-12-14 .. 2026-12-15 | 2 / 0 / 0 | 0 | 15.5m (930s) | 22.7m (1363s) |
| Upload Python Package | release | 5/5 | 2026-12-05 .. 2026-12-20 | 5 / 0 / 0 | 0 | 0.9m (57s) | 1.2m (71s) |

## 2. Flaky-test and flaky-job inventory

Signals: reruns (attempt > 1), and failures that do not track a code change.

### A. Reruns that later passed

| Date (UTC) | Run ID | Workflow | Attempt 1 failure |
|---|---|---|---|
| 2026-12-14 | 49307804634 | CI (PR) | Process Workers: tests/integration/test_process_workers.py::test_process_mode_sigterm_delivers_drain_to_every_worker, AssertionError: b'' (readiness did not start with HTTP/1.1 503) |
| 2026-12-14 | 49314001177 | CI (PR) | same process-worker drain test |
| 2026-12-15 | 49632898852 | CI (push main) | same process-worker drain test |
| 2026-12-15 | 49645583914 | CI (PR) | Test (macos): tests/integration/test_worker_admission.py::test_drain_retires_idle_socket_and_shares_cleanup_budget, TimeoutError "Embedded server did not stop within the shutdown timeout" |
| 2026-12-15 | 49667981055 | CI (PR) | Test (macos): tests/unit/test_supervisor.py::TestParallelJoinTargets::test_parallel_join_finishes_in_parallel_wall_time, assert 0.503 < 0.5 |
| 2026-12-14 | 49203684976 | Railway Main Canary (dispatch) | attempt 1 failed; later attempt passed |

### B. Failures on main pushes

| Date (UTC) | Run ID | Failure |
|---|---|---|
| 2026-12-10 | 48641548021, 48642856547 | Test (macos): tests/unit/test_sentry.py::TestSentryAvailability::test_is_sentry_available_when_not_installed and free-threaded GUI tests |
| 2026-12-20 | 50637350577, 50692909605, 50697349278 | Process Workers: test_process_mode_sigterm_delivers_drain_to_every_worker, AssertionError: b''. Later main pushes passed. |

### C. Other failures

- CI PR failures on 2026-12-10 to 2026-12-13 include Ruff format or lint failures, the Sentry availability test, free-threaded GUI tests, and docs contract tests (49128968551).
- 49665652824 (PR, rerun cancelled): attempt 1 failed docs snippet and SSE hub tests.
- Railway Main Canary: 6 push and 4 schedule failures with "Railway did not serve commit ... within 900s".
- Deploy to GitHub Pages: 50181634948 and 50517049826 "No solution found when resolving dependencies" (isolated Furatena publisher); 50728415723 "Insufficient foreground contrast" in the theme screenshot check.
- Stream endurance workflow_dispatch 49198461355: "RSS grew 59.2MB during SSE stress test (limit: 50.0MB)".

### Top candidates

1. **tests/integration/test_process_workers.py::test_process_mode_sigterm_delivers_drain_to_every_worker** (Process Workers job, stock 3.14 GIL build). Failed on three rerun-passed runs (2026-12-14 to 2026-12-15) and three main pushes on 2026-12-20.
2. **macOS timing tests:** test_parallel_join_finishes_in_parallel_wall_time and the embedded shutdown timeout in test_worker_admission.
3. **Railway Main Canary deploy wait** timing out after 900s.
4. **Pages publisher install** dependency resolution.

## 3. CI parity (pull request vs push to main)

- .github/workflows/ci.yml (CI) runs on push to main and pull_request targeting main with the same jobs: stack-profile, Preflight, Lint & Format, Type Check, Test (3.14t on ubuntu and macos), Process Workers (stock 3.14), Railway Recipe, Framework Compatibility, and Coverage. There is no schedule and no job limited to one event.
- Changelog, Issue closure gate, and Steward network run on pull requests; Steward network also runs on pushes. Deploy to GitHub Pages and Railway Main Canary run on pushes to main.
- The main-protection ruleset (id 12870821, active) requires a pull request (0 approvals, extra approval for unattributed changes), blocks deletion and non-fast-forward pushes, and enables Copilot code review. It lists no required status checks and no merge queue. Classic branch protection is not enabled.
- **Recommendation:** no workflow change is needed for PR-vs-push parity. Consider adding required status checks to the ruleset so a red PR cannot merge. TODO(lawrence): decide whether CI checks should be required on main.
