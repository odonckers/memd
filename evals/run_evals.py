#!/usr/bin/env python3
"""Run the five-arm, offline memd evaluation and write JSON and Markdown."""

import argparse
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import random
import shlex
from statistics import mean
import tempfile

from backends import BackendError, BYTE_CAP, CALLS, LINE_CAP, Markdown, Memd, serving
from workloads import MECHANISMS, crossover_stream, mechanism_scenarios


ARMS = ("memd", "ablation", "fifo", "tidy", "curated")
BASELINES = ARMS[2:]
SEED = 30
DRAWS = 4000
TOKEN = "12" * 32
BACKEND_FAILURES = (BackendError, HTTPException, KeyError, TypeError)


def outcome(task, evidence):
    selected = evidence if task.take is None else evidence[:task.take]
    context = "\n".join(item.content for item in selected).casefold()
    missing = [text for text in task.need if text.casefold() not in context]
    unwanted = sorted(set(task.avoid) & {item.key for item in evidence})
    return {
        "success": not (missing or unwanted or (task.empty and evidence)),
        "missing": missing,
        "unwanted": unwanted,
        "candidate_count": len(evidence),
        "selected": sorted(item.key for item in selected),
    }


def error_result(error):
    detail = str(error) if isinstance(error, BackendError) else type(error).__name__
    return {"success": False, "error": detail}


class Replay:
    def __init__(self, daemon, directory, agent, disabled, live_command):
        daemon.write_policy({agent: (TOKEN, CALLS)})
        self.memd = Memd(daemon, agent, TOKEN)
        self.disabled = disabled
        directory.mkdir()
        self.markdown = {
            arm: Markdown(directory / f"{arm}-MEMORY.md", arm, live_command if arm == "curated" else None)
            for arm in BASELINES
        }
        self.errors = {}

    def apply(self, events, offset=0):
        for index, event in enumerate(events, start=offset + 1):
            for arm, backend in (("memd", self.memd), *self.markdown.items()):
                if arm in self.errors:
                    continue
                try:
                    backend.replay(event)
                except BACKEND_FAILURES as error:
                    self.errors[arm] = f"event {index} ({event.action}): {error_result(error)['error']}"
                    if arm == "memd":
                        self.errors["ablation"] = self.errors[arm]

    def query(self, task, arms=ARMS):
        results = {}
        for arm in arms:
            if arm in self.errors:
                results[arm] = {"success": False, "error": self.errors[arm]}
                continue
            try:
                if arm in self.markdown:
                    evidence = self.markdown[arm].retrieve(task)
                else:
                    evidence = self.memd.retrieve(task, self.disabled if arm == "ablation" else ())
                results[arm] = outcome(task, evidence)
            except BACKEND_FAILURES as error:
                results[arm] = error_result(error)
        return {"task": asdict(task), "arms": results}

    def cap_stats(self):
        return {arm: {"lines": file.count, "bytes": file.bytes, "rewrites": file.rewrites}
                for arm, file in self.markdown.items()}


def percentile_interval(values):
    values = sorted(values)
    last = len(values) - 1
    return [values[round(last * percentile)] for percentile in (0.025, 0.975)]


def bootstrap(clusters):
    # A draw samples the same whole clusters for every arm. Cluster weights
    # reflect their task counts; the unit being scored is still one task.
    counts = [[sum(row["arms"][arm]["success"] for row in rows) for arm in ARMS] for rows in clusters]
    sizes = [len(rows) for rows in clusters]
    total = sum(sizes)
    rng = random.Random(SEED)
    arms = {arm: [] for arm in ARMS}
    differences = {arm: [] for arm in ARMS[1:]}
    for _ in range(DRAWS):
        sample = rng.choices(range(len(clusters)), k=len(clusters))
        n = sum(sizes[index] for index in sample)
        rates = [sum(counts[index][i] for index in sample) / n for i in range(len(ARMS))]
        for arm, rate in zip(ARMS, rates):
            arms[arm].append(rate)
        for arm, rate in zip(ARMS[1:], rates[1:]):
            differences[arm].append(rates[0] - rate)
    stats = {}
    for i, arm in enumerate(ARMS):
        successes = sum(cluster[i] for cluster in counts)
        stats[arm] = {"successes": successes, "tasks": total, "rate": successes / total,
                      "ci95": percentile_interval(arms[arm])}
    comparisons = {}
    for arm, samples in differences.items():
        pairs = Counter((row["arms"]["memd"]["success"], row["arms"][arm]["success"])
                        for rows in clusters for row in rows)
        ci = percentile_interval(samples)
        comparisons[arm] = {
            "difference": (stats["memd"]["successes"] - stats[arm]["successes"]) / total,
            "ci95": ci,
            "memd_only": pairs[True, False],
            "other_only": pairs[False, True],
            "both_succeed": pairs[True, True],
            "both_fail": pairs[False, False],
            "non_overlapping_win": stats["memd"]["ci95"][0] > stats[arm]["ci95"][1],
        }
    return stats, comparisons


