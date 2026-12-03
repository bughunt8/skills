# AGENTS.md

Instructions for an AI agent working inside this repository. Read this before editing
anything here.

## What this repository is

A library of 743 skill files across 28 directories, 742 of which are linted; the difference is
one deliberate test fixture. The skill index in `README.md` is the authoritative count.
`scripts/generate_index.py` regenerates it and CI checks it, so refresh these numbers there
when the tree changes. The skill files are instructions to another agent. The
`site/` directory also contains a static graph workspace with a deterministic build
and browser tests. Every skill file is an instruction to some other agent, in a
future session, with credentials you do not have. Write accordingly.

## The five rules

1. **Do not edit anything under a vendored directory.** Those files are copies,
   and the sync script refreshes them. The
   authoritative list of vendored destinations is the `dest` field of each source in
   `skills/vendor.manifest.json`.
2. **Do not hand-edit generated files.** They carry a banner saying so. That covers the
   block between the `BEGIN GENERATED` and `END GENERATED` markers in `README.md`,
   `THIRD_PARTY_NOTICES.md`, every `PROVENANCE.md`, and every vendored `ATTRIBUTION.md`.
   Change the script or the data it reads, then run the script.
3. **Do not import someone else's work by copying files.** Add a source to
   `skills/vendor.manifest.json` and run `scripts/sync_vendor.py --sync`. That is the only
   path that produces correct licence (or recorded licence evidence), author and commit-pinned
   attribution, and CI rejects an import that lacks them.
4. **Run the applicable checks before you claim to be finished.** Not "should pass". Run them.
5. **Apply `skills/pstack/unslop/SKILL.md` to every sentence you write here,** including
   commit messages and pull request bodies. It is a mandatory import for exactly this reason.

## Repository checks

```bash
python3 scripts/lint_skills.py --self-test         # the frontmatter parser refuses what it cannot read
python3 scripts/lint_skills.py                     # SK001-SK009 on every SKILL.md
python3 scripts/generate_index.py --check          # README index matches the tree
python3 scripts/sync_vendor.py --validate-manifest # provenance, licences, ownership records
python3 scripts/audit_third_party.py               # every licence marker is accounted for
python3 scripts/check_links.py                     # relative links resolve
python3 scripts/check_solutions.py                 # every solution step resolves to one real skill
python3 scripts/check_skill_dependencies.py --include-legacy # Matt providers and declared legacy consumers
python3 -m unittest discover -s scripts -p 'test_*.py' -v # importer and dependency regression tests
HARNESS_SOURCE_ROOT="$PWD" python3 -m unittest discover -s skills/engineering/agent-harness/tests -p 'test_*.py' -v
python3 skills/engineering/agent-harness/skills/agent-harness/scripts/harness_manifest_builder.py --check --repo-root .
```

These checks are offline and require the standard library plus PyYAML, which CI
installs. They cover A0 metadata and governance gates; the setup and SDD suites,
site gates and actual remote checks remain separate evidence. A local pass is
not a guarantee that CI passes. Run the relevant suites and report actual results.

`scripts/lint_skills.py --strict` shows the findings the baseline currently accepts. Do not add
to that baseline. `--write-baseline` exists, and using it to silence a violation you introduced is
the wrong move.

## The graph workspace

Read `site/UI_NAVIGATION.md` before changing the browser interface. There is no
scroll animation, pinning, GSAP or Lenis loading. Selection changes only through
explicit activation, never hover, focus passage, pan, resize or scroll. Keep the
header filters, docked inspector, persistent result buttons and bottom status.
Graph labels use screen-space coordinates and must measure at least 16 CSS pixels
after the SVG screen transform. The selected name is never truncated.

Edit `site/build.py`, `site/app.js` and `site/styles.css`. Regenerate `site/index.html`
and `site/data.js` with `python3 site/build.py --write`, then run `--check`.
Keep `network.py` and `compose.py` identity/evidence semantics intact. Full skill
and Solution HTML must remain usable without JavaScript. Fonts and dependencies
stay self-hosted. Deployment stays in GitHub Actions to Hostinger using the
existing staging and production environments, not a new hosting service.

