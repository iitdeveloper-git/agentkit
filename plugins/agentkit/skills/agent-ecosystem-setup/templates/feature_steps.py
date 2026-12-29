# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Step order, result validation and job claims for the feature engine."""

from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path

from feature_config import Config, load_config
import feature_git as fg
import feature_records as records
import feature_state as fs
import feature_hq as hq

CLAIM_SECONDS = 120 * 60

# stage -> roles that each submit once; the stage ends when all enabled roles have.
STAGE_ROLES = {
    "intake": ("product-manager",),
    "research": ("market-analyst", "sales-marketing", "cto"),
    "decision": ("product-manager",),
    "design": ("architect", "security", "ui-ux-designer"),
    "plan": ("manager",),
    "docs": ("docs-writer", "sales-marketing"),
    "report": ("manager",),
}
NEXT_STAGE = {"intake": "research", "research": "decision", "decision": "design", "design": "plan", "plan": "build",
              "build": "docs", "docs": "report"}
VERDICTS = ("BUILD", "LATER", "REJECT", "NEEDS_INFO")
RISKS = ("Low", "Medium", "High")
REVIEW_VERDICTS = ("approved", "changes_requested")
TEST_VERDICTS = ("pass", "fail")


class Rejected(Exception):
    pass


def result_schema(stage: str, role: str) -> dict:
    """field -> short description of the accepted value."""
    if stage == "intake":
        return {"problem": "text", "user": "text", "metric": "text",
                "questions": "list of at most 3 questions for the CEO (may be empty)"}
    if stage == "research":
        return {"findings": "text; cite sources or mark [assumption]", "sources": "list of links (may be empty)"}
    if stage == "decision":
        return {"verdict": " | ".join(VERDICTS), "rice": "object with numbers r, i, c, e", "reason": "text",
                "alternative": "text; required for REJECT"}
    if stage == "design" and role == "architect":
        return {"spec_path": "path of the spec file inside the repository", "premortem": "text"}
    if stage == "plan":
        return {"tasks": "list of {title, risk: Low|Medium|High, depends_on: [index in this list], "
                         "acceptance: [text]}"}
    if stage in ("docs", "report"):
        return {"summary": "text: what you wrote or what the CEO needs to know"}
    return {"findings": "text"}


def _text(result: dict, key: str) -> str:
    value = result.get(key)
    if not isinstance(value, str) or not value.strip():
        raise Rejected(f"'{key}' must be non-empty text")
    return value.strip()


def _texts(result: dict, key: str, limit: int | None = None) -> list[str]:
    value = result.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise Rejected(f"'{key}' must be a list of non-empty texts")
    if limit is not None and len(value) > limit:
        raise Rejected(f"'{key}' allows at most {limit} items")
    return value


def validate(root: Path, stage: str, role: str, result: object) -> dict:
    if not isinstance(result, dict):
        raise Rejected("the result must be a JSON object")
    optional = ("alternative",) if stage == "decision" else ()
    missing = [k for k in result_schema(stage, role) if k not in result and k not in optional]
    if missing:
        raise Rejected(f"the result is missing: {', '.join(missing)}")
    if stage == "intake":
        for key in ("problem", "user", "metric"):
            _text(result, key)
        _texts(result, "questions", limit=3)
    elif stage == "research":
        _text(result, "findings")
        _texts(result, "sources")
    elif stage == "decision":
        if result["verdict"] not in VERDICTS:
            raise Rejected(f"'verdict' must be one of {', '.join(VERDICTS)}")
        rice = result["rice"]
        if not isinstance(rice, dict) or not all(isinstance(rice.get(k), (int, float)) for k in "rice"):
            raise Rejected("'rice' needs numbers r, i, c and e")
        _text(result, "reason")
        if result["verdict"] == "REJECT":
            _text(result, "alternative")
    elif stage == "design" and role == "architect":
        spec = (root / _text(result, "spec_path")).resolve()
        if not spec.is_relative_to(root) or not spec.is_file():
            raise Rejected("'spec_path' must be an existing file inside the repository")
        _text(result, "premortem")
    elif stage == "plan":
        _validate_tasks(result["tasks"])
    elif stage in ("docs", "report"):
        _text(result, "summary")
    else:
        _text(result, "findings")
    return result