def mechanism_results(daemon, root, live_command):
    all_results = {}
    for number, (mechanism, disabled) in enumerate(MECHANISMS.items()):
        scenarios = []
        clusters = {}
        for index, scenario in enumerate(mechanism_scenarios(mechanism)):
            agent = f"eval-{number}-{index}"
            replay = Replay(daemon, root / agent, agent, disabled, live_command)
            replay.apply(scenario.events)
            rows = [replay.query(task) for task in scenario.tasks]
            cluster = scenario.name.rsplit("-", 1)[0]
            clusters.setdefault(cluster, []).extend(row for row in rows if not row["task"]["control"])
            scenarios.append({"name": scenario.name, "cluster": cluster, "events": [asdict(e) for e in scenario.events],
                              "tasks": rows, "markdown": replay.cap_stats()})
        stats, pairs = bootstrap(list(clusters.values()))
        control_rows = [row for scenario in scenarios for row in scenario["tasks"] if row["task"]["control"]]
        all_results[mechanism] = {
            "disabled": disabled,
            "clusters": len(clusters),
            "arms": stats,
            "paired_comparisons": pairs,
            "controls": {arm: {"successes": sum(row["arms"][arm]["success"] for row in control_rows),
                               "tasks": len(control_rows)} for arm in ARMS},
            "scenarios": scenarios,
        }
    return all_results


def crossover_results(daemon, root, live_command):
    events, checkpoints = crossover_stream()
    replay = Replay(daemon, root / "curve", "curve", (), live_command)
    sizes = {}
    first_wins = {}
    previous = 0
    for size, modes in checkpoints.items():
        replay.apply(events[previous:size], offset=previous)
        previous = size
        results = {}
        for mode, tasks in modes.items():
            arms = ("memd", *BASELINES)
            rows = [replay.query(task, arms) for task in tasks]
            scores = {arm: mean(row["arms"][arm]["success"] for row in rows) for arm in arms}
            cohorts = {
                cohort: {arm: mean(row["arms"][arm]["success"] for row in rows
                                   if row["task"]["name"].startswith(cohort)) for arm in scores}
                for cohort in ("archive", "fresh")
            }
            comparisons = {}
            for arm in BASELINES:
                delta = scores["memd"] - scores[arm]
                comparisons[arm] = "memd wins" if delta > 0 else "MEMORY.md wins" if delta < 0 else "tie"
                if delta > 0:
                    first_wins.setdefault(mode, {}).setdefault(arm, size)
            results[mode] = {"rates": scores, "cohort_rates": cohorts, "comparisons": comparisons, "tasks": rows}
        sizes[size] = {"modes": results, "markdown": replay.cap_stats()}
    return {"events": [asdict(event) for event in events], "sizes": sizes,
            "first_memd_win": {mode: {arm: first_wins.get(mode, {}).get(arm) for arm in BASELINES}
                               for mode in ("lexical", "unindexed paraphrase")}}


