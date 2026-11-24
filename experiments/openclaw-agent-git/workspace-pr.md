# Deploying a PR into a running agent's workspace

On 24 November 2026, one synthetic coach ran on OpenClaw 2026.11.1 and Node 24.22.1. Its configured workspace was a Git checkout of a private Gitea repository on the lab VPS. The checkout started at a detached commit. The tracked files were `AGENTS.md`, `SOUL.md`, and `skills/scoring/SKILL.md`. A private, untracked workout file lived alongside them. The forge, model, and Gateway listened on loopback. Production files and databases played no part.

## What upstream recommends

The v2026.11.1 workspace guide recommends private Git for workspace backup. Its ongoing workflow commits and pushes local changes. Its migration workflow clones a workspace, configures the agent path and verifies it before starting the Gateway. It warns against committing raw chat dumps and secrets. We found no procedure there for pulling a merged PR into a running workspace, publishing simultaneous live edits, or deciding which writer wins. [Workspace Git and migration guide](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/concepts/agent-workspace.md#git-backup-recommended-private)

The persona guide encourages keeping `SOUL.md` versioned and explicitly invites the running agent to rewrite it. The prompt documentation describes different delivery mechanisms depending on the agent harness. Our next-turn result applies to the configuration tested here. [Persona guide](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/concepts/soul.md) · [System prompt](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/concepts/system-prompt.md)

For ordinary file-backed workspace skills, passive discovery is documented. With watching enabled, a background worker scans about once a minute and existing sessions can receive the updated catalog on a subsequent turn. The Git transport and conflict policy below were our experiment design. [Skill snapshots and refresh](https://github.com/openclaw/openclaw/blob/v2026.11.1/docs/tools/skills.md#snapshots-and-refresh)

## Clean deployment

PR 1 changed the response marker in `SOUL.md` and the description and body of the scoring skill. It merged into the forge's `main`. The deploy step ran these commands in the **configured workspace**, with the Gateway running throughout.

```sh
git fetch origin
git merge --ff-only origin/main
```

| Observation | Persona marker in prompt | Skill description in prompt |
| --- | --- | --- |
| Before PR 1 | FIR-ONE | MOSS-ONE |
| After merge, before deployment | FIR-ONE | MOSS-ONE |
| Resumed session after deployment | FIR-TWO | MOSS-ONE |
| Fresh session after deployment | FIR-TWO | MOSS-ONE |

A read tool call at that point returned MOSS-TWO in the actual skill file. We checked prompt visibility by giving the real Gateway a loopback responder that reported the markers in its incoming system message. This isolates what OpenClaw sends to the model from whether a generative model chooses to repeat it.

A later resumed turn saw MOSS-TWO in its prompt with the same Gateway process. A clean rollout therefore needed a fetch and fast-forward, followed by a runtime check of the skill catalog. This trial used a file-backed workspace skill.

## Overlapping edits with both merge orders

**Operator merges first.** With PR 2 open, we asked the coach to rewrite its own `SOUL.md`. Local Qwen3 1.7B made one successful OpenClaw write call. It failed to produce a final answer, so the turn returned an error. The file contained FIR-LIVE, and a subsequent Gateway turn received FIR-LIVE in its prompt. We used the actual bytes and did not repeat the write.

1. The forge still reported PR 2 as mergeable. It merged, updating the same line to FIR-THREE on `main`.
2. In the active workspace, `git fetch` succeeded and `git merge --ff-only origin/main` exited 1. We checked that the live file was byte-for-byte identical to its pre-apply contents. The next turn still received FIR-LIVE.
3. We reviewed and committed just `SOUL.md` on the workspace's deployed base and pushed that commit to a branch. The resulting capture PR, number 3, conflicted with `main`. An actual merge in the author checkout named `SOUL.md` as the conflicting path.
4. In the author checkout we chose the operator's response marker and kept the agent's cue as a separate instruction. We pushed the resolution, waited for the forge to recalculate mergeability, then merged PR 3 with a merge commit. Because that merge retained the capture commit as an ancestor, the live checkout could fast-forward to the reconciled revision. Its next turn received both FIR-THREE and FIR-LIVE. A squash merge would require a different checkout reconciliation step.

**Agent capture merges first.** We opened another operator PR, number 4, and repeated the live edit using a deterministic model response through OpenClaw's write tool. The forge considered PR 4 mergeable while the change was only on disk. It **still** considered PR 4 mergeable after the agent's capture was pushed and opened as sibling PR 5. After PR 5 merged into `main`, PR 4 became unmergeable. We left the conflict unresolved for the final observation.

The Gateway PID stayed the same across the trials. The untracked workout survived. A scan of the objects in the author checkout after fetching the forge refs found no private workout marker. The capture was explicitly scoped to one reviewed path. Git alone cannot tell whether an eligible file contains private prose.

## Operator choices illustrated by the experiment

Record the deployed SHA. Fetch the proposed revision and inspect the local changes to managed paths against that SHA. If a managed file is dirty, preserve and locally review its patch before pushing it. Capture against the deployed SHA so Git retains the common ancestor. To surface a conflict **on the operator's PR**, land the reviewed capture on its base branch first, or have the VPS supply a required drift check. A final check at deployment is still needed if agents can write between PR review and activation.

These trials deliberately ordered the writes and deploy commands. They establish Git conflict behavior and next-turn visibility. A check followed by a pull does not provide mutual exclusion against a writer changing a file during a multi-file rollout. The deployment guard must cover that interval if the files must change together.

The forge was private Gitea 1.24.6 on the same disposable host. The mergeability results came from its PR API. GitHub hosted the report. The synthetic definition repository and all model traffic stayed on the VPS.

| Gateway turn | Run ID |
| --- | --- |
| Baseline | `568118ad-4edf-442c-8f43-8e7628681bad` |
| Merged, before pull | `387f954e-93cf-4e06-8bf5-6d61c371e828` |
| Resumed after pull | `679edb05-8774-4f4f-af97-c88314adbe4f` |
| Generative self-edit, final response incomplete | `05e21421-83c1-4db0-ae74-9432c179eca6` |
| After refused deployment | `8eac7270-1c04-4968-888a-0a903df3098d` |
| After resolution | `9a0c0cb1-26a8-44bb-bca3-60e81aff2dd6` |

The CX23 received system updates and a reboot before the trials. Key-only SSH, disabled root login, and the default-deny inbound firewall were verified. The host existed for less than one hour. The provider rates for one hour of compute and IPv4 totaled €0.011424 gross, pending invoice rounding. After deletion, the project inventory showed zero servers, primary IPs, volumes and floating IPs.
