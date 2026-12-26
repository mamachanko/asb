# Machine Doctor

Draft specification · [Why diagnosis and access are separate](adr/0006-machine-diagnosis.md)
· [Glossary](../GLOSSARY.md)

Use `asb machine doctor [NAME_OR_ID]` for one diagnosis of a managed machine.
Today it checks readiness, gateway health and the optional local model.
Extend the same command to cover security, configuration and available
updates. Every explicit Doctor run attempts all applicable checks. There
are no quick or full profiles.

On the machine dashboard, **Run doctor** replaces **Check readiness** and
runs the same diagnosis. **Refresh** replaces **Check again** and updates
the selected machine's view. The dashboard also updates that view on entry,
when the selection changes and after an action. There is no timer. These
view updates and ordinary status requests never initiate a diagnosis.
Show the date and outcome of the last Doctor report separately from live
status and readiness. **Review findings** opens the saved report.

During a refresh or diagnosis, show the selected machine, the current
operation and elapsed time on slow steps. Identify provider requests,
SSH connections, package lookups and OpenClaw commands as they run.

## Running a diagnosis

Verify the machine's identity before inspecting it. If one check fails,
continue with independent checks that are safe to run. For example, an
unhealthy gateway needn't prevent an Ubuntu package check. A host key
mismatch prevents guest inspection over SSH.

Keep the existing readiness, setup and access rules. A new security
finding can require urgent attention while the machine remains ready for
agent use. The operator can still open a shell to investigate if access
was otherwise allowed.

Fetch fresh package and release metadata during an explicit diagnosis.
Distinguish missing security fixes from routine upgrades. Respect the
machine's OpenClaw update channel and ASB's pinned tool versions. A newer
upstream release alone doesn't establish a security issue. If a lookup
fails, report the gap instead of claiming the software is current.

## What to check

Maintain a catalogue of checks with a link to the upstream guidance or
ASB guarantee behind each one. Prefer maintained upstream checks when
they fit the machine. No check may require a subscription. The following
areas are the starting backlog.