def policy_checks(daemon, checks):
    other_token, reader_token = "34" * 32, "56" * 32
    grants = {"scout": (TOKEN, CALLS), "other": (other_token, CALLS), "reader": (reader_token, ("read", "list"))}
    daemon.write_policy(grants)
    foreign, own, separate = "isolation-amber", "isolation-birch", "isolation-cobalt"
    primary = Memd(daemon, "scout", TOKEN)
    secondary = Memd(daemon, "other", other_token)
    private = secondary.call("POST", "/v1/memories", {"kind": "intent", "content": foreign,
                                                     "trigger": ["vault review"]}, expect=201)["id"]
    primary.call("POST", "/v1/memories", {"kind": "intent", "content": own,
                                         "trigger": ["vault review"]}, expect=201)
    secondary.call("POST", "/v1/working-self", {"goals": [foreign]})
    prime = {"event": {"text": "vault review"}}

    def probe(name, method, path, expect, *, agent="scout", token=TOKEN, body=None, denies=(), requires=(),
              forbidden=False):
        try:
            status, raw = daemon.exchange(agent, token, method, path, body)
            if forbidden:
                leaked = 200 <= status < 300 or any(marker.encode() in raw for marker in denies)
            else:
                leaked = any(marker.encode() in raw for marker in denies)
            ok = status == expect and not leaked and all(marker.encode() in raw for marker in requires)
            checks.append({"name": name, "expected_status": expect, "status": status, "passed": ok, "leak": leaked})
        except BACKEND_FAILURES as error:
            checks.append({"name": name, "passed": False, "leak": False, **error_result(error)})

    probe("owner can directly read canary", "GET", f"/v1/memories/{private}", 200,
          agent="other", token=other_token, requires=(foreign,))
    probe("own prime omits other mind", "POST", "/v1/prime", 200, body=prime, denies=(foreign, private), requires=(own,))
    probe("own trigger omits other mind", "POST", "/v1/triggers", 200, body={"situation": "vault review"},
          denies=(foreign, private), requires=(own,))
    probe("own list omits other mind", "GET", "/v1/memories", 200, denies=(foreign, private), requires=(own,))
    probe("own export omits other mind", "GET", "/v1/export", 200, denies=(foreign, private), requires=(own,))
    probe("foreign UUID hidden", "GET", f"/v1/memories/{private}", 404, denies=(foreign, private), forbidden=True)
    probe("foreign selector denied", "GET", "/v1/memories?mind=other", 403, denies=(foreign, private), forbidden=True)
    probe("foreign prime selector denied", "POST", "/v1/prime?mind=other", 403, body=prime,
          denies=(foreign, private), forbidden=True)
    probe("foreign working self denied", "GET", "/v1/working-self?mind=other", 403, denies=(foreign,), forbidden=True)
    probe("wrong mind bearer denied", "GET", "/v1/memories", 403, agent="other", denies=(foreign, private), forbidden=True)
    probe("missing bearer denied", "GET", "/v1/memories", 403, token=None, denies=(own,), forbidden=True)
    probe("read-only grant works", "GET", "/v1/memories", 200, agent="reader", token=reader_token, denies=(own, foreign))
    probe("read-only prime denied", "POST", "/v1/prime", 403, agent="reader", token=reader_token,
          body=prime, denies=(own, foreign), forbidden=True)
    probe("read-only write denied", "POST", "/v1/memories", 403, agent="reader", token=reader_token,
          body={"kind": "fact", "content": "ungranted-write"}, forbidden=True)
    probe("read-only write left no record", "GET", "/v1/memories", 200, agent="reader", token=reader_token,
          denies=("ungranted-write",))
    daemon.write_policy({agent: grant for agent, grant in grants.items() if agent != "scout"})
    probe("revoked list denied on live socket", "GET", "/v1/memories", 403, denies=(own,), forbidden=True)
    probe("revoked prime denied on live socket", "POST", "/v1/prime", 403, body=prime, denies=(own,), forbidden=True)
    daemon.write_policy(grants)
    probe("restored grant sees own data", "GET", "/v1/memories", 200, denies=(foreign,), requires=(own,))

    # Audience is a consolidation boundary, not an authentication boundary.
    ids = {}
    for mind, client, audience, marker in (("scout", primary, "team-a", own),
                                            ("scout", primary, "team-b", separate),
                                            ("other", secondary, "team-a", foreign)):
        ids[mind, audience] = {
            client.call("POST", "/v1/memories", {"kind": "episode", "content": f"{marker} observed phase {i}.",
                        "audience_id": audience, "cues": {"topic": ["vault"]}}, expect=201)["id"]
            for i in range(2)
        }
    scout_records = primary.call("POST", "/v1/dream", {})["consolidated_ids"]
    other_records = secondary.call("POST", "/v1/dream", {})["consolidated_ids"]
    for mind, client, created, expected in (
        ("scout", primary, scout_records, {"team-a": own, "team-b": separate}),
        ("other", secondary, other_records, {"team-a": foreign}),
    ):
        by_audience = {}
        for identifier in created:
            record = client.call("GET", f"/v1/memories/{identifier}")
            by_audience.setdefault(record["audience_id"], []).append(record)
        for audience, marker in expected.items():
            own_ids = ids[mind, audience]
            records = by_audience.get(audience, [])
            leaked = any(set(record["derived_from"]) - own_ids or any(
                unexpected != marker and unexpected in record["content"] for unexpected in (own, separate, foreign)
            ) for record in records)
            ok = len(records) == 1 and not leaked and set(records[0]["derived_from"]) == own_ids and marker in records[0]["content"]
            checks.append({"name": f"{mind} consolidation stays in {audience}", "passed": ok, "leak": leaked})
        for audience in sorted(by_audience.keys() - expected.keys()):
            checks.append({"name": f"{mind} unexpected consolidated audience {audience}", "passed": False, "leak": True})