def _validate_tasks(tasks: object) -> None:
    if not isinstance(tasks, list) or not tasks or not all(isinstance(t, dict) for t in tasks):
        raise Rejected("'tasks' must be a non-empty list of objects")
    for i, task in enumerate(tasks):
        _text(task, "title")
        if task.get("risk") not in RISKS:
            raise Rejected(f"task {i}: 'risk' must be one of {', '.join(RISKS)}")
        if not _texts(task, "acceptance"):
            raise Rejected(f"task {i}: needs at least one acceptance criterion")
        deps = task.get("depends_on")
        if not isinstance(deps, list) or not all(type(d) is int and 0 <= d < len(tasks) and d != i for d in deps):
            raise Rejected(f"task {i}: 'depends_on' must list indexes of other tasks")
    done: set[int] = set()
    while len(done) < len(tasks):
        ready = {i for i, t in enumerate(tasks) if i not in done and set(t["depends_on"]) <= done}
        if not ready:
            raise Rejected("the task dependencies form a cycle")
        done |= ready


def _create_tasks(root: Path, state: dict, tasks: list[dict]) -> None:
    first = records.next_task_number(root)
    ids = [f"TASK-{first + i:03d}" for i in range(len(tasks))]
    for tid, task in zip(ids, tasks):
        entry = {
            "title": " ".join(task["title"].split()), "risk": task["risk"], "acceptance": task["acceptance"],
            "depends_on": [ids[d] for d in task["depends_on"]],
            "stage": "build", "failures": 0, "commit": "", "verdicts": {}, "findings": [],
        }
        state["tasks"][tid] = entry
        records.write_task(root, tid, entry, state["id"])


def job_key(stage: str, role: str) -> str:
    return f"{stage}.{role}" if len(STAGE_ROLES[stage]) > 1 else stage


def stage_roles(cfg: Config, stage: str) -> list[str]:
    return [r for r in STAGE_ROLES[stage] if r in cfg.roles]


def advance(cfg: Config, state: dict) -> None:
    """Move to the next stage, passing over stages whose roles are all turned off."""
    stage = NEXT_STAGE.get(state["stage"])
    if not stage:
        state["status"] = "done"
        return
    state["stage"] = stage
    if stage in STAGE_ROLES and not stage_roles(cfg, stage):
        advance(cfg, state)


def make_job(root: Path, state: dict, job_id: str, step: str, role: str, schema: dict, context: dict) -> dict:
    ref = job_id.partition(":")[0]
    records.log(root, role, ref, "task_assigned", summary=f"{step} started")
    records.discuss(root, ref, role, f"started {step}")
    claim = uuid.uuid4().hex[:12]
    state["claims"][job_id] = {"claim": claim, "expires": time.time() + CLAIM_SECONDS}
    return {
        "id": job_id, "claim": claim, "step": step, "role": role, "result_schema": schema, "context": context,
        "reads": [f"docs/agent-ecosystem/roles/{role}.md", f"docs/agent-ecosystem/coaching/{role}.md"],
    }


def claimed(state: dict, job_id: str) -> bool:
    entry = state["claims"].get(job_id)
    return bool(entry) and entry["expires"] > time.time()


def check_claim(state: dict, job_id: str, claim: str) -> None:
    entry = state["claims"].get(job_id)
    if not entry or entry["claim"] != claim:
        raise Rejected(f"{job_id}: this claim is not current; ask for the job again with 'feature next'")


def spec_path(root: Path, state: dict) -> str:
    """Absolute: the spec is in the main checkout and is not on the task branch."""
    spec = state["results"].get("design.architect", {}).get("spec_path")
    return str(root / spec) if spec else ""


def build_jobs(root: Path, cfg: Config, state: dict, free_builders: int) -> list[dict]:
    jobs = []
    for tid, task in state["tasks"].items():
        job_id = f"{tid}:build"
        if free_builders <= len(jobs) or task["stage"] != "build" or claimed(state, job_id):
            continue
        if any(state["tasks"][d]["stage"] != "done" for d in task["depends_on"]):
            continue
        worktree = fg.ensure_worktree(root, tid, fg.integration_ref(root, cfg))
        records.move_task(root, tid, "in-progress")
        context = {"task": task, "feature": state["id"], "request": state["request"], "worktree": str(worktree),
                   "spec": spec_path(root, state)}
        jobs.append(make_job(root, state, job_id, "build", "builder", {}, context))
    return jobs


def review_roles(task: dict) -> dict[str, str]:
    """verdict name -> role."""
    roles = {"review": "reviewer"}
    if task["risk"] == "High":
        roles["security"] = "security"
    return roles