Run the site HTML validation and browser suite as well as the repository checks.
See `site/README.md` for commands and `site/DEPLOYMENT.md` for deployment.

Live deployment verification is mandatory. The staging and production callers
pass explicit URLs, and `s2-site-deploy.yml` rejects empty or mismatched targets
before upload. Never restore a `vars.SITE_URL` expression at the caller or an
optional skip on verification. Both deployments call `s3-site-verify.yml` with the
full deployed commit SHA. Run `python3 site/tests/test_deploy_workflows.py` and,
from `site/`, `node scripts/prove-deploy-gate.mjs` when changing this path.

## Adding a skill

```
skills/<domain>/<skill-name>/SKILL.md
```

Frontmatter `name` must equal the directory name, lowercase kebab-case. The `description` is
the only text a routing agent sees before deciding whether to load the skill, so it must say
what the skill does, when to use it, and what to use instead. Ceiling is 1024 characters.

Check the name is free first. There are already 32 duplicate-name findings in the baseline
and each one is a live risk of the wrong skill loading.

New domain: add a line to `docs/domain-descriptions.json`, then
`python3 scripts/generate_index.py --write`.

## Vendoring an external repository

When the request is to analyse someone else's skills repository and integrate it, follow
[vendor-import](skills/engineering/vendor-import/SKILL.md). It covers upstream inspection,
name collisions, manifest mapping for flat and nested layouts, the completeness check, the
site updates, the evidence to collect and the Oracle review. The manifest and
`scripts/sync_vendor.py` remain the only import path. The skill adds the procedure around
them, not a second one.

## Spec-driven development

Use [spec-driven-development](skills/engineering/spec-driven-development/SKILL.md)
for the nine-artifact `.specs/` workflow. Read its
[README](skills/engineering/spec-driven-development/README.md) for the scaffold,
structural checks, review gates and compatibility with existing PRD/TRD documents.
The older `spec-driven-workflow` remains available for its combined specification
format and existing generator, validator and test extractor. Do not overwrite it
or treat its score as validation of the split EARS format.

The upstream research snapshot is imported by `scripts/sync_vendor.py` into
[docs/reference-sources/addyosmani-sdd](docs/reference-sources/addyosmani-sdd/ATTRIBUTION.md).
It is reference material, not another routable skill. Do not edit it in place.
The integrated skill's own tests run in A0:

```bash
python3 -m unittest discover -s skills/engineering/spec-driven-development/tests -p 'test_*.py' -v
```

Passing structural checks does not prove that code implements a specification.
Read the actual diff, run the named tests, verify negative security paths, and
resolve independent review findings before marking a task complete.

## OpenHeart-derived analysis

[openheart-analysis](skills/engineering/openheart-analysis/SKILL.md) is an
independent source-analysis skill, not the OpenHeart application. Its workflow,
templates, dataset/schema and exporters are local. The selected upstream source
under `references/upstream` is script-managed evidence and must not be executed
or hand-edited. Read [the integration report](docs/openheart-integration.md)
before updating the source pin or changing equivalence claims. Run its tests:

```bash
python3 -m unittest discover -s skills/engineering/openheart-analysis/tests -v
```

## Adding a solution

```
solutions/<name>.md
```

A Solution Skill chains existing skills in order to solve one concrete problem. Frontmatter:

```yaml
name: idea-to-shipped-code          # lowercase kebab-case, unique
problem: "..."
summary: "..."
composed_by: Ronald Ng
input: a one-line idea
output: reviewed, shippable code
steps:
  - skill: to-spec                  # a real frontmatter name from skills/
    invocation: user                # explicit human stage for a user-only provider
    handoff: the spec               # the artifact passed to the next step
    why: turn the idea into a spec
prompt: |                            # the hand-off prompt another LLM executes
  ...
```