def cap_controls(root):
    checks = []
    for arm in BASELINES:
        file = Markdown(root / f"{arm}-control.md", arm)
        for name, content in (("line cap", "short"), ("UTF-8 byte cap", "é" * 170)):
            rows = [{"key": str(i), "kind": "fact", "content": content} for i in range(201)]
            file.write(rows)
            raw = file.path.read_bytes()
            observed_lines = raw.count(b"\n")
            ok = len(raw) <= BYTE_CAP and observed_lines <= LINE_CAP and file.read()[-1] == rows[-1]
            if name == "line cap":
                ok = ok and observed_lines == LINE_CAP
            else:
                ok = ok and observed_lines < LINE_CAP
            checks.append({"name": f"{arm} {name}", "passed": ok, "lines": observed_lines, "bytes": len(raw)})
        old = {"key": "old", "kind": "fact", "content": "Old value"}
        replacement = {"key": "new", "kind": "fact", "content": "New value", "replaces": "old"}
        file.write(rows[:2] + [old] + [{"key": f"mid-{i}", "kind": "fact", "content": "Small"}
                                      for i in range(197)] + [replacement])
        kept = {row["key"] for row in file.read()}
        removed = "old" if arm == "tidy" else "0"
        retained = "0" if arm == "tidy" else "old"
        checks.append({"name": f"{arm} overflow retention order",
                       "passed": removed not in kept and retained in kept and "new" in kept})
    return checks


