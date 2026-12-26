# Machine doctor

Run `asb machine doctor NAME_OR_ID` for one managed machine. Omit the
selector in a terminal to choose one. Every new run attempts all applicable
checks. ASB doesn't start stopped machines, install software, change access
rules, repair settings, restart services or apply updates during diagnosis.

```sh
asb machine doctor sandbox
asb machine doctor sandbox --last --review
asb machine doctor sandbox --last --details
asb machine doctor sandbox --last --json
```

**Run doctor** on the machine dashboard starts a diagnosis. **Refresh**
updates the live view. The dashboard also refreshes on entry and selection
changes. It shows the last diagnosis separately from current power, setup
and readiness. **Review findings** opens that saved report. Ordinary
status, dashboard refreshes and `--last` never start a diagnosis.

During a refresh or diagnosis, the terminal shows the machine, the current
operation and elapsed time on slow steps. The summary includes every
recommendation and next step outside the Ubuntu benchmark. Benchmark rules
are grouped by assessment, with individual evidence in the review.

## Read the result

The first lines show the machine, time, outcome and what to do next. A
machine can be ready for agent access while security fixes are missing.
Doctor keeps the existing setup and readiness checks and their usual
effects, including verification of a pending reboot. The added checks
do not decide whether you can open a shell.

- Exit `0` means the diagnosis completed with passes or advice. Routine
  updates, ordinary OpenClaw warnings and differences from the server
  benchmark are advisory unless they also violate an ASB check.
- Exit `1` means a failed check or incomplete coverage. Examples include a
  missing security patch, an unexpected binding, a failed health check,
  critical OpenClaw findings, Doctor lint errors and unavailable metadata.
  Known findings remain visible when another check cannot run.
- Usage errors exit `2`. An inventory or locking error can prevent a new
  report from being saved.

Use `--review` to browse topics. Arrow keys move the selection. Enter or
a click with `ASB_MOUSE=1` opens it. Type to search, including by rule ID. Tab and Shift-Tab
cycle through assessments or move between open checks. Esc clears the
search or filter, goes back and finally closes the review. The review
needs 72 columns and 16 lines. Without an interactive terminal, review
prints details. Use `--details` directly for scrollback.

The most recent redacted report is stored under
`.asb/doctor/<machine-id>.json` in the project inventory. A new report
replaces it even when incomplete. Deleting the machine removes it.
`--last` reads the report offline and returns its original exit code.
Use the same project when switching worktrees.

`--json` or `-j` writes one object. Version 1 includes the machine name,
qualified inventory ID, backend, location, UTC `checked_at`, `outcome`,
`complete`, `exit_code`, `counts`, `checks` and optional benchmark metadata.
Each check has a topic, rule, title, status, assessment, evidence, next
action and source. Status is one of `pass`, `fail`, `advice`, `unknown`
and `na`. Upstream findings keep their original result or severity in
`upstream`. The report omits raw command output and configuration. It
can still contain operational details such as IP ranges, ports and
package versions. Treat it as private.

## What runs

| Scope | Checks and references |
| --- | --- |
| Both backends | Existing [ASB setup and tool checks](../README.md), supported Ubuntu baseline, [security and routine package updates](https://documentation.ubuntu.com/security/security-updates/), agent privileges, credential modes and listening addresses |
| Hetzner | [ASB guest policy](hetzner-guest.md), provider firewall, effective SSH settings, automatic update timers, reboot marker and the server profile below |
| Docker | [Container isolation](https://docs.docker.com/engine/security/), account, capabilities, namespaces, mounts, socket access, devices and [published ports](https://docs.docker.com/engine/network/port-publishing/) on the selected container |
| OpenClaw | Gateway and local model health, [security audit](https://docs.openclaw.ai/cli/security), [Doctor lint](https://docs.openclaw.ai/cli/doctor/lint), [update status](https://docs.openclaw.ai/cli/update) and the private Node.js executable used by the running gateway |

ASB checks ownership and uses existing pinned connections. A failed
identity check blocks guest inspection. A confirmed absence of OpenClaw
makes its checks inapplicable. If the installed release cannot return
structured results, coverage is incomplete. An up-to-date OpenClaw release
can run on a Node.js version missing security fixes. Doctor retains the
native warning and treats a reported missing security patch as urgent.

APT refreshes package indexes in temporary storage. The checks use
Ubuntu's security and updates pockets. They don't test subscriptions or
establish that every installed package receives security support.
Firewall rules, Docker bindings and listening sockets provide separate
evidence. Doctor flags departures from ASB access rules even without an
external reachability test.

## Hetzner benchmark

Both `asb machine doctor sandbox` and **Run doctor** use the installed
OpenSCAP scanner when available. If absent, Doctor downloads and unpacks
the scanner and dependencies from the guest's configured Ubuntu sources
for this run. It removes the temporary workspace on exit without installing
packages. If the first download fails, Doctor retries with fresh APT
indexes in that workspace. The scanner needs executable storage under
`/var/tmp`. If preparation fails, the diagnosis stays incomplete and
retains all other findings.

ASB verifies the [ComplianceAsCode 0.1.83 release](https://github.com/ComplianceAsCode/content/releases/tag/v0.1.83)
and its Ubuntu data stream. The initial local download is about 203 MiB.
ASB caches the compressed Ubuntu rules under `~/.cache/asb` and checks
the digest before use. Supply the original ZIP with `--archive` to skip
the download.

| Input | Value |
| --- | --- |
| Archive SHA-256 | `9537dee6d6a8e64d4869a5d6b3acb2ed0a2748230ac671c9800bc9304621fd03` |
| Ubuntu 24.04 data stream SHA-256 | `a194696d464e7a8c3249e1e16c27245a2a5b91a8922e1190c787aed59cfff346` |
| Profile | `xccdf_org.ssgproject.content_profile_cis_level1_server` |

This [Level 1 Server profile](https://complianceascode.github.io/content-pages/guides/ssg-ubuntu2404-guide-cis_level1_server.html)
references CIS Ubuntu 24.04 v1.0.0. The profile selects 408 rules. Its
results are evidence for review and do not certify compliance.

A failed rule remains visible when an effective SSH or kernel setting
agrees with the recommendation. Check persistence and scope separately.
Overlapping recommendations may share a remedy. A policy question needs
a decision before changing configuration. For example, ASB requires
passwordless sudo for admin. This does not excuse a missing sudo log,
and the agent gaining administrative rights fails Doctor.
