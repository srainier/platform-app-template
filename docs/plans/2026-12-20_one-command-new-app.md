# Plan: one-command new app

Date: 2026-12-20. Covers `platform-infra` and `platform-app-template`.

## Goal

An agent (or you) runs one command with an app name and gets back a private
GitHub repo and a live URL, with database, auth, flags, errors and tracing
working. No vendor UIs, no laptop-only files, no second person, no follow-up PR
to remember. A matching one-command teardown.

```bash
gh workflow run new-app.yml -R srainier/platform-infra \
  -f name=my-experiment -f display_name="My Experiment" -f frontend=true
```

## Where things stand

What works: the template renders non-interactively and its checks pass (rendered
today from `3aac01b` with `include_frontend=true`: pytest, ruff and pyright
green for backend and infra). The Pulumi code for both repos is sound, and the
`hello-verify` run in October proved the manual procedure end to end.

What that procedure costs per app: 8 phases, about 25 commands across two repos,
four vendor web UIs, five hand-copied secrets, two DigitalOcean tokens, one
admin-run script on a Mac, and one PR that must be merged immediately or CI
locks the app out of its database.

Not checked: live DigitalOcean, Pulumi Cloud and SaaS state. This review had
GitHub access only.

## Gaps

### A. Broken or drifting right now

1. **platform-infra CI cannot deploy.** The last `Pulumi Up` on `main`
   (2026-10-04, commit `197b674`, untrust `hello-walkthrough`) failed with
   DigitalOcean `401 Unable to authenticate you` on both firewalls. The
   `DIGITALOCEAN_TOKEN` Actions secret is revoked or expired. `main` has not
   been applied since, so the firewalls may still trust a deleted app.
2. **`trusted_app_ids` may be stale.** It still lists `hello-verify`
   (`e5edc8e2…`). If that app was torn down, the entry should go.
3. **The shared Postgres fits about two apps, not four.** The 1 GB node has
   about 22 pooled connections. `platform-pool` reserves 10 (nothing uses it:
   every app gets its own pool) and each app reserves 5, so 10 + 5n ≤ 22 gives
   n = 2. The roadmap's "roughly 4" ignores the platform pool.
4. **The template is drifting.** Dependencies are floor-only (`>=`) and locked
   at generation time, so each new app gets a dependency set nobody has tested.
   Today's render already warns that `sentry-sdk 3.1.0` has no `fastapi` extra
   and that FastAPI's `root_path` parameter is deprecated. Nothing would catch
   a real break: the template repo has no CI and no tags.

### B. Structural: why it can't be one command today

5. **Onboarding is a cross-repo cycle resolved by hand.** The firewall needs the
   app's UUID, which exists only after the app's first `pulumi up`. So every
   app needs: app deploy → admin runs `onboard-app.sh` on a laptop → script
   applies to prod directly → PR to catch `main` up → merge "NOW". This is the
   single biggest blocker, and the direct apply is a standing foot-gun.
6. **The schema `GRANT` needs `psql` as `doadmin` from an allowlisted IP.** It
   runs only from the admin's machine, through a temporary firewall hole.
7. **Every credential lives in `~/.config/platform/` on one Mac.** The guide
   depends on `pbpaste`, `open -e`, Homebrew paths, `~/mini` and logged-in
   `pulumi`, `gh` and `doctl`. A cloud agent has none of that. It typically has
   GitHub access and nothing else, so anything an agent triggers must be
   reachable through GitHub.
8. **Five SaaS values per app come from four web UIs.** Clerk, Flagsmith, Sentry
   and Honeycomb each need a click path and a look-alike-key trap.
   `setup-saas.sh` doesn't close this: it never returns a key, it creates a
   Flagsmith *project* (the free plan allows one) and a Honeycomb dataset
   nobody needs.
9. **Each new repo needs two Actions secrets and DigitalOcean GitHub-app
   access.** User accounts have no account-level Actions secrets, so this
   repeats per app.
10. **No entry point.** The procedure is prose with checkpoints. Scripts aren't
    resumable as a whole and emit no machine-readable result. `bootstrap.sh` is
    proposed in the roadmap but doesn't exist.

### C. Repeatability and lifecycle

11. **No end-to-end test.** Nothing creates and destroys an app on a schedule,
    so breakage (like gap 1) is found only when you next want an app.
