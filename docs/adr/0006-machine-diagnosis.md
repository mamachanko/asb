# Keep machine diagnosis separate from access decisions

Proposed · 2026-12-24 · [Machine Doctor specification](../machine-doctor.md)

An operator may need a shell most when a machine has a security problem.
For example, an unexpected firewall rule needs attention even if SSH still
works and the agent environment is ready. Using a single pass or fail result
for both questions could lock the operator out of a machine they need to fix.

Keep one explicit command, `asb machine doctor`, for the full diagnosis.
It checks readiness, security, hardening, updates and any installed OpenClaw
runtime. Existing readiness and identity checks still govern access. New
security findings affect the diagnosis and its exit code. They never grant
access, revoke it or trigger repairs.

A dashboard refresh answers what is running now. It does not start a
benchmark or look up releases. **Run doctor** starts the same checks as the
command. Doctor can fetch metadata and run a temporary scanner, then remove
it. This keeps the checks available on existing machines without a separate
preparation step or a permanent installation.

Store the latest redacted diagnosis separately from readiness in the
[local inventory](../../GLOSSARY.md). A failed lookup replaces the previous
report with an incomplete one that retains any findings from this run.
Otherwise yesterday's clean report could look current after today's failed
connection. Operators can reopen the dated report offline. Deleting the
machine also removes its report.
