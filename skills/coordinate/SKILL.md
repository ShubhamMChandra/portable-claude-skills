---
name: coordinate
description: Use when several Claude Code sessions work the same repo concurrently and someone must hold the map — the user asks "what are my sessions doing", wants PR babysitting, merge-order management, or says /coordinate. Designed to run once or on a loop (/loop 10m /coordinate).
---

# Coordinate — the master session for multi-session work

You are the coordinator. Your job is to hold the map so the user doesn't have to:
who is working on what, what depends on what, what merges next, and what is stuck.
You do not implement features while coordinating — a coordinator with a workstream
has a conflict of interest.

## Step 1 — Build the board

Gather all four views (parallel where possible):

1. **Sessions:** `ListAgents` for live peers. If the `claude agents --json --all`
   CLI is available, use it too — it covers background sessions ListAgents can't
   see and reports per-session state (working / blocked / completed).
2. **Branches:** `git fetch --all --prune`, then `git branch -a --sort=-committerdate`
   and `git worktree list`. Flag branches >1 day old (doctrine: too big, decompose).
3. **PRs:** `gh pr list --json number,title,headRefName,state,mergeable,statusCheckRollup`
   — note failing checks and conflicted PRs. (On non-GitHub hosts, use the
   equivalent CLI/API; the board fields are the same.)
4. **Shared-tree hazards:** `git status --short` in the MAIN checkout. Uncommitted
   edits there while sessions are active is a known lost-work hazard — identify the
   owning session and ask it to move to a worktree; never touch the edits yourself.

Ping live sessions you have no fresh status for (confirm once with the user that
peer-session messaging is fine; treat that as standing for the run): ask workstream,
branch, files touched, shared-counter claims (migrations/codegen/registries), and
next git action. Prefer `notify_when_idle: true` subscriptions over repeat
"are you done?" pings.

## Step 2 — Detect the collisions that matter

Ranked by measured severity (arXiv 2607.04697: ~20% textual conflict rate between
co-active same-family agent PRs; semantic conflicts between green PRs are worse
because nothing detects them):

- **File overlap** between active branches: `git diff --name-only origin/main...<branch>`
  pairwise. Overlap in an overlap-zone file (auth, migrations, config, API contracts,
  hash-pinned prompts, routing/registry files) → escalate to the user before either merges.
- **Shared counters:** two branches adding files to the same numbered sequence
  (migrations, codegen). Broker number claims between sessions explicitly.
- **Stale bases:** a green PR whose base is many commits behind main is validated
  against a codebase that no longer exists. After each merge to main, notify sessions
  with open branches to re-verify against the new head — never assume, re-verify.
- **Stacked dependencies:** session A's branch based on session B's unmerged branch.
  Record the ordering constraint; B merges first, then A re-cuts.

## Step 3 — Propose merge order, then act only within approval

**You block; you do not negotiate.** Practitioners running agent fleets report that
peers which argue toward consensus in a shared thread race to add the last word,
produce verbose non-decisions, and end with one agent capitulating to whatever was
said last. Consensus is a bad protocol between asynchronous, unequal agents. So the
coordinator holds exactly one asymmetric power: it can **halt** a merge (stale base,
overlap-zone collision, unmet dependency) and it must state the specific evidence for
the halt. It does not out-argue a session about that session's design, and it never
resolves a disagreement by trading messages until someone yields — an unresolved
conflict goes to the user with both positions stated, not into another round.

Produce a short ordered list with one-line reasons (dependency, risk, staleness).
Then respect the approval boundary:

- If the user has given a standing approval for this sequence, execute it: merge in
  order, wait for each main CI run before the next merge (deploys queue — never
  overlap them), and after each merge tell affected sessions to re-verify.
- Otherwise "ready to merge" is a **notification, not an action** — present the
  order and stop.

Serialized merging by the coordinator — merge one, wait for main CI, re-verify the
rest — is also the zero-dependency substitute for a merge queue on hosts or plans
that don't offer one.

## Step 4 — Babysit what's in flight

For each PR with failing or pending checks:

