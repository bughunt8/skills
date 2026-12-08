#!/usr/bin/env python3
"""Deployment gate contracts and in-memory regression proofs.

Run from the repository root: python3 site/tests/test_deploy_workflows.py
Requires PyYAML and Node. The browser proof runs separately in site-validate.
These tests read workflow files but never rewrite them or contact a live site.
"""

from copy import deepcopy
from pathlib import Path
import json
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
STAGING = "https://mediumvioletred-coyote-692292.hostingersite.com/"
PRODUCTION = "https://skills.ronald.ng"
REFRESH = "m1-site-refresh-sources"
VENDOR_SYNC = "sync-vendored-skills"
WORKFLOW_NAMES = (
    "a2-site-deploy-staging", "b2-site-deploy-production", "s2-site-deploy",
    "s3-site-verify", "s1-site-validate", REFRESH, VENDOR_SYNC,
    "sync-matt-release",
)
CALLERS = {"staging": "a2-site-deploy-staging", "production": "b2-site-deploy-production"}
SMOKE_COMMAND = 'node scripts/smoke.mjs "$SITE_URL" "$EXPECTED_SHA"'
TARGET_COMMAND = (
    'node site/scripts/check-deploy-target.mjs "$DEPLOY_ENVIRONMENT" "$SITE_URL"'
)
DELETE = object()

# The vendored refresh only acts when its fortnightly due check says the interval
# has elapsed, so every step in that job carries this condition.
DUE_GATE = "steps.due.outputs.run == 'true'"

# The scheduled site refresh. `build.py --refresh` moves the pins in
# site/sources.json before later collection steps can fail, so the rebuild is
# only trustworthy behind a pipefail guard and change detection that includes
# the pins; and its GITHUB_TOKEN pull request only carries validation that ran
# in the job itself, because such a pull request cannot trigger ci.
CHANGED_GATE = "steps.rebuild.outputs.changed == 'true'"
REBUILD_COMMAND = "python3 build.py --refresh --write | tee /tmp/build.log"
CHANGE_DETECT = "git diff --quiet -- index.html data.js sources.json"
REPOSITORY_CHECKS = (
    "python3 scripts/lint_skills.py --self-test",
    "python3 scripts/lint_skills.py",
    "python3 scripts/generate_index.py --check",
    "python3 scripts/sync_vendor.py --validate-manifest",
    "python3 scripts/audit_third_party.py",
    "python3 scripts/check_links.py",
    "python3 scripts/check_solutions.py",
)
SITE_REPRODUCIBILITY_CHECK = "python3 site/build.py --check"


class WorkflowLoader(yaml.SafeLoader):
    """Keep GitHub's `on` key a string, without losing true/false booleans."""


WorkflowLoader.yaml_implicit_resolvers = {
    key: [(tag, pattern) for tag, pattern in values
          if tag != "tag:yaml.org,2002:bool"]
    for key, values in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
WorkflowLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$", re.IGNORECASE),
    list("tTfF"),
)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def load_workflows():
    return {
        name: yaml.load(
            (ROOT / ".github" / "workflows" / f"{name}.yml").read_text(),
            Loader=WorkflowLoader,
        )
        for name in WORKFLOW_NAMES
    }


def get_job(workflow, name, label):
    value = workflow.get("jobs", {}).get(name)
    require(isinstance(value, dict), f"{label}: missing {name} job")
    return value


def needs(job):
    value = job.get("needs", [])
    require(isinstance(value, (list, str)), "needs must be a job name or list")
    return [value] if isinstance(value, str) else value


def blocking(value, label, allow_if=False):
    require("continue-on-error" not in value, f"{label}: continue-on-error is forbidden")
    if not allow_if:
        require("if" not in value, f"{label}: conditional skips are forbidden")


def required_input(workflow, name, label):
    value = workflow.get("on", {}).get("workflow_call", {}).get("inputs", {}).get(name)
    require(isinstance(value, dict), f"{label}: missing {name} input")
    require(value.get("required") is True, f"{label}: {name} must be required")
    require(value.get("type") == "string", f"{label}: {name} must be a string")
    require("default" not in value, f"{label}: {name} must not have a default")


def find_step(job, script, label):
    found = [step for step in job.get("steps", [])
             if script in step.get("run", "")]
    require(len(found) == 1, f"{label}: must run {script} exactly once")
    return found[0]


def effective_run_setting(workflow, job, step, key, default):
    value = workflow.get("defaults", {}).get("run", {}).get(key, default)
    value = job.get("defaults", {}).get("run", {}).get(key, value)
    return step.get(key, value)


def check_command(workflow, job, step, commands, label):
    blocking(step, label)
    shell = effective_run_setting(workflow, job, step, "shell", "bash")
    require(shell in ("bash", "sh"), f"{label}: use a normal failing shell")
    directory = effective_run_setting(
        workflow, job, step, "working-directory", "."
    )
    require((directory, step.get("run", "").strip()) in commands,
            f"{label}: command must run directly without tolerated failure")


def check_env(workflow, job, step, expected, label):
    env = {**workflow.get("env", {}), **job.get("env", {}), **step.get("env", {})}
    for name, value in expected.items():
        require(env.get(name) == value, f"{label}: {name} must come from the input")


def check_refresh_contract(workflow):
    """Issues #54 and #55.

    #54: `build.py --refresh` moves the pins in sources.json before later
    collection steps can fail. Without pipefail, `build.py | tee` reports
    tee's success, and change detection that ignores sources.json then ends
    the run green with changed=false, discarding the re-pin with the runner.
    #55: the pull request is opened by GITHUB_TOKEN, which cannot trigger the
    ci workflow, so the gates a pull request to staging would run have to run
    in this job, before the pull request is opened.
    """
    label = REFRESH
    job = get_job(workflow, "refresh", label)
    steps = job.get("steps", [])

    rebuild = find_step(job, REBUILD_COMMAND, label)
    blocking(rebuild, f"{label} rebuild")
    lines = [line.strip() for line in rebuild.get("run", "").splitlines() if line.strip()]
    require(lines and lines[0].startswith("set ") and "pipefail" in lines[0],
            f"{label}: the rebuild must open with a pipefail guard, "
            "or tee masks a failed build")
    build_lines = [line for line in lines if REBUILD_COMMAND in line]
    require(len(build_lines) == 1 and "|| true" not in build_lines[0],
            f"{label}: the rebuild must run once and its failure must not be tolerated")
    diff_lines = [line for line in lines if "git diff --quiet" in line]
    require(len(diff_lines) == 1, f"{label}: expected exactly one change-detection diff")
    for name in ("index.html", "data.js", "sources.json"):
        require(re.search(rf"\b{re.escape(name)}\b", diff_lines[0]),
                f"{label}: change detection must include {name}, or a moved pin "
                "reports no upstream changes and is discarded")

    pulls = [step for step in steps if "create-pull-request" in str(step.get("uses", ""))]
    require(len(pulls) == 1, f"{label}: expected exactly one create-pull-request step")
    pull_index = steps.index(pulls[0])
    for gate_name, marker, commands in (
        ("repository checks", "scripts/lint_skills.py --self-test", REPOSITORY_CHECKS),
        ("site build reproducibility", SITE_REPRODUCIBILITY_CHECK,
         (SITE_REPRODUCIBILITY_CHECK,)),
    ):
        step = find_step(job, marker, label)
        require("continue-on-error" not in step,
                f"{label} {gate_name}: continue-on-error is forbidden")
        require(step.get("if", CHANGED_GATE) == CHANGED_GATE,
                f"{label} {gate_name}: may only be skipped when nothing changed")
        require(step.get("working-directory") == ".",
                f"{label} {gate_name}: must run from the repository root; "
                "the job default working-directory is site")
        script = [line.strip() for line in step.get("run", "").splitlines()]
        for command in commands:
            require(command in script,
                    f"{label} {gate_name}: must run {command} exactly as the "
                    "existing workflows invoke it")
        require(steps.index(step) < pull_index,
                f"{label} {gate_name} must run before the pull request is opened")

    with_block = pulls[0].get("with", {})
    require(with_block.get("base") == "staging",
            f"{label}: the pull request must keep targeting staging")
    add_paths = with_block.get("add-paths", "")
    if isinstance(add_paths, list):
        add_paths = "\n".join(add_paths)
    for path in ("site/index.html", "site/data.js", "site/sources.json"):
        require(path in add_paths.split(), f"{label}: add-paths must keep {path}")
    require(pulls[0].get("if", CHANGED_GATE) == CHANGED_GATE,
            f"{label}: the pull request step may only be skipped when nothing changed")