Rules: every `skill` must resolve to exactly one real skill — dangling references fail and
ambiguous names (a name matching more than one skill) fail. A solution references skills by
name and never copies their text; the `prompt` is written fresh. The credit is `composed_by`,
never "built by" — the skills stay their authors'. Validate with
`python3 scripts/check_solutions.py`.

A user-only step must declare `invocation: user` and the prompt must stop for
the independent human command. Omitted invocation defaults to model dispatch.
The checker rejects user-only automatic steps; it does not prove that a host
honors the human boundary at runtime.

## Where things are

```
skills/                        one directory per domain
skills/vendor.manifest.json    every vendored upstream: repo, author, licence, commit pin, exclusions
skills/pstack/                 vendored, read-only, refreshed automatically
skills/job-hunt/               vendored, read-only. skills/ plus the guides/ and templates/ they link into
scripts/sync_vendor.py         first import and every refresh use this one code path
scripts/lint_skills.py         SKILL.md metadata validation
scripts/generate_index.py      regenerates the README index from the tree
scripts/audit_third_party.py   reconciles licence markers against docs/third-party-inventory.json
scripts/check_links.py         relative links resolve, used by CI
scripts/sync_due.py            whether a refresh is due
scripts/check_solutions.py     validates every solution step resolves to one real skill
scripts/skill_lint_baseline.json  accepted pre-existing violations, plus non-skill path ignores
solutions/                     curated Solution Skills, one problem and ordered chain each
docs/ARCHITECTURE_REVIEW.md    the audit this structure came from, and the open backlog
docs/domain-descriptions.json  human prose for the generated index
docs/SKILL-SOLUTIONS.md        the problem-first paradigm spec
docs/skill-library.html        static prototype rendering the solutions
.github/workflows/a0-skills-checks.yml       the three checks, on every push and pull request
.github/workflows/sync-vendored-skills.yml  fortnightly upstream refresh, opens a pull request
```

## Things that will trip you up

- **The fortnightly cadence is a weekly cron with an even-ISO-week gate.** GitHub cron
  cannot express "every two weeks". Do not simplify the gate away.
- **A pull request opened by `GITHUB_TOKEN` cannot trigger `ci`.** The sync workflow
  therefore runs the three checks itself. If you move those steps out, the automated pull
  requests become unverified.
- **`--check` exits 1 when upstream moved.** That is a report, not a failure. Only
  `--validate-manifest` belongs in a blocking gate, because it needs no network.
- **`--validate-manifest` checks declarations, not truth.** It proves the tree matches what the
  manifest claims and that provenance, a licence copy or recorded evidence, and ownership
  records exist. It cannot
  prove an upstream had the right to license what it published, or that a declared author is the
  real one. Do not describe it as licence verification.
- **Symlinks in an upstream tree are a hard error, not a warning.** Following one would let
  upstream publish the contents of an arbitrary runner path into a public pull request.
- **Never hand-edit `.vendor-owned.json`.** The sync writes it to know what to delete next time.
  Editing it either orphans content or deletes something it should not.
- **The cadence is measured in days, not weeks.** `scripts/sync_due.py` reads `pinned_at` from
  the manifest. An even-ISO-week gate was tried and produces 21-day gaps; `--self-test` shows
  them. Do not replace this with cron arithmetic.
- **`poteto-mode` fails SK004 and SK005** because upstream names it `Poteto Mode`. It is
  reported as a warning, not an error, because vendored content cannot be corrected here.
  Do not "fix" it in place.
- **Some vendored skills assume a Cursor-style multi-model runner** (`poteto-mode`,
  `setup-pstack`, `arena`). The discipline is portable; the model names are not.
- **A vendored source can map several upstream subtrees, not one.** job-hunt-skills has 14
  links from its skills into a sibling `guides/` directory, and its state-layer contracts read
  the templates by path. The manifest maps the plugin's `skills/`, `guides/` and `templates/`
  subtrees at the same relative distance so those targets keep resolving.
  If you add a source, check its internal links before assuming `skills/` is self-contained.