def check_jobs(root: Path, cfg: Config, state: dict) -> list[dict]:
    """Review and test jobs; they never wait for a free builder."""
    jobs = []
    for tid, task in state["tasks"].items():
        if task["stage"] == "review":
            wanted = {n: r for n, r in review_roles(task).items() if n not in task["verdicts"]}
        elif task["stage"] == "test":
            wanted = {"test": "tester"}
        else:
            continue
        for name, role in wanted.items():
            job_id = f"{tid}:{name}"
            if claimed(state, job_id):
                continue
            schema = ({"verdict": " | ".join(TEST_VERDICTS), "evidence": "what you tried and saw"} if name == "test"
                      else {"verdict": " | ".join(REVIEW_VERDICTS), "findings": "list; required for changes_requested",
                            "risk": "optional; only to raise the task's risk: " + " | ".join(RISKS)})
            context = {"task": task, "feature": state["id"], "commit": task["commit"],
                       "worktree": str(fg.worktree_path(root, tid)), "spec": spec_path(root, state),
                       "gate_files_changed": fg.gate_files(fg.worktree_path(root, tid), fg.integration_ref(root, cfg))}
            jobs.append(make_job(root, state, job_id, name, role, schema, context))
    return jobs


def feature_jobs(root: Path, cfg: Config, state: dict, free_builders: int) -> list[dict]:
    stage = state["stage"]
    if state["status"] != "running":
        return []
    if cfg.hq_required or hq.is_agent_state(state):
        hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
    if stage == "build":
        return check_jobs(root, cfg, state) + build_jobs(root, cfg, state, free_builders)
    if stage not in STAGE_ROLES:
        return []
    context = {k: state[k] for k in ("request", "questions", "answers", "results")}
    jobs = []
    for role in stage_roles(cfg, stage):
        key = job_key(stage, role)
        job_id = f"{state['id']}:{key}"
        if key in state["results"] or claimed(state, job_id):
            continue
        jobs.append(make_job(root, state, job_id, stage, role, result_schema(stage, role), context))
    return jobs


def ready_jobs(root: Path, resume: bool = False) -> list[dict]:
    """`resume` takes over jobs claimed by a session that is gone; their late submits are refused."""
    cfg = load_config(root)
    jobs: list[dict] = []
    for state in fs.all_features(root):
        for tid, task in state["tasks"].items():
            if state["status"] == "running" and task["stage"] == "merge":
                try_merge(root, cfg, tid)
    with fs.locked(root):
        states = fs.all_features(root)
        if resume:
            for state in states:
                if cfg.hq_required or hq.is_agent_state(state):
                    if state["status"] != "running":
                        continue
                    try:
                        hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
                    except fs.StateError as exc:
                        print(f"warning: {state['id']}: {exc}", file=sys.stderr)
                        continue
                state["claims"] = {}
                fs.save_feature(root, state)
        building = sum(1 for s in states for job_id in s["claims"] if job_id.endswith(":build") and claimed(s, job_id))
        for state in states:
            try:
                found = feature_jobs(root, cfg, state, cfg.max_builders - building)
            except (fs.StateError, OSError) as exc:  # one broken feature must not hide the others' jobs
                saved = fs.load_feature(root, state["id"])
                saved["note"] = f"could not start a job: {exc}"
                fs.save_feature(root, saved)
                print(f"warning: {state['id']}: {exc}", file=sys.stderr)
                continue
            if found:
                state["note"] = ""
                fs.save_feature(root, state)
                building += sum(1 for j in found if j["step"] == "build")
                jobs.extend(found)
    return jobs


def _apply(state: dict, cfg: Config, stage: str, role: str, result: dict) -> None:
    state["results"][job_key(stage, role)] = result
    if stage == "intake" and result["questions"]:
        state.update(status="waiting-ceo", questions=result["questions"], note="; ".join(result["questions"]))
        return
    if stage == "decision" and result["verdict"] != "BUILD":
        if result["verdict"] == "NEEDS_INFO":
            state.update(status="waiting-ceo", questions=[result["reason"]], note=result["reason"])
        else:
            note = f"{result['verdict']}: {result['reason']}"
            if result.get("alternative"):
                note += f" | instead: {result['alternative']}"
            state.update(status="ended", note=note)
        return
    if all(job_key(stage, r) in state["results"] for r in stage_roles(cfg, stage)):
        advance(cfg, state)


def find_task(root: Path, tid: str) -> dict:
    for state in fs.all_features(root):
        if tid in state["tasks"]:
            return state
    raise Rejected(f"unknown task {tid}")