def check_refresh_candidate_validation(workflows):
    """Mirror S1's executable gates without checking out the old revision again."""
    workflow = workflows[REFRESH]
    job = get_job(workflow, "refresh", REFRESH)
    blocking(job, "refresh job")
    steps = job["steps"]
    rebuild = steps.index(find_step(job, REBUILD_COMMAND, REFRESH))
    pull = next(i for i, step in enumerate(steps)
                if "create-pull-request" in step.get("uses", ""))
    candidate_steps = steps[rebuild + 1:pull]
    checkout = [step for step in steps[:rebuild]
                if "actions/checkout@" in step.get("uses", "")]
    require(len(checkout) == 1 and checkout[0].get("with", {}).get("fetch-depth") == 0,
            "refresh history scan requires a full initial checkout")
    require(checkout[0].get("with", {}).get("ref") == "staging",
            "refresh must check out staging: the schedule runs from the default "
            "branch, and a main checkout would open a pull request that reverts staging")
    require(not any("actions/checkout@" in step.get("uses", "")
                    or re.search(r"git\s+(?:reset|checkout|restore|clean)\b",
                                 step.get("run", "")) for step in candidate_steps),
            "refresh candidate must not be replaced by a checkout or reset")
    for name, source_job in workflows["s1-site-validate"]["jobs"].items():
        if name == "gate":
            continue
        for source in source_job["steps"]:
            action = source.get("uses", "")
            if "run" not in source and not action.startswith("gitleaks/"):
                continue
            matches = [step for step in candidate_steps
                       if (step.get("run") == source["run"] if "run" in source
                           else step.get("uses") == action)]
            require(matches, f"refresh candidate validation missing S1 gate: {source.get('name', source.get('run', action))}")
            for step in matches:
                blocking(step, "refresh candidate gate", allow_if=True)
                require(step.get("if", CHANGED_GATE) == CHANGED_GATE,
                        "refresh candidate gate may only skip an unchanged tree")
                require(effective_run_setting(workflow, job, step, "working-directory", ".")
                        == effective_run_setting(workflows["s1-site-validate"], source_job,
                                                 source, "working-directory", "."),
                        "refresh candidate gate must use S1 working directory")
                require(step.get("env", {}) == source.get("env", {}),
                        "refresh candidate gate must preserve S1 environment")
                require(step.get("shell", "bash") == source.get("shell", "bash"),
                        "refresh candidate gate must preserve S1 shell")


def check_vendor_sync_contract(workflow):
    """A vendored refresh changes the library, so it must rebuild the page.

    The refresh used to open its pull request against main, where it merged on
    its own without a rebuild. The live page then claimed 491 skills while the
    library held 497, and the next pull request to main failed the build gate
    on a defect it had inherited rather than introduced.

    Two properties close that: the pull request targets staging, so the change
    travels the reviewed promotion path, and the page is rebuilt and checked in
    the same job, so the page cannot disagree with the library it describes.
    """
    label = VENDOR_SYNC
    job = get_job(workflow, "sync", label)
    steps = job.get("steps", [])

    checkouts = [step for step in steps
                 if str(step.get("uses", "")).startswith("actions/checkout@")]
    require(len(checkouts) == 1, f"{label}: expected exactly one checkout")
    require(checkouts[0].get("with", {}).get("ref") == "staging",
            f"{label}: must check out staging; the schedule runs from the default "
            "branch, and a main checkout would open a pull request that reverts staging")
    require(checkouts[0].get("with", {}).get("persist-credentials") is False,
            f"{label}: checkout must not persist credentials")

    rebuild = find_step(job, "site/build.py --write", label)
    blocking(rebuild, f"{label} rebuild", allow_if=True)
    require(rebuild.get("if", DUE_GATE) == DUE_GATE,
            f"{label}: the rebuild may only be skipped when the due check says to run")
    require("--refresh" not in rebuild.get("run", ""),
            f"{label}: the rebuild must not re-pin the external sources; "
            "that is the site refresh workflow's job")

    check = find_step(job, "site/build.py --check", label)
    blocking(check, f"{label} site build reproducibility", allow_if=True)
    require(check.get("if", DUE_GATE) == DUE_GATE,
            f"{label}: the page check may only be skipped when the due check says to run")

    pulls = [step for step in steps if "create-pull-request" in str(step.get("uses", ""))]
    require(len(pulls) == 1, f"{label}: expected exactly one create-pull-request step")
    pull_index = steps.index(pulls[0])
    require(steps.index(rebuild) < pull_index,
            f"{label}: the page must be rebuilt before the pull request is opened")
    require(steps.index(check) < pull_index,
            f"{label}: the page must be verified before the pull request is opened")

    with_block = pulls[0].get("with", {})
    require(with_block.get("base") == "staging",
            f"{label}: the pull request must target staging, not main")
    add_paths = with_block.get("add-paths", "")
    if isinstance(add_paths, list):
        add_paths = "\n".join(add_paths)
    for path in ("site/index.html", "site/data.js", "site/intro.html"):
        require(path in add_paths.split(),
                f"{label}: add-paths must keep {path}, or the rebuilt page is "
                "not part of the pull request")