12. **Teardown is manual** (admin token, destroy, stack rm, PR, repo delete,
    four SaaS cleanups). For experiments, cheap teardown matters as much as
    cheap creation, and gap 3 makes leaks expensive.
13. **Green CI doesn't mean a live app.** `deploy.yml` stops at `pulumi up`. It
    doesn't wait for the DigitalOcean deployment or run `verify-live.sh`.
14. **No token health check.** Tokens expire silently (gap 1).
15. **Generated repos carry no agent guidance** (`CLAUDE.md`/`AGENTS.md` with
    commands, layout, deploy rules), though an agent is the intended next user.
16. Already known from the roadmap and still open: anonymous `POST /api/notes`,
    public `/api/debug/error`.

## Design

Three decisions remove most of the work. The rest is plumbing.

### 1. Shared SaaS defaults for experiments

Stop provisioning SaaS per app. Create one set once and publish it from
`platform-infra` as secret stack outputs, the same way `redis_url` is already
shared:

| Service | Shared default | Why it's fine for experiments |
|---|---|---|
| Flagsmith | one server-side key | Already one shared project; per-app keys see the same flags |
| Honeycomb | one ingest key | Datasets split by `service.name`, which is the app name |
| Sentry | one `experiments` project, `server_name`/tag = app | Filter by tag; no per-app DSN |
| Clerk | one `experiments` Development application | Dev instances work on any `*.ondigitalocean.app` host; experiments share a user pool |

The app stack reads `cfg.get_secret("sentry_dsn") or platform.get_output("default_sentry_dsn")`
and so on. A scaffolded `Pulumi.prod.yaml` then needs no secrets and deploys as
committed. An app that graduates sets its own values and nothing else changes.
The existing `load-config.sh`/`check-config.sh` stay as the graduation path.

This removes gap 8 entirely and costs about 30 minutes once.

### 2. The admin half runs in platform-infra CI, not on a laptop

Keep the two token scopes (the boundary is cheap and has been verified), but
store both in `platform-infra` Actions secrets: `DIGITALOCEAN_TOKEN` (admin) and
`DO_APP_DEPLOYER_TOKEN`. Onboarding becomes a workflow:

- `onboard-app.yml` (`workflow_dispatch` and `workflow_call`; inputs `name`,
  optional `app_id`): resolve the UUID, add it to `trusted_app_ids`, **commit to
  `main` first**, then `pulumi up`, then run the `GRANT` from the runner using
  the script's existing temporary-IP logic. Commit-then-apply removes the
  "merge NOW" hazard, and `GITHUB_TOKEN` commits don't retrigger `pulumi-up.yml`.
- `offboard-app.yml`: the reverse, after the app stack is destroyed.
- All workflows that touch the prod stack share one `concurrency` group.

`onboard-app.sh` is already idempotent; it needs a `--ci` mode (skip the clean
tree check, commit instead of printing instructions) rather than a rewrite. If
you want a human gate, put the job in a GitHub Environment with required
approval: one click instead of a terminal session.

### 3. The one command is a workflow in platform-infra

`new-app.yml` holds every credential, so the caller needs only permission to
dispatch it. Steps, each idempotent so a re-run resumes:

1. Validate the name; fail if the repo, Pulumi project or DO app exists (or
   continue if a previous run created them).
2. `copier copy` at a pinned template tag with `-d` answers.
3. Create the private repo and push, using a fine-grained PAT or GitHub App
   stored as `REPO_ADMIN_TOKEN` (Administration, Contents, Secrets, Workflows).
4. Set the new repo's two Actions secrets (app-deployer token, Pulumi token).
5. `pulumi stack select --create prod` and `pulumi up` on the app stack with
   the app-deployer token.
6. Call `onboard-app.yml`.
7. Poll the DO deployment, then run `verify-live.sh`.
8. Write repo URL, app URL and app UUID to the job summary and as outputs.

`destroy-app.yml` mirrors it and requires typing the app name to confirm.

A thin `scripts/new-app` wrapper (dispatch, watch, print the URL) gives the
literal one command for a terminal. An agent calls the same workflow.

One-time prerequisite: set the DigitalOcean GitHub app to **All repositories**.

## Work plan

### Phase 0: restore health (about an hour, mostly yours)

