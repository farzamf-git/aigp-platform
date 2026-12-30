# Contributing

Start with the architecture,
source map and relevant capability's
`BOUNDARIES.md`. Keep reusable mechanisms in their owning SDK namespace,
provider implementations behind explicit ports, and business rules in the
consumer application.

## Demo mode

These rules apply when [production/hardening.toml](production/hardening.toml)
says `mode = "demo"`. With `mode = "production"` (`production/switch.sh
production`), the production rules below apply in full. See
[docs/production-hardening.md](docs/production-hardening.md). For routine
changes in demo mode:

Target design note: these demo-mode rules relax the contributor process
only. They are not runtime relaxations. At runtime the demo differs from
production only in the relaxations listed in
[docs/production-hardening.md](docs/production-hardening.md); any other
demo shortcut is a defect.

- Keep the change focused and add or update tests only for the area you
  changed. While you work, run only the test files you are changing. Do not run
  the gate or a wider test set before landing: `tools/land.sh` runs it once (see
  [Landing a change](#landing-a-change)).
- Release, packaging and repository-ceremony tests, receipts, package builds,
  the Go verifier and browser e2e are skipped (the demo profile's `skip_tests`
  and `skip_gate_steps`). `AIGP_FULL_TESTS=1` runs them once without switching.
- A short pull request description of behaviour and checks run is enough;
  evidence labelling and full-gate reports are needed only for a release.
- You need not preserve historical canonical bytes and digests of signed plans
  (see [Contracts and evidence](#contracts-and-evidence)). Runtime digest
  verification is unchanged.
- Never relaxed: secrets and credentials, the secret scan, authorization and
  account checks, and production auth (`oidc`).

## Landing a change

These rules are for people and AI coding agents.

- Land with `bash tools/land.sh <PR> <branch>`. It waits in the one landing
  queue (it prints `QUEUED behind PR <n>`), rebases on `main`, runs the
  affected-only gate and merges. Its run is the one test run. Do not run the
  tests yourself first. Its report stays in the landing clone;
  `build/gate/land-receipt.json` (tree, selected tests, result) is also posted
  as a comment on the merged PR.
- The gate selects tests from the changed files. `TESTS="<pytest args>"` is
  optional and only adds tests; it never replaces the selection.
- One PR per task. Put all of a task's fixes (counts, baselines, docs, test
  updates) in that PR, not in follow-up PRs: each PR is one more landing.
- The full gate runs only on request (`FULL=1 bash tools/land.sh ...`, or
  `tools/local_ci.py` without `--changed-since`) or before a release. Nothing
  in `tools/land.sh` or the deploy tools starts it on its own.

## Propose and implement a change (production rules)

1. Describe the concrete problem, affected public contract and expected result.
   Include the capability owner and whether the change affects compatibility,
   authorization, persistence, provider behavior or deployment.
2. Use a branch with a focused scope. Add meaningful boundary or regression
   tests when behavior changes. Keep documentation and generated contracts in
   agreement with the implementation.
3. Run the relevant local checks, then the
   complete local gate for a release candidate.
   Report actual commands, results and limitations. Label controlled and
   provider-live evidence separately.
4. Open a pull request describing the behavior, validation and remaining risks.
   Maintainers review the final diff and its evidence before merging.

No GitHub Actions workflow, paid runner or cloud deployment is required to
contribute. A change must not publish artifacts, provision resources, rotate
credentials or invoke paid business traffic as a side effect of its tests.
Provider-live checks require their own explicitly approved scope.

## Contracts and evidence

- Preserve historical canonical bytes and digests when changing public models.
  New defaults can alter a previously signed plan even when no caller supplies
  the new field. (Waived in demo mode; see [Demo mode](#demo-mode).)
- Use scoped authorization, idempotency and atomic revision checks for
  mutations. Do not infer authority from labels, repository access or UI state.
- Keep unknown outcomes, reserved/committed amounts, usage estimates and
  business verification distinct. Avoid synthetic healthy or zero-cost values.
- Document executable integration seams and missing prerequisites. A registration
  record is not evidence that a provider resource exists.
- Never commit credentials, live tokens, account-specific evidence, private
  operator paths or customer payloads. Use neutral examples and references.

## Licensing and provenance

Submit only material you have authority to contribute. Contributions intended
for inclusion use the project's Apache 2.0 license unless separately identified
terms have been reviewed by maintainers. Do not remove existing notices or
invent copyright ownership.

Identify copied or adapted third-party material, its source, license and required
notices. Dependencies retain their own terms. Changes to licensing, attribution,
package inclusion or generated/vendor assets require explicit review; a
dependency's availability is not a license review.

See [LICENSE](LICENSE) and [NOTICE](NOTICE). There is no copyright
assignment or additional contributor agreement introduced by this guide.

Report security issues as described in [SECURITY.md](SECURITY.md), not in a public issue.

## Public export

The public copy of this repository is built from a commit, never pushed from here:

```bash
python3 tools/public_export.py --output build/public-export
```

It reads the committed tree of `HEAD` (`--ref` for another commit), keeps the allowlisted
roots, leaves out agent files, keys, wheels, build output and the live demo deployment files
(`demo.toml`, the identity snapshots, the IAM calibration records), and writes
`build/public-export/public-repository` as a new Git repository with one commit and no remote
(author and committer `farzamfan`, the GitHub no-reply address; `--author-name`, `--author-email`),
plus `receipt.json` (source commit, file hashes, excluded files and why, scan findings). It exits
1 when its scan finds an account ID, internal email or host, Cognito pool ID or CloudFront host
that is not a documented placeholder. In the copy only, guard-file comments lose their plan IDs
(`# F7.1: text` becomes `# Text`), and the scan fails on any that remain. Tests that need a live
file skip in the export (`tests/support/live_values.py`); copy `apps/console/infra/config/example.toml` to `demo.toml`
to run them. The owner reviews the receipt and pushes the public repository.