def check_matt_release_contract(workflow):
    """The Matt tracker opens a staging pull request and gates it inside the job."""
    label = "sync-matt-release"
    triggers = workflow.get("on") or {}
    require(triggers.get("workflow_dispatch") is not None,
            f"{label}: manual dispatch must stay available")
    require(bool(triggers.get("schedule")), f"{label}: expected a schedule trigger")
    require(workflow.get("permissions", {}).get("contents") == "read",
            f"{label}: top-level permissions must stay read-only")
    concurrency = workflow.get("concurrency") or {}
    require(concurrency.get("group") == label,
            f"{label}: expected a stable concurrency group")
    require(concurrency.get("cancel-in-progress") is False,
            f"{label}: a release update must not cancel a running one")
    job = get_job(workflow, "sync", label)
    require(job.get("permissions", {}).get("contents") == "write",
            f"{label}: sync job needs contents write")
    require(job.get("permissions", {}).get("pull-requests") == "write",
            f"{label}: sync job needs pull-requests write")

    checkouts = [step for step in job.get("steps", [])
                 if str(step.get("uses", "")).startswith("actions/checkout@")]
    require(len(checkouts) == 1, f"{label}: expected exactly one checkout")
    require(checkouts[0].get("with", {}).get("ref") == "staging",
            f"{label}: must check out staging")
    require(checkouts[0].get("with", {}).get("persist-credentials") is False,
            f"{label}: checkout must not persist credentials")

    runs = "\n".join(step.get("run", "") for step in job.get("steps", []))
    for command in (
        "track_matt_release.py --check",
        "track_matt_release.py --write",
        "check_skill_dependencies.py --include-legacy",
        "harness_manifest_builder.py --check",
        "site/build.py --check",
        "npx playwright test",
    ):
        require(command in runs, f"{label}: missing in-job gate {command}")

    checks = [step for step in job.get("steps", [])
              if "track_matt_release.py --check" in step.get("run", "")]
    require(len(checks) == 1, f"{label}: expected exactly one check step")
    check_run = checks[0]["run"]
    require("-eq 0" in check_run and "-eq 1" in check_run,
            f"{label}: the check step must accept current and update exits only")
    require("exit" in check_run,
            f"{label}: a refusal must fail the job instead of continuing")

    pulls = [step for step in job.get("steps", [])
             if "create-pull-request" in str(step.get("uses", ""))]
    require(len(pulls) == 1, f"{label}: expected exactly one create-pull-request step")
    pull_with = pulls[0].get("with", {})
    require(pull_with.get("base") == "staging",
            f"{label}: the pull request must target staging")
    token = str(pull_with.get("token", ""))
    require("SYNC_PAT" in token and "GITHUB_TOKEN" in token,
            f"{label}: the token must prefer SYNC_PAT and fall back to GITHUB_TOKEN")
    add_paths = pull_with.get("add-paths", "")
    if isinstance(add_paths, list):
        add_paths = "\n".join(add_paths)
    for path in ("skills/", "docs/", ".agents/", "README.md", "AGENTS.md",
                 "THIRD_PARTY_NOTICES.md", "site/index.html", "site/data.js",
                 "site/intro.html", "site/tests/library-size.mjs"):
        require(path in add_paths.split(),
                f"{label}: add-paths must include {path}")


def check_contract(workflows):
    for environment, url in (("staging", STAGING), ("production", PRODUCTION)):
        workflow = workflows[CALLERS[environment]]
        caller = get_job(workflow, "deploy", environment)
        gate = get_job(workflow, "gate", environment)
        blocking(caller, f"{environment} deploy")
        blocking(gate, f"{environment} gate")
        require(gate.get("uses") == "./.github/workflows/s1-site-validate.yml",
                f"{environment}: must call site-validate")
        require("gate" in needs(caller), f"{environment}: deploy must need gate")
        require(caller.get("uses") == "./.github/workflows/s2-site-deploy.yml",
                f"{environment}: must call shared deploy")
        require(caller.get("with", {}).get("environment") == environment,
                f"{environment}: wrong deployment environment")
        require(caller.get("with", {}).get("url") == url,
                f"{environment}: URL must be the approved literal")

    deploy = workflows["s2-site-deploy"]
    required_input(deploy, "url", "shared deploy")
    target = get_job(deploy, "target", "shared deploy")
    publish = get_job(deploy, "deploy", "shared deploy")
    blocking(target, "target")
    blocking(publish, "publish")
    require("target" in needs(publish), "publish must need target before uploading")
    for step in target.get("steps", []):
        blocking(step, "target step")
    target_step = find_step(target, "check-deploy-target.mjs", "target")
    check_command(deploy, target, target_step, {(".", TARGET_COMMAND)}, "target command")
    check_env(deploy, target, target_step, {
        "DEPLOY_ENVIRONMENT": "${{ inputs.environment }}",
        "SITE_URL": "${{ inputs.url }}",
    }, "target")

    verifier = get_job(deploy, "verify", "shared deploy")
    blocking(verifier, "deploy verifier")
    require("deploy" in needs(verifier), "verifier must need deploy")
    require(verifier.get("uses") == "./.github/workflows/s3-site-verify.yml",
            "deploy verifier must call site-verify")
    require(verifier.get("with", {}).get("url") == "${{ inputs.url }}",
            "deploy verifier URL must come from inputs.url")
    require(verifier.get("with", {}).get("expected_sha") == "${{ github.sha }}",
            "deploy verifier SHA must be github.sha")

    verify = workflows["s3-site-verify"]
    for name in ("url", "expected_sha"):
        required_input(verify, name, "s3-site-verify")
    job = get_job(verify, "verify", "s3-site-verify")
    blocking(job, "site-verify job")
    for step in job.get("steps", []):
        blocking(step, "site-verify step")
    smoke = find_step(job, "scripts/smoke.mjs", "s3-site-verify")
    check_command(verify, job, smoke, {("site", SMOKE_COMMAND)}, "smoke")
    check_env(verify, job, smoke, {
        "SITE_URL": "${{ inputs.url }}",
        "EXPECTED_SHA": "${{ inputs.expected_sha }}",
    }, "smoke")

    validate = workflows["s1-site-validate"]
    contract = get_job(validate, "deployment_contract", "s1-site-validate")
    blocking(contract, "deployment_contract")
    for step in contract.get("steps", []):
        blocking(step, "deployment_contract step")
    for script, commands in (
        ("test_deploy_workflows.py", {
            (".", "python3 site/tests/test_deploy_workflows.py"),
            ("site", "python3 tests/test_deploy_workflows.py"),
        }),
        ("prove-deploy-gate.mjs", {
            (".", "node site/scripts/prove-deploy-gate.mjs"),
            ("site", "node scripts/prove-deploy-gate.mjs"),
        }),
    ):
        step = find_step(contract, script, "deployment_contract")
        check_command(validate, contract, step, commands, f"deployment_contract {script}")
    aggregate = get_job(validate, "gate", "s1-site-validate")
    blocking(aggregate, "aggregate gate", allow_if=True)
    require("deployment_contract" in needs(aggregate),
            "aggregate gate must need deployment_contract")
    require(aggregate.get("if") in ("always()", "${{ always() }}"),
            "aggregate gate must run even when a required job fails")

    check_refresh_contract(workflows[REFRESH])
    check_refresh_candidate_validation(workflows)
    check_vendor_sync_contract(workflows[VENDOR_SYNC])
    check_matt_release_contract(workflows["sync-matt-release"])


class WorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflows = load_workflows()

    def prove_mutation(self, label, path, value, message):
        # A broken baseline must fail, not make every negative test look useful.
        check_contract(self.workflows)
        changed = deepcopy(self.workflows)
        parent = changed
        for key in path[:-1]:
            parent = parent[key]
        if value is DELETE:
            del parent[path[-1]]
        else:
            parent[path[-1]] = value
        with self.assertRaisesRegex(AssertionError, message):
            check_contract(changed)
        self.assertEqual(self.workflows, load_workflows(), "mutation touched source files")
        print(f"PROVED workflow mutation: {label}", flush=True)

    def step_path(self, workflow, job, script):
        steps = self.workflows[workflow]["jobs"][job]["steps"]
        index = next(index for index, step in enumerate(steps)
                     if script in step.get("run", ""))
        return (workflow, "jobs", job, "steps", index)

    def test_yaml_on_and_required_booleans_keep_their_types(self):
        parsed = yaml.load(
            "on:\n  workflow_call:\n    required: true\ncontinue-on-error: false\n",
            Loader=WorkflowLoader,
        )
        self.assertIs(parsed["on"]["workflow_call"]["required"], True)
        self.assertIs(parsed["continue-on-error"], False)
        self.assertEqual(yaml.safe_load("on: true"), {True: True},
                         "custom loader must not change PyYAML's global resolver")

    def test_checked_in_workflows_obey_contract(self):
        check_contract(self.workflows)

    def test_caller_url_regressions_are_detected(self):
        for environment in ("staging", "production"):
            for label, value in (("empty URL", ""), ("out-of-scope vars", "${{ vars.SITE_URL }}"),
                                 ("wrong URL", "https://unexpected.invalid/")):
                with self.subTest(environment=environment, defect=label):
                    self.prove_mutation(
                        f"{environment} {label}",
                        (CALLERS[environment], "jobs", "deploy", "with", "url"),
                        value, "URL must be the approved literal",
                    )

    def test_required_input_regressions_are_detected(self):
        for workflow, name in (("s2-site-deploy", "url"), ("s3-site-verify", "url"),
                               ("s3-site-verify", "expected_sha")):
            path = (workflow, "on", "workflow_call", "inputs", name)
            for key, value, message in (
                ("required", False, "must be required"),
                ("required", DELETE, "must be required"),
                ("default", "", "must not have a default"),
                ("type", "boolean", "must be a string"),
            ):
                with self.subTest(workflow=workflow, input=name, defect=key, value=value):
                    self.prove_mutation(f"{workflow} {name} {key}", (*path, key), value, message)
            with self.subTest(workflow=workflow, input=name, defect="missing input"):
                self.prove_mutation(f"{workflow} missing {name}", path, DELETE, f"missing {name} input")

    def test_removed_jobs_and_dependencies_are_detected(self):
        mutations = (
            ("s2-site-deploy", "verify", "shared deploy: missing verify job"),
            ("s2-site-deploy", "target", "shared deploy: missing target job"),
            ("s3-site-verify", "verify", "site-verify: missing verify job"),
            ("s1-site-validate", "deployment_contract", "missing deployment_contract job"),
        )
        for workflow, job, message in mutations:
            with self.subTest(workflow=workflow, job=job):
                self.prove_mutation(f"removed {workflow}/{job}",
                                    (workflow, "jobs", job), DELETE, message)
        for workflow, job, message in (
            ("s2-site-deploy", "verify", "verifier must need deploy"),
            ("s2-site-deploy", "deploy", "publish must need target"),
            ("a2-site-deploy-staging", "deploy", "deploy must need gate"),
            ("b2-site-deploy-production", "deploy", "deploy must need gate"),
            ("s1-site-validate", "gate", "aggregate gate must need deployment_contract"),
        ):
            with self.subTest(workflow=workflow, dependency=job):
                self.prove_mutation(f"omitted {workflow}/{job} dependency",
                                    (workflow, "jobs", job, "needs"), [], message)

    def test_empty_skip_and_tolerated_job_failures_are_detected(self):
        for workflow, job in (
            ("a2-site-deploy-staging", "deploy"), ("b2-site-deploy-production", "deploy"),
            ("s2-site-deploy", "target"), ("s2-site-deploy", "deploy"),
            ("s2-site-deploy", "verify"), ("s3-site-verify", "verify"),
            ("s1-site-validate", "deployment_contract"),
        ):
            for key, value, message in (
                ("if", "inputs.url != ''", "conditional skips are forbidden"),
                ("continue-on-error", True, "continue-on-error is forbidden"),
            ):
                with self.subTest(workflow=workflow, job=job, defect=key):
                    self.prove_mutation(f"{workflow}/{job} {key}",
                                        (workflow, "jobs", job, key), value, message)

    def test_verifier_wiring_regressions_are_detected(self):
        path = ("s2-site-deploy", "jobs", "verify")
        for suffix, value, message in (
            (("uses",), "./.github/workflows/s1-site-validate.yml", "must call site-verify"),
            (("with", "url"), "${{ vars.SITE_URL }}", "URL must come from inputs.url"),
            (("with", "expected_sha"), "${{ github.event.before }}", "SHA must be github.sha"),
            (("with", "expected_sha"), DELETE, "SHA must be github.sha"),
        ):
            with self.subTest(defect=suffix):
                self.prove_mutation(f"verifier {suffix}", (*path, *suffix), value, message)

    def test_smoke_command_cannot_skip_or_swallow_failure(self):
        path = self.step_path("s3-site-verify", "verify", "scripts/smoke.mjs")
        for key, value, message in (
            ("run", SMOKE_COMMAND + " || true", "without tolerated failure"),
            ("run", "set +e\n" + SMOKE_COMMAND + "\nexit 0", "without tolerated failure"),
            ("run", f"if {SMOKE_COMMAND}; then echo ok; fi", "without tolerated failure"),
            ("run", 'node scripts/smoke.mjs "$SITE_URL"', "without tolerated failure"),
            ("run", "echo skipped", "must run scripts/smoke.mjs exactly once"),
            ("if", "inputs.url != ''", "conditional skips are forbidden"),
            ("continue-on-error", True, "continue-on-error is forbidden"),
            ("shell", "bash {0} || true", "normal failing shell"),
            ("working-directory", ".", "without tolerated failure"),
        ):
            with self.subTest(defect=key, value=value):
                self.prove_mutation(f"smoke {key}: {value}", (*path, key), value, message)
        for name in ("SITE_URL", "EXPECTED_SHA"):
            with self.subTest(env=name):
                self.prove_mutation(f"smoke {name} from vars", (*path, "env", name),
                                    "${{ vars.SITE_URL }}", f"{name} must come from the input")

    def test_validation_proofs_cannot_be_omitted_or_tolerated(self):
        for script in ("test_deploy_workflows.py", "prove-deploy-gate.mjs"):
            path = self.step_path("s1-site-validate", "deployment_contract", script)
            original = self.workflows["s1-site-validate"]["jobs"]["deployment_contract"]["steps"][path[-1]]
            for key, value, message in (
                ("run", "echo skipped", f"must run {re.escape(script)} exactly once"),
                ("run", original["run"] + " || true", "without tolerated failure"),
                ("if", "false", "conditional skips are forbidden"),
                ("continue-on-error", True, "continue-on-error is forbidden"),
            ):
                with self.subTest(script=script, defect=key):
                    self.prove_mutation(f"{script} {key}", (*path, key), value, message)

    def test_target_preflight_cannot_be_bypassed(self):
        path = self.step_path("s2-site-deploy", "target", "check-deploy-target.mjs")
        for key, value, message in (
            ("run", "echo skipped", "must run check-deploy-target.mjs exactly once"),
            ("run", TARGET_COMMAND + " || true", "without tolerated failure"),
            ("if", "inputs.url != ''", "conditional skips are forbidden"),
            ("continue-on-error", True, "continue-on-error is forbidden"),
        ):
            with self.subTest(defect=key):
                self.prove_mutation(f"target preflight {key}", (*path, key), value, message)
        for name in ("DEPLOY_ENVIRONMENT", "SITE_URL"):
            with self.subTest(env=name):
                self.prove_mutation(f"target preflight {name}", (*path, "env", name),
                                    "", f"{name} must come from the input")

    def test_aggregate_cannot_skip_or_tolerate_failed_contract(self):
        for key, value, message in (
            ("if", "success()", "must run even when a required job fails"),
            ("continue-on-error", True, "continue-on-error is forbidden"),
        ):
            with self.subTest(defect=key):
                self.prove_mutation(f"aggregate gate {key}",
                                    ("s1-site-validate", "jobs", "gate", key), value, message)

    def test_refresh_rebuild_cannot_swallow_a_build_failure(self):
        path = self.step_path(REFRESH, "refresh", REBUILD_COMMAND)
        original = self.workflows[REFRESH]["jobs"]["refresh"]["steps"][path[-1]]["run"]
        lines = original.splitlines()
        for defect, value, message in (
            ("no shell guard", "\n".join(lines[1:]) + "\n", "pipefail guard"),
            ("guard without pipefail", "\n".join(["set -eu", *lines[1:]]) + "\n",
             "pipefail guard"),
            ("tolerated failure",
             original.replace(REBUILD_COMMAND, REBUILD_COMMAND + " || true"),
             "failure must not be tolerated"),
            ("build removed", "echo skipped",
             f"must run {re.escape(REBUILD_COMMAND)} exactly once"),
        ):
            with self.subTest(defect=defect):
                self.prove_mutation(f"rebuild {defect}", (*path, "run"), value, message)
        for key, value, message in (
            ("if", "false", "conditional skips are forbidden"),
            ("continue-on-error", True, "continue-on-error is forbidden"),
        ):
            with self.subTest(defect=key):
                self.prove_mutation(f"rebuild {key}", (*path, key), value, message)

    def test_refresh_change_detection_covers_the_pins(self):
        path = self.step_path(REFRESH, "refresh", REBUILD_COMMAND)
        original = self.workflows[REFRESH]["jobs"]["refresh"]["steps"][path[-1]]["run"]
        pin_blind = original.replace(CHANGE_DETECT,
                                     "git diff --quiet -- index.html data.js")
        self.prove_mutation(
            "change detection drops sources.json", (*path, "run"), pin_blind,
            r"change detection must include sources\.json",
        )

    def test_refresh_repository_checks_run_in_job_and_cannot_be_skipped(self):
        path = self.step_path(REFRESH, "refresh", "scripts/lint_skills.py --self-test")
        original = self.workflows[REFRESH]["jobs"]["refresh"]["steps"][path[-1]]["run"]
        dropped = original.replace("python3 scripts/check_solutions.py\n", "")
        tolerated = original.replace(
            "python3 scripts/audit_third_party.py\n",
            "python3 scripts/audit_third_party.py || true\n")
        for defect, value, message in (
            ("check dropped", dropped, r"must run python3 scripts/check_solutions\.py"),
            ("check tolerated", tolerated, r"must run python3 scripts/audit_third_party\.py"),
            ("step removed", "echo skipped",
             r"must run scripts/lint_skills\.py --self-test exactly once"),
        ):
            with self.subTest(defect=defect):
                self.prove_mutation(f"repository checks {defect}",
                                    (*path, "run"), value, message)
        for key, value, message in (
            ("if", "false", "may only be skipped when nothing changed"),
            ("continue-on-error", True, "continue-on-error is forbidden"),
            ("working-directory", "site", "must run from the repository root"),
            ("working-directory", DELETE, "must run from the repository root"),
        ):
            with self.subTest(defect=key):
                self.prove_mutation(f"repository checks {key}",
                                    (*path, key), value, message)

    def test_refresh_reproducibility_gate_runs_in_job_and_cannot_be_skipped(self):
        path = self.step_path(REFRESH, "refresh", "site/build.py --check")
        original = self.workflows[REFRESH]["jobs"]["refresh"]["steps"][path[-1]]["run"]
        for defect, value, message in (
            ("invoked from the wrong directory",
             original.replace(SITE_REPRODUCIBILITY_CHECK, "python3 build.py --check"),
             r"must run python3 site/build\.py --check exactly once"),
            ("tolerated failure",
             original.replace(SITE_REPRODUCIBILITY_CHECK,
                              SITE_REPRODUCIBILITY_CHECK + " || true"),
             r"must run python3 site/build\.py --check exactly as"),
            ("step removed", "echo skipped",
             r"must run python3 site/build\.py --check exactly once"),
        ):
            with self.subTest(defect=defect):
                self.prove_mutation(f"reproducibility gate {defect}",
                                    (*path, "run"), value, message)
        for key, value, message in (
            ("if", "false", "may only be skipped when nothing changed"),
            ("continue-on-error", True, "continue-on-error is forbidden"),
            ("working-directory", "site", "must run from the repository root"),
            ("working-directory", DELETE, "must run from the repository root"),
        ):
            with self.subTest(defect=key):
                self.prove_mutation(f"reproducibility gate {key}",
                                    (*path, key), value, message)

    def test_refresh_pull_request_keeps_targeting_staging_and_the_pins(self):
        steps = self.workflows[REFRESH]["jobs"]["refresh"]["steps"]
        index = next(i for i, step in enumerate(steps)
                     if "create-pull-request" in str(step.get("uses", "")))
        path = (REFRESH, "jobs", "refresh", "steps", index)
        self.prove_mutation("pull request targets main", (*path, "with", "base"),
                            "main", "must keep targeting staging")
        self.prove_mutation("add-paths drops sources.json", (*path, "with", "add-paths"),
                            ["site/index.html", "site/data.js"],
                            r"add-paths must keep site/sources\.json")
        self.prove_mutation("pull request skip gate", (*path, "if"), "false",
                            "may only be skipped when nothing changed")

    def test_vendor_sync_pull_request_keeps_targeting_staging(self):
        steps = self.workflows[VENDOR_SYNC]["jobs"]["sync"]["steps"]
        index = next(i for i, step in enumerate(steps)
                     if "create-pull-request" in str(step.get("uses", "")))
        path = (VENDOR_SYNC, "jobs", "sync", "steps", index)
        self.prove_mutation("vendor pull request targets main", (*path, "with", "base"),
                            "main", "must target staging, not main")
        self.prove_mutation("vendor add-paths drops intro.html",
                            (*path, "with", "add-paths"),
                            ["site/index.html", "site/data.js"],
                            r"add-paths must keep site/intro\.html")

    def test_vendor_sync_checks_out_staging(self):
        steps = self.workflows[VENDOR_SYNC]["jobs"]["sync"]["steps"]
        index = next(i for i, step in enumerate(steps)
                     if str(step.get("uses", "")).startswith("actions/checkout@"))
        path = (VENDOR_SYNC, "jobs", "sync", "steps", index)
        self.prove_mutation("vendor sync checks out main", (*path, "with", "ref"),
                            "main", "must check out staging")
        self.prove_mutation("vendor sync checkout persists credentials",
                            (*path, "with", "persist-credentials"), True,
                            "must not persist credentials")

    def test_refresh_checks_out_staging(self):
        steps = self.workflows[REFRESH]["jobs"]["refresh"]["steps"]
        index = next(i for i, step in enumerate(steps)
                     if str(step.get("uses", "")).startswith("actions/checkout@"))
        path = (REFRESH, "jobs", "refresh", "steps", index)
        self.prove_mutation("refresh checks out main", (*path, "with", "ref"),
                            "main", "must check out staging")

    def test_vendor_sync_rebuilds_and_checks_the_page(self):
        rebuild = self.step_path(VENDOR_SYNC, "sync", "site/build.py --write")
        self.prove_mutation("vendor sync does not rebuild the page",
                            rebuild, DELETE, "must run site/build.py --write exactly once")
        self.prove_mutation("vendor rebuild re-pins the external sources",
                            (*rebuild, "run"),
                            "python3 site/build.py --write --refresh",
                            "must not re-pin the external sources")
        check = self.step_path(VENDOR_SYNC, "sync", "site/build.py --check")
        self.prove_mutation("vendor sync does not verify the page",
                            check, DELETE, "must run site/build.py --check exactly once")
        for key, value, message in (
            ("continue-on-error", True, "continue-on-error is forbidden"),
        ):
            self.prove_mutation(f"vendor page check {key}", (*check, key), value, message)

    def test_vendor_sync_rebuilds_the_page_before_the_pull_request_is_opened(self):
        check_contract(self.workflows)  # the baseline must pass
        changed = deepcopy(self.workflows)
        steps = changed[VENDOR_SYNC]["jobs"]["sync"]["steps"]
        pull = next(step for step in steps
                    if "create-pull-request" in str(step.get("uses", "")))
        steps.remove(pull)
        steps.insert(0, pull)
        with self.assertRaisesRegex(AssertionError, "before the pull request is opened"):
            check_contract(changed)
        print("PROVED vendor page must be rebuilt before the pull request", flush=True)

    def test_refresh_gates_run_before_the_pull_request_is_opened(self):
        check_contract(self.workflows)  # the baseline must pass
        changed = deepcopy(self.workflows)
        steps = changed[REFRESH]["jobs"]["refresh"]["steps"]
        pull = next(step for step in steps
                    if "create-pull-request" in str(step.get("uses", "")))
        steps.remove(pull)
        steps.insert(0, pull)
        with self.assertRaisesRegex(AssertionError, "before the pull request is opened"):
            check_contract(changed)
        print("PROVED refresh gates must precede the pull request", flush=True)

    def test_refresh_candidate_validation_rejects_missing_and_bypassed_gates(self):
        check_contract(self.workflows)
        for marker in ("npm run lint:html", "node scripts/check-secrets.mjs",
                       "npm test --", "python3 site/tests/test_deploy_workflows.py"):
            path = self.step_path(REFRESH, "refresh", marker)
            self.prove_mutation(f"removed candidate gate {marker}", path, DELETE,
                                "candidate validation missing S1 gate")
            for key, value, message in (
                ("continue-on-error", True, "continue-on-error is forbidden"),
                ("if", "always()", "may only skip an unchanged tree"),
            ):
                self.prove_mutation(f"bypassed candidate gate {marker}",
                                    (*path, key), value, message)
        changed = deepcopy(self.workflows)
        steps = changed[REFRESH]["jobs"]["refresh"]["steps"]
        steps.insert(steps.index(find_step(changed[REFRESH]["jobs"]["refresh"],
                                          REBUILD_COMMAND, REFRESH)) + 1,
                     {"uses": "actions/checkout@v5"})
        with self.assertRaisesRegex(AssertionError, "candidate must not be replaced"):
            check_contract(changed)

    def test_scratch_workflow_without_candidate_validation_fails(self):
        changed = deepcopy(self.workflows)
        steps = changed[REFRESH]["jobs"]["refresh"]["steps"]
        steps.remove(next(step for step in steps if step.get("run") == "npm run lint:html"))
        with tempfile.TemporaryDirectory(prefix="refresh-contract-") as directory:
            scratch = Path(directory) / "refresh.yml"
            scratch.write_text(yaml.safe_dump(changed[REFRESH]))
            changed[REFRESH] = yaml.load(scratch.read_text(), Loader=WorkflowLoader)
            with self.assertRaisesRegex(AssertionError, "candidate validation missing S1 gate"):
                check_contract(changed)
        print("PROVED scratch workflow without HTML validation fails contract", flush=True)

    def test_corrupted_candidate_stops_before_pull_request(self):
        job = self.workflows[REFRESH]["jobs"]["refresh"]
        gate = find_step(job, "node scripts/check-secrets.mjs", REFRESH)
        with tempfile.TemporaryDirectory(prefix="refresh-candidate-") as directory:
            site = Path(directory) / "site"
            scripts = site / "scripts"
            scripts.mkdir(parents=True)
            shutil.copyfile(ROOT / "site/scripts/check-secrets.mjs",
                            scripts / "check-secrets.mjs")
            candidate = site / "data.js"
            candidate.write_text("const candidate = {};\n")
            clean = subprocess.run(["bash", "-e", "-c", gate["run"]], cwd=site,
                                   capture_output=True, text=True, timeout=15, check=False)
            self.assertEqual(clean.returncode, 0, clean.stderr)
            candidate.write_text('const token = "' + "gh" + "p_" + "A" * 36 + '";\n')
            result = subprocess.run(
                ["bash", "-e", "-c", gate["run"] + "\ntouch pull-request-created"],
                cwd=site, capture_output=True, text=True, timeout=15, check=False,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("Secret scan FAILED", result.stderr)
            self.assertIn("data.js:1", result.stderr)
            self.assertFalse((site / "pull-request-created").exists())
        print("PROVED corrupt candidate data.js fails tree scan, exit 1; PR sentinel absent",
              flush=True)

    def test_additional_jobs_do_not_overconstrain_the_contract(self):
        changed = deepcopy(self.workflows)
        changed["s2-site-deploy"]["jobs"]["extra"] = {"runs-on": "ubuntu-latest", "steps": []}
        changed["s2-site-deploy"]["jobs"]["verify"]["needs"] = ["deploy", "extra"]
        check_contract(changed)


class DeployTargetCliTests(unittest.TestCase):
    def run_target(self, *args):
        return subprocess.run(
            ["node", str(ROOT / "site/scripts/check-deploy-target.mjs"), *args],
            cwd=ROOT, text=True, capture_output=True, timeout=15, check=False,
        )

    def test_approved_targets_and_optional_final_slash_pass(self):
        for environment, url in (("staging", STAGING), ("production", PRODUCTION)):
            for value in (url.rstrip("/"), url.rstrip("/") + "/"):
                with self.subTest(environment=environment, url=value):
                    result = self.run_target(environment, value)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stderr, "")
                    self.assertEqual(result.stdout, f"Verified deployment target: {url.rstrip('/')}/\n")

    def test_empty_mismatched_and_unexpected_targets_fail_exactly_one(self):
        invalid = [
            ("staging", ""), ("production", ""), ("staging",),
            ("staging", PRODUCTION), ("production", STAGING),
            ("preview", STAGING), ("", STAGING),
            ("staging", "https://unexpected.invalid/"),
            ("staging", STAGING + "other-path"),
            ("staging", STAGING.replace("https:", "http:")),
            ("staging", STAGING + "?different=1"),
            ("staging", STAGING + "#fragment"),
            ("staging", STAGING + "/"),
            ("staging", " " + STAGING), ("staging", STAGING + " "),
        ]
        for args in invalid:
            with self.subTest(args=args):
                result = self.run_target(*args)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("Invalid deployment target: "), result.stderr)
                self.assertNotIn("Verified deployment target:", result.stderr)

    def test_rejected_url_does_not_echo_credentials(self):
        userinfo_parts = (
            "fixture-user-not-a-real-credential", "fixture-pass-not-a-real-credential",
        )
        credential_url = STAGING.replace("https://", f"https://{':'.join(userinfo_parts)}@")
        result = self.run_target("staging", credential_url)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith("Invalid deployment target: "))
        for part in userinfo_parts:
            self.assertNotIn(part, result.stdout + result.stderr)
        self.assertNotIn(credential_url, result.stdout + result.stderr)


