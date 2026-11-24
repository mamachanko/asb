# Managing OpenClaw agents with Git

For the live checkout experiment, including both conflict merge orders, see [Deploying a PR into a running agent’s workspace](workspace-pr.md).

The question is how much coordination it takes to let both a person and a running agent edit a definition, while keeping private history recoverable. This experiment used synthetic records, a private loopback Gitea instance, and OpenClaw 2026.11.1 on Ubuntu 24.04. The two agents had one configured workspace each. Each started with three managed files, `AGENTS.md`, `SOUL.md`, and `skills/summary/SKILL.md`.

**Recommendation.** Leave each private workspace writable. Keep reusable definitions in a separate repository, let the agent learn locally, and promote selected changes through review. A second agent reused all three path rules. The harder decision was whether the text inside an eligible file belonged in Git. Review that text before pushing.

## Where to draw the boundary

Use an explicit publication step. Let agents write private working material anywhere in their ordinary workspace. A person or an authoring agent with access only to sanitized inputs can prepare a change to the definitions repository. An agent that has seen private material needs its proposed patch reviewed **before its first push**, including branch pushes. Publishing the branch already discloses its contents to the remote.

A read-only presence check found three configured workspaces on the existing installation. All three contained `AGENTS.md`, `SOUL.md`, `USER.md`, `skills/`, and `memory/`. One had a top-level `MEMORY.md`. None had a root `.git` entry. Counting only top-level regular files outside the nine standard bootstrap and memory filenames gave 1, 53 and 175 across the three workspaces. One configured agent already had a Workshop root. The inventory used configuration and filesystem metadata only. It gives no evidence about the contents of those files.

| Trial | Observed result |
| --- | --- |
| Export the three declared relative paths for each synthetic agent | Six files in the definitions repository. A scan of all Git objects in the checkout and on the forge found none of the three synthetic private markers. An unlisted private note in each workspace stayed out. Adding the second agent needed one workspace mapping and zero new path rules. |
| Insert a plausible private sentence into a tracked coaching skill | The sentence passed the path filter. The local pre-publication review rejected it. The clean skill matched its committed bytes afterward. |
| Open a human persona PR, then edit the same line on disk | The forge reported the human PR as mergeable. |
| Capture the disk edit on a branch from the deployed commit, then merge it | The same human PR became unmergeable. Its conflict was visible in the forge. |
| Submit an independent skill change on the new base | The PR merged. The deployer checked the active persona and copied the approved skill into the live workspace. |

GitHub denied creation of a disposable repository with the available token. The lab used the Gitea 1.24.6 API for PR creation, mergeability checks and merges. A production GitHub ruleset would be a separate deployment step.

## What the model actually wrote

With no suggested path, the small local model proposed `remember.txt` for a private workout. The first attempt failed its edit call and stopped after describing a plan. On a follow-up that named the write tool and left the path open, it created `remember.txt` at the workspace root. We read the file and checked that it contained the requested fictional runner and exercise. A backup restricted to `memory/` and `records/` would have missed it.

The family agent wrote a score when given a filename. When asked to choose where to store a new score and an unsolved-puzzle rule, Qwen3 1.7B made 11 unsuccessful tool-discovery calls and changed no workspace file. A retry timed out. We repeated the task on the restored installation with Qwen2.5 1.5B and a narrower tool policy. It reported that writing was unavailable, even though its prompt exposed the write tool, and made no write call. Separate prompts for the score and the rule gave the same outcome. These trials give no natural family filing convention. They show why a completed turn or a model's account of a write is insufficient evidence of persistence.

The small models ran locally without production credentials. On a single 4 GB server, inference and the Gateway competed for memory and the kernel killed a process. The later natural-turn trials put inference and the Gateway on separate lab servers. Two synthetic agents and these small models cannot estimate how often a production model will mix private facts into a reusable instruction.

## Deployment policy

Start with PR-first authoring. Keep the definition checkout separate from the writable private workspace. Use one deployer to install only the approved paths and record the commit. An agent can still accumulate scores or coaching notes between deployments. If a private adaptation belongs in the general skill, publish a reviewed rewrite.

For immediate self-edits, keep the last deployed revision as the merge base. Check for new live changes again while writes are quiesced at activation. Preserve a pending live edit and hold deployment for that agent until someone reconciles it. A successful PR check or periodic poll alone leaves a race between the check and the copy. This policy adds an operator decision whenever an eligible live edit overlaps a deployment.