- [ ] Rotate `DIGITALOCEAN_TOKEN` in platform-infra Actions secrets; re-run
      `Pulumi Up` on `main` and confirm it applies cleanly.
- [ ] Reconcile `trusted_app_ids` with the apps that actually exist.
- [ ] Merge or close template PR #12.
- [ ] Note token expiry dates; prefer non-expiring or calendar the renewal.

### Phase 1: remove per-app inputs (about a day)

- [ ] **Yours:** create the shared Clerk app, Sentry project, Honeycomb key and
      Flagsmith key once and store them as platform-infra config (README,
      "Shared SaaS defaults").
- [x] platform-infra: export `default_*` outputs; document them.
- [x] Template: optional per-app config falling back to platform defaults;
      Sentry events tagged with the app name.
- [x] Template: delete `setup-saas.sh`; turn `credentials.md` into a
      "giving an app its own credentials" page.
- [x] Capacity: `platform-pool` removed, per-app pool cut to 3, ceiling of
      about 7 apps documented.
- [ ] **Yours:** DigitalOcean GitHub app → All repositories.
- [ ] Live run of a new app on the shared defaults (needs Phase 0 and the two
      items above).

### Phase 2: onboarding in CI (about a day)

- [x] `onboard-app.sh --ci`; `onboard-app.yml`; `offboard-app.sh`;
      `offboard-app.yml`. List edits tested against a local Pulumi backend.
- [x] Shared concurrency group across `pulumi-up`, onboard and offboard
      (previews don't write, and Pulumi Cloud locks the stack anyway).
- [ ] Prove it live, then delete the laptop fallback from both READMEs.

### Phase 3: the one command (one to two days)

- [ ] **Yours:** `REPO_ADMIN_TOKEN` and `DO_APP_DEPLOYER_TOKEN` as
      platform-infra secrets (README, "Secrets for the app workflows").
- [x] `new-app.yml` and `destroy-app.yml`; `scripts/new-app` wrapper. Linted,
      not yet run live.
- [x] Template `deploy.yml`: wait for the deployment and run `verify-live.sh`.
- [x] Template: root `CLAUDE.md`.
- [ ] After the first green canary: shrink `new-app-guide.md` to the command,
      what it does, and how to recover each step.

### Phase 4: keep it working (about a day)

- [x] Template CI: render three variants and run every check, on push and
      weekly.
- [ ] Tag template releases (`new-app.yml` already takes a `template_ref` and
      copier uses the latest tag by default).
- [x] `sentry-sdk` extra removed.
- [ ] FastAPI `root_path` deprecation: needs a live check of how App Platform
      forwards `/api` before changing; add upper bounds on major versions.
- [x] Canary workflow (`new-app` → verify → `destroy-app`), manual for now.
- [ ] Give the canary its weekly schedule once it has passed live.
- [x] Token health job, weekly.
- [ ] Align Python and action versions across both repos (3.13 vs 3.14,
      `checkout@v4` vs `@v6`).

### Later, if wanted

- Pulumi OIDC and ESC to remove stored Pulumi and DO tokens from app repos.
- A `graduate-app` workflow that creates a dedicated Sentry project and
  Honeycomb key by API, and prompts for a dedicated Clerk app.
- Custom domains (`dns.py` is a stub), needed before any Clerk production
  instance.
- Auth on `/api/notes`; gate `/api/debug/error`.

## Decisions (agreed 2026-12-20: yes to all three recommendations)

1. **Shared SaaS defaults for experiments?** Recommended: yes. It is the
   difference between zero and five manual values per app. The cost is a shared
   Clerk user pool and one Sentry project until an app graduates.
2. **Onboarding fully automatic, or one approval click?** Recommended:
   automatic. You hold both roles, and the workflow can only add a firewall
   entry for an app that already exists in your DO account.
3. **Stay on a user account or move the repos to a free GitHub org?**
   Recommended: stay for now. The central workflow sets per-repo secrets, so org
   secrets aren't needed. Revisit with OIDC.

## To verify before building

- A fine-grained PAT with Administration write can create repos under a user
  account (otherwise use a GitHub App or a classic `repo` token).
- GitHub-hosted runners reach the DO Postgres public host once their IP is
  allowlisted (the laptop flow suggests yes; propagation took up to minutes).
- Whether one shared Clerk Development instance has user or rate limits that
  matter for your experiments.