class PromoteWorkflowGitTests(unittest.TestCase):
    """Git semantics the YAML contract cannot see.

    b1-site-promote-to-main.yml checks out `staging`, so `git fetch origin staging:staging`
    aborts with "refusing to fetch into branch ... checked out" and the promotion
    never reaches its pull request. That shipped and failed in CI. The contract
    tests parse structure, so only an assertion about the commands catches it.
    """

    @staticmethod
    def promote_job():
        workflow = yaml.load(
            (ROOT / ".github" / "workflows" / "b1-site-promote-to-main.yml").read_text(),
            Loader=WorkflowLoader,
        )
        return workflow, get_job(workflow, "promote", "b1-site-promote-to-main.yml")

    @classmethod
    def checked_out_ref(cls, job):
        for step in job["steps"]:
            if "checkout" in str(step.get("uses", "")):
                return str((step.get("with") or {}).get("ref", "")).strip()
        raise AssertionError("b1-site-promote-to-main.yml has no checkout step")

    @staticmethod
    def lines_starting(job, prefix):
        return [
            (step.get("name", "<unnamed>"), line.strip())
            for step in job["steps"]
            for line in str(step.get("run") or "").splitlines()
            if line.strip().startswith(prefix)
        ]

    def test_never_fetches_into_the_checked_out_branch(self):
        _, job = self.promote_job()
        branch = self.checked_out_ref(job)
        self.assertTrue(branch, "the checkout step must pin an explicit ref")
        commands = self.lines_starting(job, "git fetch")
        self.assertTrue(commands, "expected the promotion to fetch its base branch")
        for name, command in commands:
            for refspec in command.split():
                if ":" not in refspec or refspec.startswith("-"):
                    continue
                destination = refspec.rsplit(":", 1)[1]
                self.assertNotIn(
                    destination,
                    (branch, "refs/heads/" + branch),
                    "step %r fetches into the checked-out branch %r, which git refuses. "
                    "Fetch into refs/remotes/origin/* instead: %s" % (name, branch, command),
                )

    def test_revisions_are_remote_tracking_or_head(self):
        """A bare local branch name only resolves if something created that ref.

        The failing version compared main..staging after a fetch meant to create
        both local branches. With that fetch corrected, those names no longer
        resolve, so the comparisons must name origin/main and HEAD.
        """
        _, job = self.promote_job()
        branch = self.checked_out_ref(job)
        pattern = re.compile(r"\bgit (?:log|diff|rev-list|merge)\b[^\n]*")
        offenders = []
        for step in job["steps"]:
            for command in pattern.findall(str(step.get("run") or "")):
                bare = ("main.." + branch, branch + "..main")
                if any(token in command for token in bare) and "origin/" not in command:
                    offenders.append((step.get("name", "<unnamed>"), command.strip()))
        self.assertEqual(
            offenders,
            [],
            "these commands use bare branch names that do not exist locally; "
            "use origin/main and HEAD instead: %s" % (offenders,),
        )

    def test_pushes_head_to_an_explicit_ref_and_never_to_main(self):
        _, job = self.promote_job()
        branch = self.checked_out_ref(job)
        pushes = self.lines_starting(job, "git push")
        self.assertTrue(pushes, "expected the promotion to push the updated branch")
        for name, command in pushes:
            self.assertNotIn(
                "main",
                command,
                "step %r must never push to main; promotion goes through a pull "
                "request: %s" % (name, command),
            )
            self.assertIn(
                "HEAD:refs/heads/" + branch,
                command,
                "step %r should push HEAD to an explicit ref so it works when no "
                "local branch exists: %s" % (name, command),
            )