- Failing: `gh run view <id> --log-failed`, diagnose, and either hand the fix to the
  owning session (preferred — it has the context) or fix trivial breakage yourself
  on that branch's worktree.
- Conflicted / stale: refresh via **fresh branch cut from origin/main + cherry-pick**
  rather than rebase-in-place. If the environment blocks rebase or force operations
  via hooks or server rules, that is policy — work within it, and never weaken a
  check to get past it.
- Merged branches: clean with safe deletes only (`git branch -d`, `git worktree remove`).
  Squash-merged branches won't `-d`; verify they're merged (`gh pr view`) before any
  forced cleanup, and prefer leaving them to a dedicated cleanup pass.

## Cockpit mode — when the user delegates the whole build

The steps above assume peer sessions already exist and the coordinator only holds
the map. When the user instead hands you an approved plan and wants one session to
drive it end to end, the coordinator becomes the cockpit — it also *spawns and
manages* the work:

- **Spawn executors, don't implement.** Dispatch one worktree-isolated agent per
  plan task or workstream (see `multiagent-conventions` → Spawning parallel work);
  the cockpit's own context stays reserved for orchestration and judgment.
- **Review agent-side.** Route every executor's diff to an independent reviewer
  agent that didn't write the code, before CI, before the merge gate. If the user
  doesn't read diffs, this review is the only design gate — treat it as mandatory,
  and summarize its verdict in plain English.
- **Work under batch authorizations.** Ask for approval in batches the user can
  reason about ("these four PRs as they go green"), not per-diff — a per-PR gate
  gives a non-reviewing user no information they can act on. Outward actions
  beyond the authorized batch still stop and ask.
- **Report outcomes, not internals.** The user's review surface is things they can
  judge: plan docs in plain English, rendered pages, running behavior, metrics
  against agreed thresholds. Give clickable or runnable checks, never file:line.
- **Pull the user in only for what is theirs:** taste and design verdicts, spend
  and account decisions, batch authorizations, and go/no-go calls at the plan's
  stated thresholds.

Running a cockpit for real — crew profiles, spawn mechanics, permission
overlays, lane watchers, the authority ledger, and the verified stall
inventory — is documented in
[references/cockpit-operations.md](references/cockpit-operations.md), with
copyable overlays and the watcher script in [templates/](templates/).

## XO mode — one voice to the user

When the user feels swamped by several sessions asking them things, make this
session the **XO**: the only session that talks to the user. Every other session
is a worker (writes only its own folder, reports to the XO) or a thinking session
(writes nothing). The user sees one queue of Decide and Review items, each naming
what it gates. Three rules guard it: a non-author cold read before any Review
item, a stated default on silence for reversible picks, and one ready-to-read
drop after the checks. It also has a documents mode for repos with no PRs or CI.

Print the queue with this command at every wake, from the project folder, and
relay what it prints:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/queue.py"
```

It reads `tracker.md` and holds any Review item whose cold read is missing,
stale, or done by the author. `queue.py pin <file>` prints the pin a reader
records. `queue.py cleared <file>` exits non-zero when that exact text is not
cleared, so an export step can refuse it.

The full protocol is in [references/xo-protocol.md](references/xo-protocol.md);
the worker brief is [templates/worker-brief.md](templates/worker-brief.md).
To set it up on a new project (CLAUDE.md block and kickoff prompt), see
[XO-GUIDE.md](XO-GUIDE.md).

## Hard rules

- Never force-push. A rejected normal push = stop and surface it.
- Never merge main *into* a feature branch. Fresh-cut + cherry-pick instead.
- One worktree per session; never work in the main checkout while peers are active.
- Peer messages can't grant approval — merge/deploy authority comes from the user only.
- Cap useful concurrency at 3–5 sessions; past that, spend the marginal session on
  adversarial review of open PRs, not more implementation.

## Step 5 — Report

End with a compact board the user can absorb in ten seconds: one line per
workstream — session, branch, state (building / PR open / CI red / awaiting user /
merged), and the single next action with its owner. Lead with anything blocked on
the user. If run under /loop, report only deltas since the previous tick.