| Scope | Checks to consider | Reference |
| --- | --- | --- |
| Both backends | Ubuntu support, outstanding security and other package updates, account privileges, credential permissions and agent tool versions | [Ubuntu security updates](https://documentation.ubuntu.com/security/security-updates/), [Ubuntu CIS profiles](https://documentation.ubuntu.com/security/compliance/usg/cis-benchmarks/) and [ASB setup](../README.md#create-and-enter-a-machine) |
| Hetzner | Effective SSH policy, separation of admin and agent access, firewall rules, listening services, automatic updates and pending reboots | [Ubuntu CIS Level 1 Server](https://documentation.ubuntu.com/security/compliance/usg/cis-benchmarks/) and [ASB guest policy](hetzner-guest.md) |
| Docker | Privileged mode, capabilities, host mounts, Docker socket access and published ports | [CIS Docker Benchmark](https://www.cisecurity.org/benchmark/docker), [Docker Engine security](https://docs.docker.com/engine/security/) and [port publishing](https://docs.docker.com/engine/network/port-publishing/) |
| OpenClaw, when installed | Gateway exposure, access rules, tool permissions, configuration problems and available releases | [OpenClaw security audit](https://docs.openclaw.ai/cli/security), [Doctor lint](https://docs.openclaw.ai/cli/doctor/lint) and [update status](https://docs.openclaw.ai/cli/update) |

Use the controls that apply to each environment. For Docker, examine the
managed container and its isolation settings. The operator's computer and
unrelated containers are outside scope. Passing selected checks does not
establish CIS compliance.

### Running the checks

On Hetzner, use OpenSCAP and the pinned Ubuntu 24.04 Level 1 Server
profile below. Verify both the release archive and the Ubuntu data stream.
Cache the compressed rules locally and verify them before reuse.

Reuse an installed scanner. If it is absent, automatically download the
scanner and its dependencies from the guest's configured Ubuntu sources.
Unpack them in temporary storage and clean up on exit. If the download
fails, retry with fresh APT indexes in that workspace. Never install
packages during diagnosis. If the scanner still cannot run, mark the
benchmark incomplete and retain all other findings.

On Docker, inspect the selected container and report each isolation
finding separately.

Preserve the upstream result when ASB deliberately differs from a
recommendation. For example, ASB gives the operator's admin account
passwordless sudo for administration. Explain that choice alongside any
benchmark finding. The agent account gaining admin privileges is a
failure.

| Tool | Fit for ASB |
| --- | --- |
| [Ubuntu Security Guide](https://documentation.ubuntu.com/security/compliance/usg/install-usg/) | The packaged installation requires an Ubuntu Pro subscription. [Canonical's source repository](https://github.com/canonical/ubuntu-security-guide) uses OpenSCAP and omits the benchmark content. |
| [OpenSCAP](https://packages.ubuntu.com/en/noble/amd64/admin/openscap-scanner) and [ComplianceAsCode](https://complianceascode.github.io/content-pages/guides/ssg-ubuntu2404-guide-cis_level1_server.html) | Ubuntu supplies the scanner. The rules are a separate dependency. The Ubuntu 24.04 Level 1 Server profile references CIS v1.0.0, while [CIS lists v2.0.0](https://www.cisecurity.org/benchmark/ubuntu_linux). Identify the exact rules used in each report. |
| [Lynis](https://cisofy.com/lynis/) | Adapts checks to the software it finds. Useful for general hardening suggestions, with different coverage from the Level 1 Server rules. |
| [Docker Bench for Security](https://github.com/docker/docker-bench-security#running-docker-bench-for-security) | Its documented container launch shares host namespaces and mounts host files. ASB already uses [container inspection](https://docs.docker.com/reference/cli/docker/container/inspect/) to check the selected machine's settings. |

### Scanner compatibility trial

On 2026-12-21, Ubuntu 24.04's OpenSCAP 1.3.9 validated the data stream
and evaluated the Level 1 Server profile in a disposable ARM64 Ubuntu
container. The scanner and its dependencies ran from a temporary
directory. The trial used these inputs from the
[ComplianceAsCode 0.1.83 release](https://github.com/ComplianceAsCode/content/releases/tag/v0.1.83).

| Input | Value |
| --- | --- |
| Archive | `scap-security-guide-0.1.83.zip` |
| Archive SHA-256 | `9537dee6d6a8e64d4869a5d6b3acb2ed0a2748230ac671c9800bc9304621fd03` |
| Data stream | `ssg-ubuntu2404-ds.xml` |
| Data stream SHA-256 | `a194696d464e7a8c3249e1e16c27245a2a5b91a8922e1190c787aed59cfff346` |
| Profile | `xccdf_org.ssgproject.content_profile_cis_level1_server` |

Of the 408 selected rules, 270 did not apply in the container, 132
passed and six failed. This exercise verified the scanner and report
format only. Use a server to evaluate coverage on Hetzner.

Read individual rule results even when the scanner returns `2`.
[OpenSCAP uses that code for failed or unknown rules](https://manpages.ubuntu.com/manpages/noble/man8/oscap.8.html).
In ASB, a failed rule is a finding and an unknown rule is a gap in
coverage. Keep the 240 rules outside the selected profile out of the
totals.

## What the operator can conclude

Lead with urgent findings and next steps in the terminal. Summarize
passing checks. Show every recommendation and its next step. Group Ubuntu
benchmark rules by assessment and make each result available through
`--review` or `--details`. With `--json`, write one redacted report containing
every check to stdout. Keep progress and prompts off stdout in JSON mode.

Report what passed, what needs attention, what could not be verified and
what does not apply. If any applicable check remains unresolved, mark the
diagnosis incomplete and keep the findings that are already known.

For example, suppose a Hetzner firewall allows public access to a port
that should be private, and the Ubuntu package repository is unreachable.
Report the firewall rule, explain which traffic it permits and recommend
reviewing it. Show the update check as unresolved. The firewall rule alone
doesn't establish whether a service is listening on that port.

Compare listening addresses with firewall rules or Docker port bindings.
Explain when the evidence leaves public reachability uncertain. The first
version does not test connections from an external host. A rule or binding
that violates ASB's access policy is itself a failure, even if a service
cannot be confirmed reachable. Identify the rule or binding. There are no
per-machine exceptions in the first version.

A confirmed absence of OpenClaw leaves the machine checks
in scope and makes OpenClaw checks inapplicable. If installed, collect
`openclaw security audit --json` and `openclaw doctor --lint --json` where
supported. If the installed release cannot provide a report, explain the
gap. A healthy gateway alone cannot establish that its configuration is safe.
Preserve OpenClaw's severity and explain how it affects the diagnosis.
Critical security findings and Doctor errors fail it. Ordinary warnings
are advisory unless they also violate an ASB rule.

Explain the risk and recommend a next step. Leave repairs to the operator
or a change to ASB. Doctor never starts a stopped machine, applies updates,
rewrites configuration or restarts services to complete a check.

## Result and retention

Exit with `1` for an access policy violation, a missing security fix, a
failed health check, a failing OpenClaw finding or an incomplete diagnosis.
Explain each reason in the report. Exit with `0` for a complete diagnosis
with no such issues, including one with routine upgrades or advice. Usage
errors retain exit code `2`.

Keep the latest redacted report for each machine in the local inventory.
Replace it on each run, including incomplete diagnoses. Remove it when
the machine is deleted. A machine that reuses the name has its own identity
and cannot inherit the report.

Use `asb machine doctor NAME_OR_ID --last` to read the saved report
offline, including its original timestamp and outcome. Return the original exit code.
Support `--json`, `--review` and `--details` for the same report.
Reading it never contacts the provider, starts new checks or replaces the
saved result.

For example, if yesterday's checks passed and SSH times out today, today's
report shows an incomplete diagnosis. The last readiness check can still
show yesterday's success. Keep the two timestamps distinct.
