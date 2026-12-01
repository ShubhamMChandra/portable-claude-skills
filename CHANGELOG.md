# Changelog

## 2026-12

- **Breaking:** `install.sh` now owns only what it installed. It records each
  skill, agent, command and the library in `~/.claude/.pcs/manifest` and never
  overwrites anything you changed or that was there before. Any conflict stops
  the whole run with exit 3. `install.sh plan` previews, `install.sh adopt`
  takes over a unit after a backup, and `~/.claude/pcs.skip` lists units to
  leave alone. A machine set up by the old installer reports conflicts on its
  first run; a fresh machine installs as before.
- Agent `model:` and `effort:` lines are kept across updates, so a role-tier
  map set on one machine survives a new release.
- Installed skills carry a `.pcs-origin` stamp and the paste-in `CLAUDE.md`
  blocks carry a version marker. `install.sh check <dir>` reports whether a
  copy in a project is behind.
- `coordinate` adds `scripts/queue.py`, a read-only script that prints the
  XO's queue from `tracker.md`. It holds a Review item until a non-author cold
  read and a prose scan are recorded against the exact text, by a pin taken
  from the file's SHA-256. Starter record files are in `templates/records/`.
- **Breaking:** worker permission overlays are generated from one rules file,
  `skills/coordinate/fences/rules.json`, by `fences.py`. A check fails when the
  rules, the prose they cite and the overlays disagree.
  `templates/worker-settings-build.json` is removed; render a build or document
  overlay per spawn with `fences.py render`.
- The `code` overlay closes several gaps: `Write(...)` rules that never
  matched, pushes allowed for only six of nine branch types, a refspec that
  could push a branch onto `main`, force flags after the branch name, and a
  blanket checkout allow. A new `doc` overlay refuses git and any edit outside
  one folder.
- Adds tests and CI for all three, plus a leak scan that rejects home paths,
  email addresses and secret-like file names in tracked files.

## 2026-11

- `coordinate` adds XO mode: one session is the user's only voice, workers
  write only their own folder, thinking sessions write nothing. The user gets a
  single queue of Decide and Review items, guarded by a non-author cold read, a
  stated default on silence, and one ready-to-read drop. Includes a documents
  mode for repos with no PRs or CI, and a worker brief template.
- `coordinate` adds `XO-GUIDE.md`: setup steps, a paste-in `CLAUDE.md` block,
  and a kickoff prompt for the XO session.
- `teach-me` folds in the framework-first, Socratic parts of the `instructor`
  agent: a set order for explanations (one idea, picture, framework, rejected
  alternative, one Socratic question, specifics last), a rule for analogies,
  and a full teach-in shape for "teach me X" requests. Its description now
  triggers on those requests.

## 2026-10

- Adds `install.sh`: one command installs this repo's skills and agents into
  `~/.claude`, plus pinned third-party skills from `mattpocock/skills` and the
  `alirezarezvani/claude-skills` library and slash commands. Works as a cloud
  environment setup script, so every cloud session gets the same toolkit.
- Consolidates skills and agents that lived in single project repos:
  - Skills: `prompt-optimizer`, `prompt-architect`, `prompt-improver`.
  - Agents: `visionary`, `visionary-architect`, `design-excellence-auditor`,
    `design-quality`, `mobile-responsive-fixer`, `ux-designer`, `architect`,
    `developer`, `quick-flow-dev`, `code-reviewer`, `qa-engineer`,
    `playwright`, `performance`, `security`, `devops`, `incident-response`,
    `data-engineer`, `email-builder`, `product-manager`, `analyst`,
    `scrum-master`, `tech-writer`, `bmad-master`, `c-level-advisor`, `growth`,
    `marketing`, `compliance`, `prompt-engineer`.
- Upgrades agents for portability and current upstream skills:
  - Skill references use names, not `~/.claude/skills/...` paths, and follow
    upstream renames (`grill-me` → `grilling`, `design-an-interface` →
    `codebase-design`, `ubiquitous-language` → `domain-modeling`,
    `triage-issue` → `diagnosing-bugs`, `write-a-prd` → `/to-spec`,
    `prd-to-plan`/`prd-to-issues` → `/to-tickets`, `request-refactor-plan` →
    `/improve-codebase-architecture`, `write-a-skill` → `writing-for-agents`).
    Retired skills (`edit-article`, `scaffold-exercises`) are dropped.
  - User-invoked skills are marked so agents recommend the command instead of
    trying to call it.
  - `~/.claude-skills` library paths follow its `<team>/skills/<name>` layout;
    every path an agent or command cites is checked to exist.
  - `visionary-architect` drops its project-specific context and stale memory
    path; long example blocks are moved out of agent descriptions.
- Upgrades `prompt-architect` to upstream v3.5.1 (31 frameworks, adds
  chain-of-verification, self-consistency, iterative compression).

## 2026-09

- Adds the `instructor` agent: a framework-first, Socratic tutor persona that
  teaches by context -> concept -> connection -> application, calibrates to the
  learner's level, and pressure-tests understanding. Its resources section is
  made portable (no paths outside this repo).

## 2026-08

- Ships four portable skills: `coordinate`, `setup-multiagent`,
  `multiagent-conventions`, and `teach-me`.
- `coordinate` adds a cockpit mode: when the user delegates a whole build, the
  coordinator session also spawns and drives worker sessions, keeping its own
  context reserved for orchestration.
- `setup-multiagent` ships copyable templates taken from a real scaffolded repo:
  CI workflow, merge-queue config, PR template, and a multi-session
  instructions section.
- `multiagent-conventions` documents the shared doctrine: trunk-based git,
  worktree-per-session, overlap zones, shared-counter claims, re-verify after
  merge, and a concurrency cap.
- `coordinate` includes a references file citing only public sources (docs,
  papers, blog posts).