def _current(root: Path, job_id: str, claim: str) -> tuple[dict, dict]:
    """The feature and task a task job belongs to, if the job is still current."""
    tid, _, name = job_id.partition(":")
    state = find_task(root, tid)
    task = state["tasks"][tid]
    wanted = {"build": "build", "review": "review", "security": "review", "test": "test"}.get(name)
    if state["status"] != "running" or wanted != task["stage"] or (name == "security" and task["risk"] != "High"):
        raise Rejected(f"{job_id} is not the current step of {tid}")
    check_claim(state, job_id, claim)
    if load_config(root).hq_required or hq.is_agent_state(state):
        hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
    return state, task


def _fail(root: Path, cfg: Config, state: dict, tid: str, findings: list[str]) -> None:
    """Send a task back to the builder, or stop the feature after too many tries."""
    task = state["tasks"][tid]
    task.update(stage="build", verdicts={}, findings=findings, failures=task["failures"] + 1)
    for job_id in [j for j in state["claims"] if j.startswith(f"{tid}:")]:
        del state["claims"][job_id]
    if task["failures"] >= cfg.max_retries:
        state.update(status="stopped", note=f"{tid} failed {task['failures']} times: {findings[0][:300]}")
        records.move_task(root, tid, "waiting-owner")
    else:
        records.move_task(root, tid, "in-progress")


def submit_build(root: Path, cfg: Config, job_id: str, claim: str) -> None:
    tid = job_id.partition(":")[0]
    with fs.locked(root):
        _, task = _current(root, job_id, claim)
        previous = task["commit"]
    worktree = fg.worktree_path(root, tid)
    leftover = fg.dirty(worktree)
    if leftover:
        raise Rejected(f"commit or ignore these files in {worktree} first:\n{leftover}")
    if fg.head(worktree) == previous or not fg.commits_ahead(worktree, fg.integration_ref(root, cfg)):
        raise Rejected(f"{tid} has no new commit in {worktree}")
    gate = fg.run_gate(worktree, cfg)  # outside the lock: it can take minutes
    with fs.locked(root):
        state, task = _current(root, job_id, claim)
        if gate.ok:
            task.update(stage="review", commit=gate.commit, tested=gate.tested, verdicts={}, gate=gate.output)
            del state["claims"][job_id]
            records.move_task(root, tid, "review")
        else:
            _fail(root, cfg, state, tid, [gate.output])
        fs.save_feature(root, state)
    records.log(root, "builder", tid, "test_run", "pass" if gate.ok else "fail", "gate run by the engine")
    records.discuss(root, tid, "builder", f"gate {'passed' if gate.ok else 'failed'} at {gate.commit[:9]}")
    if not gate.ok:
        raise Rejected(f"the gate failed:\n{gate.output}")


def submit_check(root: Path, cfg: Config, job_id: str, claim: str, result: object) -> None:
    tid, _, name = job_id.partition(":")
    if not isinstance(result, dict):
        raise Rejected("the result must be a JSON object")
    allowed = TEST_VERDICTS if name == "test" else REVIEW_VERDICTS
    if result.get("verdict") not in allowed:
        raise Rejected(f"'verdict' must be one of {', '.join(allowed)}")
    passed = result["verdict"] in ("approved", "pass")
    notes = [_text(result, "evidence")] if name == "test" else _texts(result, "findings")
    if not passed and not notes:
        raise Rejected("a refusal needs at least one finding")
    role = {"review": "reviewer", "security": "security", "test": "tester"}[name]
    risk = result.get("risk") if name != "test" else None
    if risk is not None and risk not in RISKS:
        raise Rejected(f"'risk' must be one of {', '.join(RISKS)}")
    with fs.locked(root):
        state, task = _current(root, job_id, claim)
        worktree = fg.worktree_path(root, tid)
        if fg.head(worktree) != task["commit"] or fg.dirty(worktree, untracked=False):
            task.update(stage="build", verdicts={})
            for stale in [j for j in state["claims"] if j.startswith(f"{tid}:")]:
                del state["claims"][stale]
            records.move_task(root, tid, "in-progress")
            fs.save_feature(root, state)
            raise Rejected(f"{tid} changed after the gate ran; earlier verdicts are cancelled, build again")
        del state["claims"][job_id]
        if risk and RISKS.index(risk) > RISKS.index(task["risk"]):
            task["risk"] = risk  # never lowered
        if not passed:
            _fail(root, cfg, state, tid, notes)
        else:
            task["verdicts"][name] = {"commit": task["commit"], "notes": notes}
            if name == "test":
                task["stage"] = "merge"
            elif set(review_roles(task)) <= set(task["verdicts"]):
                task["stage"] = "test"
        fs.save_feature(root, state)
    event = "test_run" if name == "test" else "review_verdict"
    records.log(root, role, tid, event, result["verdict"], "; ".join(notes) or result["verdict"])
    records.discuss(root, tid, role, f"{result['verdict']} at {task['commit'][:9]}: {'; '.join(notes)}")
    if task["stage"] == "merge":
        try_merge(root, cfg, tid)


