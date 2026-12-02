#!/usr/bin/env python3
"""Check warm-up candidates and prepare the existing admin list and manifest payloads."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT))
import task as kit


CATALOG = KIT / "tools" / "warmup-candidates.json"
CLONE_COMMAND = "git clone https://github.com/papexlabs/rerun-kit && cd rerun-kit"
RULES_URL = "https://github.com/papexlabs/rerun-kit/blob/main/README.md#warm-ups"
FAMILY_FORMATS = {
    "sum-free-colouring": "colour-digits",
    "comparator-network": "comparator-pairs",
    "constant-weight-code": "zero-one-lines",
}


def json_bytes(value):
    return (json.dumps(value, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


def digest(value):
    return "0x" + kit.sha256_bytes(value)


def read_candidate(candidate):
    if not isinstance(candidate, dict):
        raise kit.CheckError("the candidate must be a JSON object")
    task = candidate.get("task")
    if not isinstance(task, dict) or set(task) != {"problem", "slug"}:
        raise kit.CheckError("task must name the catalog problem and unit slug")
    problem, unit = task["problem"], task["slug"]
    for name, value in (("task.problem", problem), ("task.slug", unit)):
        if not isinstance(value, str) or not kit.SLUG_RE.fullmatch(value):
            raise kit.CheckError(f"{name} must be a lowercase slug")
    list_key = candidate.get("listKey", unit + "-check")
    if (not isinstance(list_key, str) or len(list_key) > 40 or list_key == "current"
            or not kit.SLUG_RE.fullmatch(list_key)):
        raise kit.CheckError("listKey must be a lowercase slug of at most 40 characters other than current")
    family = candidate.get("family")
    if not isinstance(family, str) or family not in FAMILY_FORMATS:
        raise kit.CheckError("family must name a supported checker")
    source = candidate.get("source")
    if not isinstance(source, dict) or set(source) != {"url", "sha256", "bytes"}:
        raise kit.CheckError("source must provide url, sha256 and bytes of the published file")
    credit = candidate.get("credit")
    check = {
        "schema": kit.CHECK_SCHEMA,
        "title": candidate.get("title"),
        "task": {"problem": problem, "slug": unit},
        "family": family,
        "params": candidate.get("params"),
        "checkerSha256": candidate.get("checkerSha256"),
        "score": candidate.get("score"),
        "bound": candidate.get("bound"),
        "object": {"sha256": "0x" + "0" * 64, "bytes": 1},
        "source": {**source, "format": FAMILY_FORMATS[family]},
        "credit": credit,
    }
    errors = kit.check_problems(check)
    if errors:
        raise kit.CheckError("; ".join(errors))
    return problem, list_key, unit, check


def prepare(candidate):
    problem, list_key, unit, check = read_candidate(candidate)
    checker = kit.family_checker(check["family"])
    if not Path(checker).is_file() or "0x" + kit.sha256_file(checker) != check["checkerSha256"]:
        raise kit.CheckError("checkerSha256 does not match the installed family checker")
    source = kit.fetch_source(check["source"])
    try:
        data = kit.canonical_bytes(kit.read_source(check["source"]["format"], source, check["params"]))
    except (TypeError, ValueError, kit.ObjectError) as error:
        raise kit.CheckError(f"the source could not be read with the provided family parameters: {error}") from error
    check["object"] = {"sha256": digest(data), "bytes": len(data)}
    errors = kit.check_problems(check)
    if errors:
        raise kit.CheckError("; ".join(errors))
    run = kit.run_check({"check": check}, data)
    if not run.passed or run.score != check["score"]:
        raise kit.CheckError(f"the pinned checker returned {run.status} {run.score}, expected PASS {check['score']}")
    spec = json_bytes(check)
    manifest_line = {
        "key": unit, "kind": kit.CHECK_KIND, "expectedSeconds": kit.CHECK_SECONDS, "inputSha256": digest(spec),
    }
    manifest = (json.dumps(manifest_line, separators=(",", ":")) + "\n").encode("utf-8")
    return problem, list_key, unit, check, spec, manifest


def publisher_body(problem, list_key, check):
    short_title = "Check " + check["bound"]
    if kit.utf16_length(short_title) > 80:
        short_title = "Check a published result"
    return {
        "problemSlug": problem,
        "listKey": list_key,
        "mode": "RERUN",
        "title": check["title"],
        "shortTitle": short_title,
        "description": "Run a local check on a published object credited to " + check["credit"]["by"] + ".",
        "leadName": "Papex Labs",
        "resultLine": "Result: an accepted run repeats the published object's check.",
        "howTo": {
            "requirements": "Python 3.9 or later, git, and access to the published input.",
            "commands": [CLONE_COMMAND, f"python3 task.py warmup {list_key}"],
            "checkedHow": "The kit matches the published input's SHA-256 and uses the pinned family checker. "
                          "Papex repeats the check before accepting a run.",
            "rulesUrl": RULES_URL,
        },
        "kinds": [{
            "key": kit.CHECK_KIND, "label": "Check", "shortLabel": "Check", "expectedSeconds": kit.CHECK_SECONDS,
            "allowedOutcomes": ["PASS"],
        }],
        "reserveHours": 72,
        "closeDays": 14,
        "proofDays": 30,
        "maxBatchUnits": 1,
    }


def missing_files(files):
    missing = []
    for path, payload in files:
        try:
            old = path.read_bytes()
        except FileNotFoundError:
            missing.append((path, payload))
        else:
            if old != payload:
                raise kit.CheckError(f"{path.name} differs. Choose a new listKey for a new version")
    return missing


def create_once(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        try:
            temporary.write(payload)
            temporary.close()
            try:
                os.link(temporary.name, path)
            except FileExistsError:
                missing_files([(path, payload)])
        finally:
            os.unlink(temporary.name)


def batch(candidates, lists, output, write=False):
    results = []
    recorded = {}
    list_problems = {entry["list"]: entry["problem"] for entry in kit.check_lists(lists)[0]}
    for index, candidate in enumerate(candidates, 1):
        row = {"candidate": index}
        task = candidate.get("task") if isinstance(candidate, dict) else None
        if isinstance(task, dict) and isinstance(task.get("problem"), str):
            row["problem"] = task["problem"]
        try:
            problem, list_key, unit, check, spec, manifest = prepare(candidate)
            row.update(problem=problem, list=list_key)
            if list_key in list_problems and list_problems[list_key] != problem:
                raise kit.CheckError(f"listKey is already used for {list_problems[list_key]}; choose another key")
            manifest_sha = digest(manifest)
            if list_key in recorded:
                if recorded[list_key] != manifest_sha:
                    raise kit.CheckError("this batch provides different inputs for the same listKey")
                row.update(state="unchanged", manifestSha256=manifest_sha)
                results.append(row)
                continue
            files = [
                (lists / problem / list_key / (unit + ".check.json"), spec),
                (lists / problem / (list_key + ".manifest.ndjson"), manifest),
                (output / f"{problem}.{list_key}.manifest.ndjson", manifest),
                (output / f"{problem}.{list_key}.list.json", json_bytes(publisher_body(problem, list_key, check))),
            ]
            missing = missing_files(files)
            if write:
                for path, payload in missing:
                    create_once(path, payload)
            list_problems[list_key] = problem
            recorded[list_key] = manifest_sha
            row.update(state="prepared" if write and missing else "eligible" if missing else "unchanged",
                       manifestSha256=manifest_sha)
        except (kit.CheckError, OSError) as error:
            row.update(state="blocked", reason=str(error))
        results.append(row)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidates", type=Path, nargs="?", default=CATALOG)
    parser.add_argument("--lists", type=Path, default=Path(kit.LISTS), help="kit manifest destination")
    parser.add_argument("--output", type=Path, default=KIT / "work" / "warmup-publisher", help="admin payload destination")
    parser.add_argument("--write", action="store_true", help="write only missing files after validation")
    args = parser.parse_args(argv)
    try:
        candidates = json.loads(args.candidates.read_text(encoding="utf-8"))
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("expected a nonempty JSON array of candidates")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    results = batch(candidates, args.lists, args.output, args.write)
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return int(any(row["state"] == "blocked" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