def load_workflow(name):
    return yaml.load(
        (ROOT / ".github" / "workflows" / f"{name}.yml").read_text(),
        Loader=WorkflowLoader,
    )


def promotion_required_check(promote):
    """The check name B1 refuses to promote without."""
    for job in promote.get("jobs", {}).values():
        for step in job.get("steps", []):
            found = re.search(r'required="([^"]+)"', step.get("run", "") or "")
            if found:
                return found.group(1)
    raise AssertionError("b1 no longer names a required check; the gate is gone")


def check_promotion_gate(promote, producers):
    """Whatever B1 demands on the staging head must actually run on staging pushes.

    This is the contract that broke. B1 read the check named below off the staging
    head and got `missing`, not because staging was bad but because the workflow
    producing that check triggered on `push: [main]` and on pull requests only. The
    pull request head carried it; the merge commit that becomes the staging head
    never did, so flow B refused every promotion.
    """
    required = promotion_required_check(promote)
    for name, workflow in producers.items():
        job_names = {
            job.get("name", key)
            for key, job in (workflow.get("jobs", {}) or {}).items()
        }
        if required not in job_names:
            continue
        branches = ((workflow.get("on", {}) or {}).get("push", {}) or {}).get(
            "branches", []
        )
        require(
            "staging" in branches,
            f"{name} produces the check b1 requires ({required!r}) but does not run "
            f"on pushes to staging, so the staging head can never carry it; "
            f"push branches are {branches}",
        )
        return name
    raise AssertionError(
        f"no inspected workflow produces the check b1 requires ({required!r}); "
        "the gate can only ever report 'missing'"
    )