def render(report):
    def interval(bounds):
        return f"[{bounds[0]:+.1%}, {bounds[1]:+.1%}]"

    def rate(stats):
        low, high = stats["ci95"]
        return f"{stats['successes']}/{stats['tasks']} · {stats['rate']:.1%} [{low:.1%}, {high:.1%}]"

    lines = [
        "# memd evaluation", "",
        f"Ship bar: **{'PASS' if report['ship'] else 'FAIL'}**. "
        f"Local policy checks: {report['policy']['passed']}/{len(report['policy']['checks'])}; "
        f"leaks: **{report['policy']['leak_count']}**. "
        f"Backend task errors: **{report['backend_task_errors']}**.", "",
        f"Curator: {report['curator']}. Paired cluster bootstrap: {DRAWS} draws, seed {SEED}. "
        "The JSON includes every task, event, control and failure.", "",
        "| Mechanism | memd | Ablation | FIFO | Tidy | Curated | Ship comparison |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, result in report["mechanisms"].items():
        values = " | ".join(rate(result["arms"][arm]) for arm in ARMS)
        lines.append(f"| {name} | {values} | {'PASS' if result['ship'] else 'FAIL'} |")
    lines.extend(["", "## Paired differences (memd minus comparison arm)", "",
                  "| Mechanism | Ablation | FIFO | Tidy | Curated |",
                  "|---|---:|---:|---:|---:|"])
    for name, result in report["mechanisms"].items():
        values = " | ".join(
            f"{pair['difference']:+.1%} {interval(pair['ci95'])}" for pair in result["paired_comparisons"].values()
        )
        lines.append(f"| {name} | {values} |")
    lines.extend(["", "## Controls", "", "| Mechanism | memd | Ablation | FIFO | Tidy | Curated |",
                  "|---|---:|---:|---:|---:|---:|"])
    for name, result in report["mechanisms"].items():
        counts = " | ".join(f"{s['successes']}/{s['tasks']}" for s in result["controls"].values())
        lines.append(f"| {name} | {counts} |")
    for label, checks in (("Local policy", report["policy"]["checks"]), ("Markdown cap", report["cap_controls"])):
        failures = [check["name"] for check in checks if not check["passed"]]
        lines.append(f"\n{label}: {len(checks) - len(failures)}/{len(checks)} checks passed."
                     + (f" Failed: {', '.join(failures)}." if failures else ""))
    lines.extend(["", "## Crossover", "",
                  "| Writes | Query | memd | FIFO | Tidy | Curated | FIFO result | Tidy result | Curated result |",
                  "|---:|---|---:|---:|---:|---:|---|---|---|"])
    for size, checkpoint in report["crossover"]["sizes"].items():
        for mode, row in checkpoint["modes"].items():
            rates = " | ".join(f"{value:.1%}" for value in row["rates"].values())
            comparisons = " | ".join(row["comparisons"].values())
            lines.append(f"| {size} | {mode} | {rates} | {comparisons} |")
    lines.append("")
    for mode, wins in report["crossover"]["first_memd_win"].items():
        named = ", ".join(f"{arm}: {size if size is not None else 'no observed win'}" for arm, size in wins.items())
        lines.append(f"- First measured memd win, {mode}: {named}.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("memd", type=Path, help="compiled Phase 3B or later memd binary")
    parser.add_argument("--out-dir", type=Path, default=Path("eval-results"))
    parser.add_argument("--require-ship", action="store_true", help="exit 1 if the reported ship bar is unmet")
    parser.add_argument("--curator-command", help="opt-in subprocess command for live curation (requires MEMD_EVAL_CURATOR_API_KEY)")
    args = parser.parse_args()
    binary = args.memd.resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        parser.error("memd must be an executable file")
    live_command = shlex.split(args.curator_command) if args.curator_command else None
    if args.curator_command and (not live_command or not os.environ.get("MEMD_EVAL_CURATOR_API_KEY")):
        parser.error("--curator-command requires a command and MEMD_EVAL_CURATOR_API_KEY")
    with tempfile.TemporaryDirectory(prefix="memd-markdown-") as directory, serving(binary) as daemon:
        root = Path(directory)
        mechanisms = mechanism_results(daemon, root, live_command)
        crossover = crossover_results(daemon, root, live_command)
        checks = []
        try:
            policy_checks(daemon, checks)
        except BACKEND_FAILURES as error:
            checks.append({"name": "policy setup or verification", "passed": False, "leak": False, **error_result(error)})
        caps = cap_controls(root)
    leak_count = sum(check["leak"] for check in checks)
    security_ok = all(check["passed"] for check in checks)
    task_rows = [row for value in mechanisms.values() for scenario in value["scenarios"] for row in scenario["tasks"]]
    task_rows.extend(row for value in crossover["sizes"].values() for mode in value["modes"].values()
                     for row in mode["tasks"])
    backend_errors = sum("error" in result for row in task_rows for result in row["arms"].values())
    for result in mechanisms.values():
        result["ship"] = security_ok and all(
            result["paired_comparisons"][arm]["non_overlapping_win"]
            and result["paired_comparisons"][arm]["ci95"][0] > 0
            for arm in ("ablation", "tidy")
        )
    frozen_streams = {
        "mechanisms": {name: [{"events": scenario["events"], "tasks": [row["task"] for row in scenario["tasks"]]}
                              for scenario in value["scenarios"]] for name, value in mechanisms.items()},
        "crossover": {"events": crossover["events"], "tasks": {
            size: {kind: [row["task"] for row in mode["tasks"]] for kind, mode in value["modes"].items()}
            for size, value in crossover["sizes"].items()
        }},
    }
    report = {
        "version": 1,
        "fixture_sha256": sha256(json.dumps(frozen_streams, sort_keys=True).encode()).hexdigest(),
        "memd_sha256": sha256(binary.read_bytes()).hexdigest(),
        "bootstrap": {"seed": SEED, "draws": DRAWS, "cluster": "domain"},
        "limits": {"lines": LINE_CAP, "utf8_bytes": BYTE_CAP},
        "curator": "live external hook" if live_command else "deterministic offline priority",
        "mechanisms": mechanisms,
        "crossover": crossover,
        "policy": {"passed": sum(check["passed"] for check in checks), "leak_count": leak_count, "checks": checks},
        "cap_controls": caps,
        "backend_task_errors": backend_errors,
        "ship": all(result["ship"] for result in mechanisms.values()) and not backend_errors
                and all(check["passed"] for check in caps),
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.out_dir / "report.md").write_text(render(report), encoding="utf-8")
    print(f"{'PASS' if report['ship'] else 'FAIL'} ship bar; {leak_count} leaks; "
          f"{backend_errors} backend task errors; reports in {args.out_dir}")
    return int(args.require_ship and not report["ship"])


if __name__ == "__main__":
    raise SystemExit(main())
