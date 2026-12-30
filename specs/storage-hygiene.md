# Storage Hygiene: what cleans automatically, what stays owner-run

Status: Homebrew cleanup was the v1.8.0 scope; npm verify, the owner-run pnpm
tidy, and the doctor's storage report were the v1.9.0 scope. These changes are
implemented on `main`, but the repository has no published GitHub release tags
yet. The next release makes supported pnpm pruning automatic on a durable
cadence and adds the consolidated `groundwork-cleanup` surface. This spec
records the ownership decisions so future cleanup work extends them instead of
re-deriving (or contradicting) them.

## Owner decision, 2026-11-08: regular disk cleanup

Jason approved regular disk cleanup at the end of `update-all` on 2026-11-08
(issue #155). It deliberately reverses three earlier decisions recorded here:
aged Docker build cache is now removed automatically and `docker image prune
--all` is offered from `update-all`, where daemon-wide Docker cleanup used to be
absent; `xcrun simctl delete unavailable` is now automatic and older simulator
runtimes are offered, where simulators used to be report-only; and `npm cache
clean --force` now runs automatically over 3 GiB, where it used to be owner-run.
The shared rules, never-touch list, thresholds, report, and dry run are in
`core/docs/disk-cleanup.md`, which wins on those points.

## The rule

`update-all` may automatically run **supported, bounded maintenance
operations** — the owning tool's own command, whose removal scope is
understood, whose removed state is reproducible, and which preserve
user-requested packages and user data — with a measured receipt. How
aggressive each one is is per-tool policy, stated below: npm `verify` is
conservative GC; `brew cleanup --prune=all` is deliberately aggressive but
bounded to reproducible state. Everything else is either an owner-run command
with an explicit consent flag, an ask-first step in `groundwork-disk-tidy`, or
a read-only report. Groundwork never automatically removes user-requested
formulae or casks, user data, VM files, browser/application state, or
repository-local project output. Within that
boundary, `brew autoremove` may remove orphaned dependencies no requested
package needs, and owner-confirmed commands may prune shared reproducible
stores — the guarantee is exactly as wide as the executable behavior, no
wider.

## The lanes

| Area | Lane | Mechanism |
| --- | --- | --- |
| Homebrew orphaned dependencies | automatic in `update-all` | `brew autoremove` after a successful upgrade (removes formulae no requested package depends on) |
| Homebrew old versions, locks, download cache | automatic in `update-all` | `groundwork-cleanup --yes` runs `brew cleanup --prune=all` after `autoremove`; consolidated receipt + per-stage pending record on failure |
| npm cache | automatic in `update-all` | `npm cache verify` (npm's own conservative GC), run from `$HOME`; then `groundwork-disk-tidy` runs `npm cache clean --force` when the cache is over 3 GiB |
| mise download cache | automatic in `update-all` | `groundwork-disk-tidy` runs `mise cache clear` for download archives only (never touching installed runtimes or shims under `~/.local/share/mise`), standing down while tests or `mise` installs run |
| pnpm selected stores | automatic when due in `update-all` | `groundwork-cleanup --yes` consumes strict live canonical `groundwork-repos --strict --no-cache list` discovery, accepts exact repository pins only, resolves offline, and prunes standard or explicitly trusted stores on one machine-wide cadence |
| Package-manager report / exceptional pass | advanced | `groundwork-cleanup` is read-only; `--yes` runs due supported maintenance; `--yes --force` ignores pnpm cadence for eligible candidates and succeeds as a no-op when none exist; `--yes --clear-pending <stage>` acknowledges one intentionally unrepairable reminder without running cleanup |
| Whole pnpm store generations | report / owner-confirmed | unmatched real `v<major>` directories are reported for review and never raw-deleted; symlinks are reported but not followed |
| Docker ephemeral scratch resources | automatic in `update-all` | `groundwork-docker-tidy --automatic` uses canonical managed code and a verified local endpoint to enumerate only aged opted-in images and exited containers, re-check them, and remove by explicit ID; direct repair is `--yes`; no broad prune |
| Docker legacy tagged validation images | report / owner-confirmed | `groundwork-doctor --docker` reports old unlabeled test/review/verify/spike tags; it excludes `groundwork:latest` and never deletes |
| Docker build cache unused for over a week | automatic in `update-all` | `groundwork-disk-tidy` runs `docker builder prune --all --force --filter until=168h` on a verified local endpoint and the daemon's own builder; it never starts Docker |
| Unused Docker images | ask first in `update-all` | `groundwork-disk-tidy` shows the size and runs `docker image prune --all --force` on a yes; it is checked again just before it acts |
| Docker stopped containers, dangling images, builder cache toward a retention target | owner-run | `groundwork-docker-cache-tidy` is daemon-wide, dry-run by default, and never invoked by `update-all` or an agent |
| On-demand cleanup entry point | owner-run front door | `groundwork-disk-clean` previews through each owner's read-only or dry-run mode and asks per category; confirmed package-manager work runs `groundwork-cleanup --yes` and confirmed Docker work runs `groundwork-docker-cache-tidy --yes`; it owns only the two rows below; never invoked by `update-all`, and it refuses to run inside an update transaction |
| mise versions no config uses | owner-confirmed via the front door | `groundwork-disk-clean` runs `mise uninstall` on the exact versions `mise ls --prunable --json` listed, after re-reading that list and refusing if it changed |
| Colima VM free blocks | owner-confirmed via the front door | `groundwork-disk-clean` runs `colima ssh -- sudo fstrim -a` only on a profile that is already running; no VM file is deleted, and Colima never starts for it |
| Interactive disk-usage viewing | read-only tools | `largest` (dust) and `ncdu` everywhere; GrandPerspective from the optional Brewfile on desktop Macs when optional personal apps are on |
| Docker volumes | never touched | never removed by Groundwork; a dangling volume can be the only copy of a database. The shared helper refuses any command that names them |
| Unavailable simulators | automatic in `update-all` | `groundwork-disk-tidy` runs `xcrun simctl delete unavailable` on a Mac |
| Simulator runtimes older than the newest per platform | ask first in `update-all` | `groundwork-disk-tidy` lists them with sizes; versions compare as numbers, and only deletable, ready runtimes are candidates |
| Xcode device support | report only | doctor `--storage` points at Xcode Settings > Components |
| T3 scratch | automatic in `update-all` | `groundwork-disk-tidy` prunes top-level entries under `~/.t3/scratch` older than 7 days (`GROUNDWORK_T3_SCRATCH_MAX_AGE_DAYS`) only when no `.git` checkout inside is dirty, stashed, or unpushed, no live process uses them, and they are not symlinks |
| Trash | ask first in `update-all` | `groundwork-disk-tidy` shows the size; an item holding a Git checkout stays |
| apt download cache | automatic in `update-all` on Linux and WSL2 | `groundwork-disk-tidy` runs `sudo -n apt-get clean` only while administrator permission is already active; otherwise it prints the command. It never prompts |
| Disk report | automatic in `update-all`, also on its failure path | `groundwork-disk-tidy`: free space with a warning under 15%, the 10 biggest folders under `~` and `~/code`, AI-agent footprints (`~/.t3/worktrees`, `~/.t3/scratch`, `~/.t3/logs`, `~/.claude/projects` when present), read-only warnings for stray Git checkouts under `~/.cache` or `$XDG_CACHE_HOME`, and iPhone backups on a Mac |
| Legacy `~/.nvm` | report only | doctor `--storage` names the intent (mise owns Node) and defers the live-owner question to `--node-toolchain` |
| Parallels / VMs | report only | doctor `--storage` points at Parallels' own Reclaim; Groundwork never touches VM files |
| Project caches (`.turbo`, `node_modules`, `dist`, `target`) | out of scope | each repository's own clean command |

## Decisions worth remembering

- **Corepack selects pnpm per repository**, so there is no machine-wide
  "active" pnpm store. Automatic maintenance consumes the same live canonical
  discovery as repository navigation, with its cache disabled: false `.git`
  markers are rejected through read-only Git inspection, worktree policy is
  honored, hooks/fsmonitor are disabled, and no discovery cache is written.
  Every configured root must exist and each `find` traversal must finish
  successfully; partial output is discarded and no store is touched.
- **Incomplete discovery is a warning, not a failed repair** (issue #111).
  Discovery is read-only, so a timeout, a failed strict traversal, or an
  unusable jq skips pnpm store cleanup for that run: the helper says why,
  records no pending repair, leaves the cadence state alone, returns the
  `discovery-incomplete` receipt status, and `update-all` lists it under
  Warning. A pnpm record from a real earlier failure (a prune that started or
  failed) stays pending and still fails the run. Earlier releases recorded a
  pending reminder for incomplete discovery alone; acting mode retires exactly
  that reminder because it never described a touched store.
- **An incomplete discovery keeps what it learned, and repeated skips
  escalate** (issue #113). A record is complete when it was never queued for a
  probe or its probe worker returned; its review notes (invalid JSON,
  prerelease pins, uncached pins) and private probe diagnostics merge into the
  owner review and the `--yes` log even when discovery is cut short. Store
  selections from that run are still discarded. The warning names
  `GROUNDWORK_PNPM_DISCOVERY_DEADLINE_SECONDS` and
  `GROUNDWORK_PNPM_DISCOVERY_JOBS` with their current values. Acting mode
  counts consecutive incomplete discoveries in
  `~/.local/state/groundwork/pnpm-discovery-incomplete-runs` and removes the
  count when discovery completes. A count that is not a plain decimal of at
  most six digits without leading zeros (so `08` too) is invalid and restarts
  at zero. Report mode shows the recorded count without adding itself. From
  the third consecutive incomplete run the helper says plainly that pnpm
  stores have not been cleaned for that many runs and adds an owner-review
  item, which the receipt's `owner-review` count carries to `update-all`. The
  stage stays a warning: no store was touched, so it is not a failed repair.
- **Offline discovery never installs a tool.** Corepack-context probes run
  `mise exec`, and pnpm probes may run through a mise shim. Every discovery
  probe sets `MISE_OFFLINE=1` and turns off `MISE_AUTO_INSTALL`,
  `MISE_EXEC_AUTO_INSTALL`, `MISE_NOT_FOUND_AUTO_INSTALL`, and
  `MISE_TASK_RUN_AUTO_INSTALL`, alongside Corepack's network and prompt
  switches, so up to 16 parallel probes cannot start installs. The pre-prune
  revalidation and the prune itself use the same environment.
- **Discovery scales by bounded parallel probes and by sharing an observation
  only across an identical store context** (issue #121). Up to
  `GROUNDWORK_PNPM_DISCOVERY_JOBS` (default 4, at most 16) probes run at once
  inside the one supervised process group, so the cumulative deadline still
  cancels all of them. Store configuration can differ per worktree (`.npmrc`,
  workspace `storeDir`, mise environment, filesystem), so an earlier design
  rejected lockfile or worktree dedupe. Dedupe now applies only to plain
  contexts: a record shares only when nothing it cannot fingerprint can
  steer its store, and everything else probes alone and is never cached.

  Hashed into the key:
  - the proven Corepack context and exact pin;
  - the filesystem device, whether the record directory is writable, and the
    highest and contiguous writable ancestors on that same device (because
    pnpm 11 and 12 fall back to a writable ancestor on the repository's
    filesystem when the repository cannot hard-link into the pnpm home);
  - `PNPM_HOME`, `XDG_DATA_HOME`, and `XDG_CONFIG_HOME`;
  - the names and values of every `npm_config_*`, `pnpm_config_*` (any
    case), and `PREFIX` variable, hashed and never stored, because they can
    hold credentials;
  - every variable whose value in the record's own directory differs from
    the cleanup process, which is what a per-directory mise `[env]` adds. The
    environment is read per record, inside mise's environment for a shim.
  - `~/.npmrc` (even for a record outside HOME) and npm's global
    `etc/npmrc` under the effective prefix and under the prefix two levels
    above node, both as launched and as resolved;
  - every file in the pnpm config directories (`$XDG_CONFIG_HOME/pnpm` and
    `~/Library/Preferences/pnpm`);
  - the content of every `.npmrc`, `pnpm-workspace.yaml`, and
    `pnpm-lock.yaml` from the record up to `/`.

  Refused (the record probes alone and is never cached):
  - any pnpmfile: a default `.pnpmfile.cjs` or `.pnpmfile.mjs` in the record
    or an ancestor, or a configured `pnpmfile` or `global-pnpmfile` in a
    config file or the environment. pnpm 11 runs their `updateConfig` hooks
    for every command, `store path` included, and a hook can derive the store
    from anything.
  - `configDependencies` in `pnpm-workspace.yaml`, or an installed
    `node_modules/.pnpm-config`, whose plugin pnpmfiles load the same way;
  - a `workspace-dir`, `userconfig`, `globalconfig`, or `global-dir` setting
    in the environment (any case), and a `userconfig` or `globalconfig` key
    in a fingerprinted config file;
  - `DESTDIR` set, or `PREFIX` and an npm or pnpm prefix setting that differ;
  - a `prefix` setting in any fingerprinted config file (pnpm 10 and earlier
    derive global paths from it);
  - a `pnpm-workspace.yaml` in an ancestor directory, because workspace
    membership then depends on the record's path, or one in the record that
    mentions `include` (pnpm 12.15 and later can include other YAML files,
    and the `"*"` form passes `storeDir` through);
  - a record path that differs from its canonical path, which would need
    both paths walked;
  - a relative or computed (`${...}`) store-dir, or a relative explicit
    prefix;
  - a manifest that mentions any of these settings;
  - an input that cannot be captured reliably: no Corepack proof, no SHA-256
    or device tool, an unreadable input or dangling link, or an npm or pnpm
    setting whose variable name Bash cannot read.

  The record's own files are keyed by name and ancestors by absolute path, so
  worktrees of one checkout share a key. `package.json` is checked but not
  hashed, because branches edit scripts and dependencies without changing
  store selection. Records with equal keys reuse the first record's
  raw store and version, and each record still applies the pin, launcher-drift,
  existence, and trusted-root checks itself. Among records that probe, one
  leader per Corepack context still observes a same-run miss first. A
  store path pnpm returns must be absolute. Skipping records without
  `node_modules` remains rejected. A partial inventory is still discarded
  rather than kept as incomplete candidates, because it cannot prove the
  absence of a conflicting selector.
  Exact stable `packageManager` pins are resolved with Corepack networking
  disabled. When Corepack's offline cache lacks the pinned version or the
  primary version probe fails, discovery may fall back offline to an installed
  `mise` or Homebrew `pnpm` binary whose store ABI matches both the pinned
  version and the resolved store generation (for example `pnpm` 11 and 12
  sharing `v11`), failing closed if no compatible binary is installed.
  Integrity suffixes are accepted, but prerelease pins are
  review-only for unattended maintenance. Ambient HOME selection is
  report-only, never an automatic fallback.
- **Exact-pin observations persist across runs, never from an incomplete
  one.** After a complete discovery, acting mode rewrites
  `$XDG_STATE_HOME/groundwork/pnpm-discovery-cache.tsv` (or
  `~/.local/state/...` when that variable is unset or relative) with one
  `key, store, version, observed-at` row per record whose observed version
  equals its pin. The cross-run key adds the canonical record path to the
  store-context key, because a device number can be reused by another volume
  between runs. Records that were not seen are dropped. A row carries the
  epoch of the observation it came from, and rows older than 7 days are
  ignored, so a cached selection never outlives a vanished Corepack artifact
  or store for long. A changed pin, lockfile,
  configuration file, or environment input is a different key, so it is a
  cache miss. Report mode reads the cache but never writes it. An incomplete
  discovery never writes it. A missing header, a malformed row, a symlink, or
  an unreadable file makes the whole cache empty with a notice, and the next
  complete acting run replaces it. Misses are never persisted, because a
  later download can make a pin available. The cadence ages are read once,
  before discovery, and the due decision reuses them, so a day boundary
  crossed mid-run cannot change the answer. Reads are skipped, in report and
  acting mode alike, when the run may prune on cadence (no recorded success,
  or one at least 30 days old), when it is forced, or when a pnpm repair is
  pending. Pre-prune revalidation passes the accepted parent with
  `--store-dir`, so it cannot detect a selection that now resolves to a
  different path. Whatever makes a prune due, it never acts on selections
  that came from the cache: the prune is deferred, acting mode deletes the
  cache, and the next run probes every context fresh before it prunes.
- **The automatic store root is allowlisted.** Standard pnpm roots are
  accepted. A custom parent becomes automatic only through an explicit
  `trusted_pnpm_store_root` entry in `repos.conf` or its local overlay. The
  configured root must be absolute after supported home expansion, so its
  meaning cannot change with the launch directory, and the selected store must
  be one direct `v<major>` child. Selectors with incompatible store ABIs
  (for example `v10` and `v11`) targeting one canonical store make it
  review-only, while CLI majors that intentionally share a store ABI (such as
  `pnpm` 11 and 12 sharing `v11`) remain compatible. Compatible selectors
  deterministically use the highest exact pin and the report lists all
  repositories sharing that store. Immediately before mutation, Groundwork
  passes the accepted parent explicitly with `pnpm --store-dir`; repository
  workspace configuration therefore cannot redirect the revalidation or prune
  after discovery.
- **Cadence is machine-wide and advances on successful no-op.** pnpm
  maintenance is due when no success exists, the machine-wide success is at
  least 30 days old, resolved automatic stores exceed 20 GiB and the last
  attempt is at least 7 days old, or a prior pnpm repair is pending. Pending
  repair overrides the retry floor. A newly discovered store can therefore
  inherit the existing machine-wide cadence; this simpler contract is
  deliberate, and the exact candidates remain visible in every report.
  Cadence reads the epoch stored inside its state file, not filesystem mtime,
  so backup restoration or copying cannot silently move the next due date.
  `--yes --force` advances no pnpm state when there is no eligible candidate;
  that is a successful no-op unless an existing pnpm pending record still
  requires repair.
- **Recovery guidance preserves the default boundary.** A later `update-all`
  is the normal retry for pending maintenance. `groundwork-cleanup --yes`
  retries maintenance without repeating upgrades and still honors pnpm
  cadence; `--yes --force` exists only to ignore that cadence deliberately.
  Neither route expands automatic cleanup into project data or whole-store
  retirement. A direct cleanup invocation owns its recovery footer. When the
  helper borrows the runner's existing transaction lock, it leaves generic
  recovery guidance to the runner so one invocation prints the hierarchy once.
- **Selection provenance is truthful, and a valid pin is enforced.** The tidy
  prints the nearest *observed* `packageManager` declaration when one applies
  (parsed with jq — repo-standard, Brewfile-shipped, `/usr/bin/jq` on current
  macOS; without jq the source is honestly "not determined", never guessed),
  and says plainly when none does, when it names npm/yarn, or when it is
  malformed (`pnpm@`, `pnpm@11`, `pnpm@garbage` are malformed, not weaker
  pins; the `+sha512…` integrity suffix is stripped before comparison). A
  valid pin that disagrees with the pnpm that actually resolved is launcher
  drift: the dry run warns, `--yes` refuses. `--yes` also re-queries
  `pnpm store path` and `pnpm --version` immediately before pruning and
  refuses if either moved after the report.
- **Discovery does not depend on the launcher.** The doctor sizes the known
  pnpm store roots (`$PNPM_HOME/store`, `~/Library/pnpm/store`,
  `~/.local/share/pnpm/store`) without executing pnpm, so old stores are
  found even when the selected pnpm is uncached offline or pnpm was removed;
  selection labeling is a separate, network-disabled query. Sibling `v*`
  discovery runs only under recognized generation roots — a custom store-dir
  never causes v-named siblings of an arbitrary parent to be misclassified.
- **Selected aliases deduplicate by canonical path.** Two accepted names for
  one selected store report once, and a selected store is reported directly
  whatever its original name. Unmatched-generation review is narrower: it
  inspects only real `v<major>` directories directly under a trusted root,
  reports symlinks without following or measuring them, and ignores malformed
  names.
- **npm resolves one way everywhere**: mise-managed npm first, PATH npm
  second, from `$HOME` — `update-all` and the doctor size and maintain the
  same cache, and the doctor names which provider answered.
- **Read-only and automatic paths never download a package manager.** The
  doctor, tidy dry run, and automatic cleanup discovery/prune path set
  `COREPACK_ENABLE_NETWORK=0`. An uncached repository pin becomes review
  guidance; maintenance never surprises the user with a package-manager
  download merely to clean a store.
- **Machine maintenance is single-writer.** `update-all`, its freshly applied
  runner, and direct `groundwork-cleanup --yes` share one atomic lock directory
  with PID, operation, start time, and token. Live owners fail a second run
  fast; dead owners are reclaimed. A freshly exec'd runner keeps the launcher's
  PID and adopts ownership of the same token. Only a direct cleanup child may
  borrow that lock, and it never releases the runner's transaction. Young
  incomplete lock metadata gets a short creation grace; old incomplete,
  dead-owner, and reused-PID locks are reclaimed only after the complete
  observed PID, start time, operation, token, and process-start snapshot is
  rechecked. Process start is recorded and compared under the `C` locale;
  failure to observe it aborts acquisition and removes the new empty lock.
- **The v1.9 handoff bootstraps the new lock dependency.** The v1.9 launcher
  synchronizes source and target-applies only the fresh runner. If that runner
  finds no lock library, it first confirms the supported platform, then
  target-applies and verifies only the synchronized lock helper with scripts
  excluded. Current launchers always target-apply and verify both runner and
  lock helper, so future lock changes govern the same invocation.
- **Every failure is durable.** Per-manager files record Homebrew/npm/pnpm
  outcomes. The runner records `maintenance-helper` before invoking the helper,
  retains it for a missing or early-crashing helper, and clears it when either
  the helper succeeds or a more precise manager record exists. Direct cleanup
  writes each due manager's incomplete-intent record before its first mutation
  and clears it only after final measurement and receipt, so even an untrappable
  termination cannot turn "started" into "proven complete." If a manager was
  intentionally removed, the owner may use
  `groundwork-cleanup --yes --clear-pending <stage>` to clear only that
  reminder; no cleanup is claimed, and a timestamped audit note remains.
- **Untrusted records fail closed.** Repository discovery uses NUL-delimited
  filesystem input and refuses canonical paths containing any C0 terminal
  control or DEL. The public list contract is tab-delimited, and terminal
  receipts must also be safe from escape injection. `packageManager`, pnpm
  version, and store output containing those controls are review-only rather
  than serialized into internal records.
- **Maintenance children have no interactive input.** Every bounded child gets
  `/dev/null` as stdin, and the pnpm candidate loop owns a separate descriptor.
  A package manager cannot consume the remaining store records and silently
  skip later candidates.
- **Observation and mutation cancellation share one bounded contract.**
  Discovery, package-manager path queries, and byte measurements preserve HUP,
  INT, and TERM as 129, 130, and 143 before any maintenance mutation begins.
  Every bounded process group receives TERM, a short grace, then KILL if the
  child or a descendant resists. The process group remains authoritative after
  its leader exits, so a background child cannot outlive the advertised
  deadline and turn a partial command into success. Signal handlers are
  installed before launch. Production polls once per second; the broad fixture
  matrix uses the minimum accepted 0.05-second value while dedicated heartbeat
  and deadline cases retain one second. The installed override is constrained
  to 0.05–1 second, so it cannot make a deadline sleep for an unbounded interval
  or create a busy loop. After KILL, the whole group must be observed gone;
  otherwise status 125 aborts later mutation.
- **Machine maintenance runs from `$HOME`.** The npm stage `cd`s home first so
  a repository's mise config or project `.npmrc` is never consulted. The cd
  neutralizes directory-based file lookup only: `npm_config_*` environment a
  shell exported still applies, deliberately — separating a project's ambient
  exports from the user's own configuration is not this stage's call.
- **Failed measurements are never healthy.** An unmeasurable size reports as
  unavailable and skips threshold judgment; a partial total is reported
  incomplete, not summed and blessed. Homebrew and npm cache queries run from
  `$HOME`; relative values resolve against that same boundary, and multi-line,
  control-bearing, or otherwise unsafe values are not measured. The pre-mutation
  intent remains pending throughout post-mutation bookkeeping; an observed
  measurement interruption replaces it with the more precise fact that the
  command ended but its final receipt did not complete.
- **Independent maintenance survives a later upgrade-lane failure.** Required
  update failures still make the final transaction nonzero and withhold its
  success timestamp, but a failed mise lane does not suppress supported
  Homebrew/npm/pnpm maintenance after Homebrew itself completed successfully.
- **`groundwork-disk-tidy` is a thin caller of the shared helper.** It calls
  `core/disk-cleanup/disk-cleanup.sh` in place from the pinned core, with this
  engine's steps in `lib/disk-tidy-steps.sh`. `update-all` runs it last, after the
  result and receipts are final, with the machine lock released, so its questions
  never hold the lock and its failure cannot change the result. It takes the lock
  itself, only around its changes. A failed update still prints its read-only
  report, since a full disk is a common reason for the failure. `--skip-maintenance`
  skips it. Homebrew stays with `groundwork-cleanup`, and the dry run shows it.
- **Test processes hold back every Docker and tool-cache step in `update-all`.**
  The shared helper recognizes them (`groundwork-disk-tidy --test-runs`). The
  disk-tidy steps stand down, and so do the earlier `npm cache verify`, `pnpm store
  prune`, and Docker scratch steps, which report `skipped-test-run` (or
  `skipped-test-run-unknown` when the test-run check could not answer). Those leave
  their cadence alone, and an earlier pending repair still fails the run. A check
  that cannot answer stands down, because it cannot rule a test run out. Homebrew
  continues: its upgrades have already run by then. A direct `groundwork-cleanup
  --yes` is an owner's request and does not check.
- **Linux cleanup never asks for a password.** `sudo -n` runs only while permission
  is already active, and otherwise the report prints the command. `update-all` does
  not promise a distribution upgrade, so it should not be the reason for a prompt.
- **`groundwork-disk-clean` is a front door, not a third cleanup engine.**
  Owner decision, 2026-10-28 ("Thin front door", issue #39). Package-manager
  and Docker cleanup keep exactly one implementation each:
  `groundwork-cleanup` and `groundwork-docker-cache-tidy`. The front door
  shows their read-only report or dry run, adds Homebrew's own
  `brew autoremove --dry-run` and `brew cleanup --prune=all --dry-run` so the
  preview names what `groundwork-cleanup --yes` will uninstall and remove, and
  fails closed (not offered) on any dry-run line it does not recognise. It
  says plainly that the confirmed run includes `brew autoremove`. Before a
  delegated run it reads the Homebrew dry runs again and skips the category
  if the plan changed; it reads the Docker dry run again and skips the
  category unless acting is still allowed. Docker's prune then acts on what
  the daemon holds at that moment. It takes the machine lock only after every
  answer is in; `groundwork-cleanup --yes` borrows that lock as the direct
  child, exactly as it does under `update-all`. Neither owner gained a new
  cleanup mode; the only owner change is the Docker builder refusal and the
  dry-run `acting` line described next.
- **Daemon-wide Docker cleanup stays on the local daemon's own builder.**
  `groundwork-docker-cache-tidy --yes` refuses an ambient `BUILDX_BUILDER`
  alongside `DOCKER_HOST`, `DOCKER_CONTEXT`, and `DOCKER_CONFIG`, and refuses
  a selected buildx builder whose driver is not `docker`, because
  `docker builder prune` acts on the selected builder, which can be remote.
  Without the buildx plugin the classic builder is the daemon itself. Its dry
  run ends with an `acting` line that states the same verdict, which is what
  the front door reads.
- **Storage is not in the default doctor run.** `du` over VM bundles and
  simulator trees can take minutes; the default run prints a pointer to
  `--storage` instead.
- **Thresholds are policy**: Homebrew cache warns above 2 GiB
  (`GROUNDWORK_STORAGE_BREW_WARN_GIB`), pnpm stores above 10 GiB
  (`GROUNDWORK_STORAGE_PNPM_WARN_GIB`), npm cache above 5 GiB
  (`GROUNDWORK_STORAGE_NPM_WARN_GIB`). Change them here and in the doctor
  together.

## Proof levels (per AGENTS.md, a proof claims only what it ran)

| Piece | Proof |
| --- | --- |
| Homebrew cleanup | fixture-proven + real-machine receipt (12.5 GB reclaimed, 2026-07-29) |
| npm verify stage | fixture-proven (mise-owned and PATH npm, failure, `$HOME` neutrality) |
| pnpm store tidy | fixture-proven (hostile args, dry-run, receipt, offline refusal, symlink alias) |
| automatic package-manager maintenance | fixture coverage committed for hostile args, stable exact pins, terminal controls, absolute trusted roots, canonical Git discovery, trusted/custom/conflicting stores, deterministic selectors, cadence/high-water/forced no-candidate no-op/pending override, exec lock adoption and nested borrowing, stale/incomplete/reused lock recovery, observation signal propagation, resistant process-tree cancellation, and helper/per-manager repair; post-review full matrix awaits CI |
| doctor `--storage` | fixture-proven read-only + real-machine run; reporting only |
| `groundwork-disk-tidy` | fixture-proven through the real pinned core helper with logging fake tools and a pseudo-terminal; the `update-all` stage is fixture-proven through the rendered runner; read-only dry run on one real Mac; no real cleanup has run on any machine yet |
| `groundwork-disk-clean` front door | fixture-proven against the real `groundwork-cleanup` and `groundwork-docker-cache-tidy` with logging tool shims and a pseudo-terminal; mise output fixture captured from mise 2026.10.20, Homebrew and buildx fixtures built from upstream source formats; no real-machine run yet |

## Deferred, deliberately

- **The single-directory tidy remains owner-confirmed without requiring a
  pin.** `groundwork-pnpm-store-tidy --yes` is an explicit diagnostic action
  for the current directory. The automatic multi-repository path is different:
  it requires exact pins and trusted roots before a store becomes a candidate.
- **Per-stage pending state is now required.** Homebrew, npm, and pnpm are
  independent maintenance lanes. A failure records
  `~/.local/state/groundwork/update-all-pending/<stage>`, later lanes continue,
  and a successful retry clears only its own record. The update transaction
  exits nonzero and withholds its success timestamp while any required
  maintenance remains incomplete.
- **Shared size helpers are temporarily duplicated** across cleanup, doctor,
  and the single-directory tidy. The old “self-contained runner” justification
  no longer applies: cleanup is now an installed command and the update lock
  establishes an installed library surface. Extraction still needs explicit
  install-order and rendered-consumer proof, so it is tracked in the roadmap
  instead of being folded into this safety patch without those fixtures.
- **No `groundwork-worktree-tidy` command.** Each repo cleans up its own worktrees
  and test output. Xcode device support stays with the doctor report until acting on
  it is designed.