- **`skills/job-hunt/skills/_shared/` has no SKILL.md** and is not a skill. It holds the
  shared state-layer contract. It is exempt from the per-skill provenance rule by design.
- **The job-hunt export toolchain is not vendored.** Upstream needs Node 22 and Typst for
  DOCX and PDF output. Markdown workflows are unaffected. Do not vendor the scripts without
  adding Node CI to keep them honest.

## Agent skills

### Issue tracker

GitHub issues in `bughunt8/skills`, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

The five canonical roles, each label string equal to its name: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: a lazily created `GLOSSARY.md` and existing `docs/adr/` at the root.
See `docs/agents/domain.md`. Do not invent domain content to fill a template.

### Invocation and Matt providers

Read [.agents/invocation.md](.agents/invocation.md) before selecting a companion.
The [dependency registry](.agents/skill-dependencies.json) binds the 27 stable
Matt providers to exact paths and resources. Validate it with
`python3 scripts/check_skill_dependencies.py --include-legacy`. User-only commands cannot be
called by another skill, even a user-invoked skill. Read setup seeds as data,
not as permission to activate setup. Use one model-invoked target per loader call.

Resolve `/grill-me-with-docs` as a human command alias before invocation.
It selects canonical `/grill-with-docs`, not a wrapper that calls a user-only
target. Resolve `/setup-github-repository` to the existing native
`github-repository-setup`. A host without alias expansion must use the canonical
command; a policy file is not evidence that its loader supports aliases.

Matt `research` and the separate hybrid research router are different providers.
Use the registry's exact Matt path for Matt consumers. If the host cannot
qualify the provider, block dispatch rather than choose by bare name. Bound
background reading workers to their assigned question, not recursive self-dispatch.

The native setup profile remains AGENTS-only and GitHub-Issues-only.
Vendor defaults do not authorize commits, publishing, readiness labels,
destructive cleanup, secrets changes, merges or deployment. Preserve existing
work and obtain authorization for the exact action. `prototype` may omit tests
only in approved isolated throwaway work; production adoption needs separate
tested implementation. `retro` recommends environment changes, not implicit
global or local writes. Existing SDD gates and independent review remain in force.

The [v1.3.1 migration guide](docs/matt-pocock-v1.3.1.md) records that release's
pins, archives and limits. The [tracking guide](docs/matt-pocock-tracking.md)
records the current release. Future imports and refreshes use
`scripts/sync_vendor.py`; never copy
external skills or forge ownership records. The one-time `--adopt-existing`
operation requires explicit source IDs, a verified complete-tree hash and an
unused archive path. Do not use it on an already managed source.

### Legacy harness consumers

Read [legacy bindings](docs/legacy-harness-bindings.md) before model dispatch
from a senior-engineer composition map or resuming an old harness state.
The existing builder owns all 18 generated domain inventories. After reviewed
Skill/resource changes, regenerate them with `--all --repo-root . --no-timestamp`
and require `--check` to pass. Never edit their hashes to conceal drift.

The compiler/controller use manifest, plan and state v2 with live provider
identity, invocation and file checks. Preserve old state and evidence; legacy
or stale state requires review and a NEW state filename, not an automatic reset.
Exact paths survive fresh-session directives. Qualification is not host
registration, execution authority or proof that a goal was accomplished.

Missing wrappers are blocked rather than invented. PM sprint retrospectives use
`/cs:pm sprint retrospective action items`; Matt's environment retrospective
requires explicit `--resolve retro --namespace matt --invoker user` in the
repository resolver. Do not turn a PM label into a human-only Skill call.

### Matt Pocock release tracking

`scripts/track_matt_release.py` updates the 28 Matt sources, the dependency
registry, generated attribution, docs, site and harness inventories as one unit.
It refuses a provider-set, invocation or graph-evidence change for human review.
See the [tracking guide](docs/matt-pocock-tracking.md). The staging workflow is
`.github/workflows/sync-matt-release.yml`.

## Commit convention

Conventional Commits. `feat(skills):`, `chore(vendor):`, `docs(readme):`, `fix(scripts):`.