class OpenHeartMermaidGateTests(unittest.TestCase):
    @staticmethod
    def check_gate(workflow, manifest, lock):
        job = get_job(workflow, "validate", "OpenHeart Mermaid")
        blocking(job, "OpenHeart Mermaid job")
        step = find_step(job, "node scripts/mermaid-check/check.mjs", "OpenHeart Mermaid")
        version = manifest.get("dependencies", {}).get("mermaid", "")
        require(re.fullmatch(r"\d+\.\d+\.\d+", version), "Mermaid version must be exact")
        require(step.get("name") == f"Parse every OpenHeart Mermaid export with mermaid {version}",
                "workflow must name the exact Mermaid version from the manifest")
        require(lock["packages"][""]["dependencies"]["mermaid"] == version
                and lock["packages"]["node_modules/mermaid"]["version"] == version,
                "Mermaid lockfile must match the exact manifest version")
        check_command(workflow, job, step, {( ".",
            "npm ci --prefix scripts/mermaid-check --ignore-scripts --no-audit --no-fund\n"
            "node scripts/mermaid-check/check.mjs",
        )}, "OpenHeart Mermaid command")

    def test_gate_and_exact_parser_pin(self):
        workflow = load_workflow("a0-skills-checks")
        manifest = json.loads((ROOT / "scripts/mermaid-check/package.json").read_text())
        lock = json.loads((ROOT / "scripts/mermaid-check/package-lock.json").read_text())
        self.check_gate(workflow, manifest, lock)
        steps = workflow["jobs"]["validate"]["steps"]
        index = next(i for i, step in enumerate(steps)
                     if "node scripts/mermaid-check/check.mjs" in step.get("run", ""))
        for defect, change, message in (
            ("removed gate", lambda s: s.pop(index), "must run .* exactly once"),
            ("conditional gate", lambda s: s[index].update({"if": "false"}), "conditional skips"),
            ("tolerated failure", lambda s: s[index].update({"continue-on-error": True}),
             "continue-on-error"),
            ("swallowed failure", lambda s: s[index].update(run=s[index]["run"] + " || true"),
             "without tolerated failure"),
            ("subset", lambda s: s[index].update(run=s[index]["run"] + " --check-dir subset"),
             "without tolerated failure"),
            ("floating workflow version", lambda s: s[index].update(
                name="Parse every OpenHeart Mermaid export with mermaid latest"), "exact Mermaid version"),
        ):
            changed = deepcopy(workflow)
            change(changed["jobs"]["validate"]["steps"])
            with self.subTest(defect=defect), self.assertRaisesRegex(AssertionError, message):
                self.check_gate(changed, manifest, lock)
        for version in ("latest", "^11.4.1", "~11.4.1", "11", "11.4", "*"):
            changed = deepcopy(manifest)
            changed["dependencies"]["mermaid"] = version
            with self.subTest(version=version), self.assertRaisesRegex(AssertionError, "must be exact"):
                self.check_gate(workflow, changed, lock)
        changed = deepcopy(lock)
        changed["packages"]["node_modules/mermaid"]["version"] = "11.4.2"
        with self.assertRaisesRegex(AssertionError, "lockfile must match"):
            self.check_gate(workflow, manifest, changed)