def _merge_step(root: Path, cfg: Config, state: dict, tid: str) -> None:
    """One attempt to merge a task that passed gate, review and test. Updates `state`."""
    task = state["tasks"][tid]
    worktree = fg.worktree_path(root, tid)
    if fg.head(worktree) != task["commit"] or fg.dirty(worktree, untracked=False):
        task.update(stage="build", verdicts={})
        records.move_task(root, tid, "in-progress")
        return
    if fg.uses_pull_requests(cfg):
        fg.git(root, "fetch", "origin", cfg.integration_branch)
    base = fg.integration_ref(root, cfg)
    if not fg.is_ancestor(worktree, base, "HEAD"):
        conflict = fg.merge_base_into_task(worktree, base)
        gate = None if conflict else fg.run_gate(worktree, cfg)
        if conflict or not gate.ok:
            _fail(root, cfg, state, tid, [conflict or gate.output])
        else:
            task.update(stage="review", commit=gate.commit, verdicts={}, gate=gate.output)
            records.move_task(root, tid, "review")
            records.discuss(root, tid, "manager", f"{base} moved; review and test again")
        return
    approved = task.get("approved") == task["commit"]
    if not approved and not fg.may_auto_merge(cfg, task["risk"], fg.changed_files(worktree, base)):
        task.update(stage="waiting-owner", note=f"owner approval needed: run 'feature approve {tid}'")
        records.move_task(root, tid, "waiting-owner")
        return
    branch = f"task/{tid}"
    if fg.uses_pull_requests(cfg):
        outcome = fg.merge_pull_request(worktree, branch, task["commit"], cfg.integration_branch,
                                        f"{tid}: {task['title']}")
        if outcome == "failed":
            _fail(root, cfg, state, tid, ["the pull request checks failed"])
            return
    else:
        fg.merge_local(root, branch, task["commit"], cfg.integration_branch)
    task.update(stage="done", note="")
    records.move_task(root, tid, "done")
    records.log(root, "manager", tid, "merged", summary=f"merged into {cfg.integration_branch}")
    records.discuss(root, tid, "manager", f"merged {task['commit'][:9]} into {cfg.integration_branch}")


def try_merge(root: Path, cfg: Config, tid: str) -> None:
    """Merges run one at a time. A blocked merge leaves a note and is retried by `next`."""
    with fs.locked(root, "merge", wait=3 * fg.GATE_TIMEOUT):
        state = find_task(root, tid)
        task = state["tasks"][tid]
        if state["status"] != "running" or task["stage"] != "merge":
            return
        try:
            if cfg.hq_required or hq.is_agent_state(state):
                hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
                # Existing Console registration verifies task eligibility, not founder approval
                # of this particular tested commit. Never infer publication approval from a
                # terminal prompt or auto-merge level. A founder-reviewed merge/reconciliation
                # path may be enabled only with a separate authoritative approval contract.
                task.update(stage="waiting-owner", note="HQ mode: tested change awaits founder review; engine merge disabled")
                records.move_task(root, tid, "waiting-owner")
            else:
                _merge_step(root, cfg, state, tid)
        except (fg.MergeBlocked, fs.StateError) as exc:
            task["note"] = str(exc)
        with fs.locked(root):
            latest = fs.load_feature(root, state["id"])
            latest["tasks"][tid] = state["tasks"][tid]
            latest["claims"] = {j: c for j, c in latest["claims"].items() if not j.startswith(f"{tid}:")}
            if state["status"] != "running":
                latest.update(status=state["status"], note=state["note"])
            if all(t["stage"] == "done" for t in latest["tasks"].values()) and latest["stage"] == "build":
                advance(cfg, latest)
            fs.save_feature(root, latest)