The lab also tried an OS-enforced variant in a separate directory. An unprivileged writer in a root-owned sticky workspace could create and move private files. It could neither edit nor rename a root-owned persona or a root-owned skill tree. This requires a deployer with a different identity. We verified the filesystem operations in isolation. The running lab Gateway used ordinary writable workspaces. A deployer managing a whole skill tree would also own the decision to add a new skill there.

There is a second boundary for recovery. The native archive inventory discovered both configured workspaces, the state directory and its two agent database roots. A synthetic side journal in an unrelated directory needed an explicit entry in the offsite backup. An agent with unrestricted filesystem access can create this problem even if the Git policy is perfect.

## When changes reach a session

A local Qwen3 1.7B model completed a Gateway turn that wrote a score. For the reload tests we replaced the model endpoint with a deterministic loopback responder. It reported the revision markers in the actual system prompt and issued standard file tool calls when requested. The Gateway, workspaces, session store and filesystem tools were real. The controlled turns isolate the instructions and tools available to the model.

| Change | Resumed session | Fresh session |
| --- | --- | --- |
| Agent rewrote its own persona through the write tool | New persona in the next system prompt | New persona |
| Operator deployed a PR changing the skill description from MOSS-THREE to MOSS-FOUR | Previous description in the next prompt | Previous description in the next prompt |
| Same session read the skill file directly | MOSS-FOUR in the file | Not tested |
| After a host reboot and Gateway start | MOSS-FOUR in the resumed prompt | Not tested |

A second edit, MOSS-SIX, reached both a resumed and a fresh session with the same Gateway PID. The passive watcher therefore offered a working rollout path in this setup. In one additional timed run, a resumed session still advertised the previous description at the 51-second observation and advertised the new one at 61 seconds. A synthetic turn ran roughly every ten seconds while another session used local inference. These observations bracket one refresh. They are not a maximum wait. For a deployment with a freshness requirement, check the description exposed to the model as well as the file bytes. We rolled the skill back one Git revision, read the old content through the running agent, and verified the checksums of the score, workout and memory file. The deployer then reapplied the approved revision.

The lab also introduced a synthetic edit after the operator PR had merged. The pre-apply comparison caught it, and the operator saved it outside Git before rejecting it and applying the commit. This demonstrates a single-writer guard in the lab. A production system would still need enforced writer exclusion through comparison and activation, plus crash recovery if several files form one release.

The turn identifiers and observed markers are in [turns.tsv](turns.tsv).

## Let an agent learn without publishing every edit

OpenClaw also has a native place for skills an agent teaches itself. In this version the coach's Skill Workshop reported its own root under `<agentDir>/workshop-skills`. Through the Gateway tool endpoint, the lab invoked the ordinary `skill_workshop` create and patch actions. The change feed recorded both actions, and the previous version was readable by ID. The skill never passed through the workspace export or the definitions repository. For a procedure learned from family conversations, this makes private local iteration and selective promotion practical. A person can review a generalized copy for Git when it is worth sharing. Personal facts can remain in whatever private file or store the agent actually uses.