def check_promotion_credential(promote):
    job = get_job(promote, "promote", "b1-site-promote-to-main.yml")
    push = next(
        (step for step in job["steps"] if step.get("name") == "Update staging when it is behind main"),
        None,
    )
    if push is None:
        raise AssertionError("promotion must keep the staging synchronization step")
    push_run = str(push.get("run") or "")
    require(
        "git push origin HEAD:refs/heads/staging" in push_run,
        "promotion must keep the validated synchronization push to staging",
    )
    require(
        (push.get("env") or {}).get("PROMOTE_TOKEN") == "${{ secrets.PROMOTE_TOKEN }}",
        "the synchronization push must use the PROMOTE_TOKEN repository secret",
    )
    require(
        "github.token" not in str(push),
        "the synchronization push must not fall back to github.token",
    )

    pull_request = next(
        (step for step in job["steps"] if step.get("name") == "Open or update the promotion pull request"),
        None,
    )
    if pull_request is None:
        raise AssertionError("promotion must keep the pull request step")
    require(
        "github.token" not in str(pull_request),
        "the pull request must not fall back to github.token",
    )
    require(
        (pull_request.get("env") or {}).get("GH_TOKEN") == "${{ secrets.PROMOTE_TOKEN }}",
        "the pull request must use the PROMOTE_TOKEN repository secret",
    )
    workflow_text = str(promote)
    require("PROMOTE_TOKEN repository secret is required" in workflow_text,
            "missing PROMOTE_TOKEN must produce an operator error")
    require("contents: write" in workflow_text and "pull-requests: write" in workflow_text,
            "the operator error must name both required token scopes")


class PromotionGateReachabilityTests(unittest.TestCase):
    """Flow B is only usable if its gate can be satisfied by a healthy staging."""

    @classmethod
    def setUpClass(cls):
        cls.promote = load_workflow("b1-site-promote-to-main")
        cls.producers = {
            name: load_workflow(name)
            for name in ("a0-skills-checks", "a1-site-checks")
        }

    def test_required_check_runs_on_staging_pushes(self):
        producer = check_promotion_gate(self.promote, self.producers)
        self.assertEqual(producer, "a0-skills-checks")

    def test_gate_is_unreachable_without_the_staging_trigger(self):
        check_promotion_gate(self.promote, self.producers)  # baseline must pass
        broken = deepcopy(self.producers)
        broken["a0-skills-checks"]["on"]["push"]["branches"] = ["main"]
        with self.assertRaisesRegex(AssertionError, "does not run on pushes to staging"):
            check_promotion_gate(self.promote, broken)
        print("PROVED promotion gate unreachable without the staging trigger", flush=True)

    def test_gate_detects_a_check_nothing_produces(self):
        renamed = deepcopy(self.producers)
        jobs = renamed["a0-skills-checks"]["jobs"]
        jobs[next(iter(jobs))]["name"] = "something else entirely"
        with self.assertRaisesRegex(AssertionError, "no inspected workflow produces"):
            check_promotion_gate(self.promote, renamed)
        print("PROVED promotion gate detects an unproduced check", flush=True)

    def test_promotion_uses_the_repository_credential_for_both_operations(self):
        check_promotion_credential(self.promote)
        print("PROVED promotion push and pull request require PROMOTE_TOKEN", flush=True)

    def test_promotion_rejects_a_default_token_fallback(self):
        broken = deepcopy(self.promote)
        steps = broken["jobs"]["promote"]["steps"]
        pull_request = next(step for step in steps if step.get("name") == "Open or update the promotion pull request")
        pull_request["env"]["GH_TOKEN"] = "${{ secrets.PROMOTE_TOKEN || github.token }}"
        with self.assertRaisesRegex(AssertionError, "must not fall back to github.token"):
            check_promotion_credential(broken)
        print("PROVED promotion rejects the default token fallback", flush=True)

    def test_promotion_rejects_credential_on_only_one_operation(self):
        broken = deepcopy(self.promote)
        steps = broken["jobs"]["promote"]["steps"]
        push = next(step for step in steps if step.get("name") == "Update staging when it is behind main")
        del push["env"]["PROMOTE_TOKEN"]
        with self.assertRaisesRegex(AssertionError, "synchronization push must use"):
            check_promotion_credential(broken)
        print("PROVED both promotion operations require the credential", flush=True)

    def test_promotion_rejects_missing_sync_push(self):
        broken = deepcopy(self.promote)
        steps = broken["jobs"]["promote"]["steps"]
        push = next(step for step in steps if step.get("name") == "Update staging when it is behind main")
        push["run"] = "\n".join(
            line for line in push["run"].splitlines()
            if "git push origin HEAD:refs/heads/staging" not in line
        )
        with self.assertRaisesRegex(AssertionError, "validated synchronization push"):
            check_promotion_credential(broken)
        print("PROVED promotion keeps the validated synchronization push", flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