def approve(root: Path, tid: str) -> None:
    """Owner approval of one commit. The CLI only allows this from a terminal."""
    cfg = load_config(root)
    if cfg.hq_required:
        raise Rejected("HQ mode cannot treat a terminal owner command as a verified founder approval; engine merge disabled")
    with fs.locked(root):
        state = find_task(root, tid)
        if hq.is_agent_state(state):
            raise Rejected("HQ agent mode requires verified founder approval; engine merge disabled")
        task = state["tasks"][tid]
        if state["status"] != "running" or task["stage"] != "waiting-owner":
            raise Rejected(f"{tid} is not waiting for approval")
        task.update(stage="merge", approved=task["commit"], note="")
        fs.save_feature(root, state)
    records.log(root, "owner", tid, "approved", summary="owner approved the merge")
    records.discuss(root, tid, "owner", f"approved {task['commit'][:9]}")
    try_merge(root, cfg, tid)


def retry(root: Path, tid: str) -> None:
    """Owner: give a task that used up its tries another round. The CLI only allows this from a terminal."""
    with fs.locked(root):
        state = find_task(root, tid)
        if load_config(root).hq_required or hq.is_agent_state(state):
            hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
        if state["status"] != "stopped":
            raise Rejected(f"{tid} belongs to a feature that is not stopped")
        task = state["tasks"][tid]
        task.update(stage="build", failures=0, verdicts={})
        state.update(status="running", note="", claims={})
        records.move_task(root, tid, "in-progress")
        fs.save_feature(root, state)
    records.discuss(root, tid, "owner", "asked for another try")


def submit(root: Path, job_id: str, claim: str, result: object) -> None:
    cfg = load_config(root)
    if job_id.startswith("TASK-"):
        if job_id.endswith(":build"):
            submit_build(root, cfg, job_id, claim)
        else:
            submit_check(root, cfg, job_id, claim, result)
        return
    fid, _, key = job_id.partition(":")
    stage, _, role = key.partition(".")
    with fs.locked(root):
        state = fs.load_feature(root, fid)
        if state["status"] != "running" or stage != state["stage"] or stage not in STAGE_ROLES:
            raise Rejected(f"{job_id} is not the current step of {fid}")
        role = role or STAGE_ROLES[stage][0]
        if role not in stage_roles(cfg, stage) or job_key(stage, role) != key:
            raise Rejected(f"{job_id} is not a job of this project")
        check_claim(state, job_id, claim)
        if cfg.hq_required or hq.is_agent_state(state):
            hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
        checked = validate(root, stage, role, result)
        if stage == "plan":
            _create_tasks(root, state, checked["tasks"])
        _apply(state, cfg, stage, role, checked)
        del state["claims"][job_id]
        fs.save_feature(root, state)
        summary = str(checked.get("verdict") or checked.get("findings") or checked.get("summary")
                      or f"{stage} submitted")
        if stage == "decision":
            records.write_brief(root, state)
        if stage == "report":
            records.write_report(root, state, checked["summary"])
        records.log(root, role, fid, "job_submitted", summary=summary)
        records.discuss(root, fid, role, f"{stage}: {summary}")


def answer(root: Path, fid: str, text: str) -> None:
    load_config(root)
    with fs.locked(root):
        state = fs.load_feature(root, fid)
        if load_config(root).hq_required or hq.is_agent_state(state):
            hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
        if state["status"] != "waiting-ceo":
            raise Rejected(f"{fid} is not waiting for an answer")
        state["answers"].append(text)
        state.update(status="running", note="")
        if state["stage"] == "intake":
            advance(load_config(root), state)
        else:
            state["results"].pop("decision", None)
        fs.save_feature(root, state)


def override(root: Path, fid: str, reason: str) -> None:
    """CEO overrules a PM verdict. The CLI only allows this from a terminal."""
    with fs.locked(root):
        state = fs.load_feature(root, fid)
        if load_config(root).hq_required or hq.is_agent_state(state):
            hq.verify_state(state, root, agent_mode=load_config(root).hq_registration_mode == "agent")
        verdict = state["results"].get("decision", {}).get("verdict")
        if state["stage"] != "decision" or verdict in (None, "BUILD"):
            raise Rejected(f"{fid} has no refusal to overrule")
        state.update(status="running", stage="design", note="")
        fs.save_feature(root, state)
    decisions = root / "docs" / "agent-ecosystem" / "decisions.md"
    decisions.parent.mkdir(parents=True, exist_ok=True)
    with decisions.open("a", encoding="utf-8") as fh:
        fh.write(f"\n## {fs.now()[:10]} {fid}: CEO override of {verdict} to BUILD\n\n- Reason: {reason}\n")