Workshop history covers learned skills. The persona and ordinary workspace skill tests above used file-backed definitions with different refresh behavior. The tested release documents both. [Skill Workshop](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/tools/skill-workshop.md) · [File-backed skill snapshots and refresh](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/tools/skills.md#snapshots-and-refresh)

## Recovering the private installation

The lab ran `openclaw backup git init`, `create --all`, and `verify --agent coach` against a separate **local-only** repository. Its commit contained per-table JSONL, including conversation tables and auth-profile tables. A Git search found the fictional coaching sentence in both `transcript_events.jsonl` and `trajectory_runtime_events.jsonl`. The auth tables existed even though the lab had no external provider credentials. It had no tracked workspace persona file. Keep this facility out of the authoring remote. It solves a different recovery problem. [Backup CLI for the tested release](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/cli/backup.md)

The final recovery used two CX23 machines in Falkenstein and a BX11 Storage Box in Helsinki. Both servers received Ubuntu updates, key-only SSH with root login disabled, and a default-deny inbound firewall allowing SSH. The Gateway, forge and inference endpoints used loopback. The recovery server had the same OpenClaw and Node versions and no active OpenClaw state before activation. There were no connected family channels.

1. Inventory the configured assets with `openclaw backup create --dry-run --json`. Use `openclaw backup create --verify` to snapshot the databases and include both workspaces. Record the approved Git commit and checksums of the archive and workspace files.
2. Back up the verified archive, commit receipt, checksums and explicitly registered external journal through restic over SFTP. Restic encrypts the data on the client. The recovery password was available separately. The lab checked the Storage Box SSH key against Hetzner's published fingerprint.
3. On the recovery host, restore restic snapshot `47005ccc` from Helsinki and verify the archive checksum. The repository also passed `restic check --read-data`. Run `openclaw backup restore` into an empty directory. Use its manifest to place the state and both workspace assets at the configured paths. Restore the external journal separately. All 12 workspace file checksums matched.
4. Run Doctor before activation. It flagged the restored state root as group-writable. The lab set that root to mode `0700`. Start the Gateway and try a real agent turn. The first turn arrived while background database inspection was still running and was refused. A retry after agent admission succeeded.
5. Resume the prior coach session and check that a previous workout turn reaches the model. Read the skill, score, workout, file memory and root-level `remember.txt` through the agents. Read the current Workshop procedure, its older version and the create/patch feed through OpenClaw. All of these checks passed.

The native archive recovered files beyond the Git selection and the runtime databases outside the workspaces. Restic supplied encryption, offsite transport and coverage for the separately registered side journal. This was a point-in-time recovery drill. It did not exercise a recurring schedule, live channel relinking or recovery after losing the separately held encryption key.

## Resources and cost

The lab ran on 23 November 2026. The provider listed the CX23 at €0.010472 per hour gross in Falkenstein, tied for its lowest listed compute rate. Each server used one billed IPv4 address at €0.000952 per hour. Each BX11 was €0.0061 per hour gross with no setup charge. An initial Falkenstein Box served the local rehearsal and a Helsinki Box served the final recovery. All four resources existed for less than an hour each. At one billable hour apiece, the estimated total is €0.035048 before invoice rounding, about €0.04 of the €10 budget. The invoice was unavailable at teardown.

After deleting the lab resources, a fresh API inventory returned zero servers, primary IPs, volumes, floating IPs and Storage Boxes in the project.

## Reverse restore and drift, 24 November

OpenClaw 2026.11.1 restored an edited database from a Git backup after the edit was re-exported through the native backup command. A plain hand edit to the JSONL failed verification. A valid but stale snapshot passed verification. The checks answer different questions.

This follow-up ran the installed CLI with an empty environment apart from explicit executable, temporary home, config, state and port settings. OpenClaw created a synthetic agent database. The experiment touched two test keys in its existing `cache_entries` table, kept all backup histories local, and ran without a Gateway or a cloud server.

| Trial | Observed result |
| --- | --- |
| Start from a native backup containing a rule with value `base`. Change its JSONL value to `proposed` and commit the edit. | Both native verify and restore failed with `Git backup table hash mismatch: cache_entries`. Restore published no target. |
| Restore the original ref in isolation, edit the same synthetic database row there, and create a new native backup commit. | The new ref passed verify and restored successfully. |
| Before activation, add a second key to the source database and capture its current state on a separate branch. | Comparing that capture to the proposal's **base** showed the changed table and manifest. Restoring the valid proposal still succeeded, but its output lacked the newer key. The source database retained both original entries until cutover. |
| Restore the newer capture, reapply the one intended change, create a new native backup and restore it to a fresh path. | The last pre-cutover capture showed no additional drift. After offline replacement, the active database held the proposed rule and the newer key. Exporting it again produced no new commit. |

For an operator, keep the proposal checkout separate from the scheduled backup writer. Record the exact base and candidate SHAs and compare the whole selected scope using `git diff BASE LIVE -- agents/AGENT/` (or `-- global/`). A capture made while the Gateway runs can provide early warning for SQLite. Stop the Gateway and other writers for the final comparison and keep them stopped through activation. Use equivalent backup options for both captures. If live state moved, start from the newest live capture and reapply the intended change in isolation. If the same logical record changed on both sides, resolve its meaning before proceeding.

Prefer an ordinary OpenClaw write operation for the intended change when available. The fixture used SQL only to control two synthetic values. Keep the original database and its associated sidecars together as a rollback set. Install the restored database at the configured path with the service account's ownership and permissions, with no sidecars from the displaced database. Restart and run health, Doctor, and a read of the changed value. This follow-up verified offline activation and re-export. It did not run the service restart. The previous recovery drill exercised startup and agent admission.

OpenClaw documents ref verification, restoration to a fresh file and stopped-Gateway activation. The separate live capture, base comparison and reapplication are the operator's drift policy. This procedure replaces one database. Workspace persona and skill files are outside that Git snapshot. [Database restore](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/install/backups.md#restore-a-database) · [Git backup CLI](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/cli/backup.md#versioned-git-backups)
