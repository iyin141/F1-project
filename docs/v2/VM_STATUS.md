# F1 Control Room on the VM: current state (2026-12-13)

One page for whoever works on the VM next. It sums up the dated records; the details stay in them:
`docs/v2/VM_RESULTS_2026-11-25.md` (bring-up, switch-over, frontend, Lighthouse, MCP) and `docs/v2/PROGRESS_2026-11-30.md`
(the completion run and the 2026-12-01 fixes). Nothing here was re-measured on 2026-12-13; each line says where it comes from.

## Where it runs

| What | Where |
|---|---|
| API stack | `~/F1-project-v2` on the Oracle VM, compose project `f1-project-v2`, 19 services (PROGRESS 2026-11-30, "Stack status") |
| Public address | `https://api.f1controlroomdocs.com`: the host nginx keeps TLS and proxies to the stack's nginx on `127.0.0.1:8088` (switch-over 2026-11-25) |
| VM-only files | `.env`, `docker-compose.override.yml` (a copy is `scripts/vm/docker-compose.override.vm.yml`), `deploy/nginx/.htpasswd`; never in git |
| App (Next.js) | Vercel, `https://app.f1controlroomdocs.com`; taken out of the VM stack on 2026-11-30 (e97d509) |
| Legacy v1 stack | `~/F1-project`, stopped and disabled (`systemctl disable --now f1-project`); rollback script `~/f1-rollback.sh` |
| Code on the VM | not a git checkout: the code was sent from the PC, and from now on by the deploy workflow |

## How to deploy

Push the branch to `release` (`git push origin v2/integration:release`) or run **Deploy F1 API to vm** by hand from the Actions tab
(dry run first). What it does and the secrets it needs: `docs/v2/VM_RUNBOOK.md`, section "Deploying from GitHub Actions".
`v2/integration` is the branch the VM runs; it is one commit ahead of the default branch `All_Endpoints_integrated` (6a7ed6e, 2026-12-06).

## Done

Everything in the README's DEFERRED-VM table marked **done**: stack on arm64, Neon migration, switch-over, 10-route snapshot,
Stewards (10 of 10 end-to-end after the q007 reference fix), MCP service, TracingInsights fallback, public 50-route run, the
86-check `full_e2e.py` and the 19-page browser sweep (2026-12-01, all pass).

## Not recorded

- **The 2026-12-06 chaos commit (6a7ed6e)** adds `chaos_backfill` for 2018 to 2026 and turns Kumo on in `worker-t3`. No record
  says it was deployed or that `chaos_backfill` ran on the VM. Deploy it, then run it and record the result here:
  `docker compose exec -T web python manage.py chaos_backfill` (it waits out FastF1's limit of 500 calls an hour, so expect hours).

## Running the open VM jobs from GitHub

`.github/workflows/vm-jobs.yaml` (Actions > F1 VM job > Run workflow) starts one job in the background on the VM and returns:
`chaos_backfill` (pick the seasons; deploy 6a7ed6e or later first), `populate_telemetry` with `--force` for one session,
`fetch_regulations` (the missing 2022 and 2024 Technical and 2026 Section C, then ingest), and `status`, which shows what is running
and the end of each job's newest log in `~/f1-jobs/`. It uses the deploy workflow's secrets. The Mendeley cross-check is not in it: it
needs the dataset CSV downloaded to the VM first. `KumoRelational` needs code, not just a run.

## Open

| Item | Who | Source |
|---|---|---|
| F1TV login (`FASTF1_AUTH=token`): live position data and seasons missing from the cache | you (password, subscription) | runbook step 6 |
| Delete Neon and `~/F1-project` (26 GB cache, venv) once the rollback window is over | you | VM results, Disk; PROGRESS Open |
| Root LICENSE (MIT suggested), `main` branch and `v1.0` tag, PyPI for the Python client | you | VM_TAKEOVER 4.3 |
| Rotate the webshare proxy password; keep or replace the v2 `SECRET_KEY` | you | VM_TAKEOVER 4.3 |
| Race-hub LCP 4.47 s against 2.5 s; not re-measured after 050ee2b | app | README DEFERRED-VM |
| Mendeley SC cross-check and DNF mapping check | VM | README DEFERRED-VM |
| `populate_telemetry --force` (time channel on old rows) | VM | README DEFERRED-VM |
| `KumoRelational`; Canada calibration check | VM | README DEFERRED-VM |
| Live fetch of the missing regulations (2022 and 2024 Technical, 2026 Section C) | VM | README DEFERRED-VM |
| Hero GIF for the README | you or the app | README DEFERRED-VM |
| e2e test key `e2e-test@example.com` is deactivated, not deleted | VM | PROGRESS Open |

## Rules on this VM

The VM is shared with Learnly and Oja (`~/nexvia`), Folio, PaperLens, the video pipeline, Firecrawl and others. Never stop,
prune or reconfigure anything that is not F1, never run a global `docker compose down` or `down -v`, never `source` `.env`,
and keep commit messages free of Claude attribution lines.
