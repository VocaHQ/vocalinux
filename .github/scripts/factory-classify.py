#!/usr/bin/env python3
"""Software-factory lane classifier for Dependabot PRs (stdlib only).

Reads one JSON object describing a PR and prints a lane decision:

    {"author": ..., "ecosystem": ..., "update_type": ...,
     "dependencies": [...], "files": [{"filename": ..., "status": ...}],
     "mode": "dry-run" | "assisted" | "auto"}

The policy is read from .github/automation-policy.yml (--policy) when given:
trusted authors, manual dependencies, red paths, and the green file
allowlists all come from that file, so the reviewed policy — not constants
in this script — decides lanes. Built-in defaults (used by --self-test)
mirror the shipped policy and exist only so the script is testable alone.

Lanes:
  green   automatable once armed (actions pin bumps, confined pip)
  yellow  maintainer approval required, then automatable
  red     manual deliberate PR only
  ignored not a trusted author; the factory does not touch the PR

Safety defaults: anything unrecognised is yellow, manual dependencies and
red paths are red, and majors or unknown update types are never green. This
script never merges; the workflow decides what to do with the lane, and
only in assisted/auto modes (see automation-policy.yml).
"""

import argparse
import fnmatch
import json
import re
import sys

DEFAULT_POLICY = {
    "trusted_authors": ["dependabot[bot]"],
    "manual_dependencies": ["pywhispercpp"],
    "red_paths": [
        "src/**",
        "tests/**",
        "install.sh",
        "uninstall.sh",
        "install.d/**",
        "scripts/**",
        "packaging/**",
        "snap/**",
        "pyproject.toml",
        "requirements/*.in",
        "justfile",
        ".github/automation-policy.yml",
        ".github/scripts/**",
        ".github/workflows/factory.yml",
        ".github/workflows/factory-post.yml",
        ".github/workflows/release.yml",
        ".github/workflows/flatpak.yml",
        ".github/workflows/nightly.yml",
        ".github/workflows/snap-backfill.yml",
        ".github/workflows/snap-promote.yml",
        ".github/CODEOWNERS",
    ],
    "green_files": {
        "github-actions": [".github/workflows/*.yml", ".github/workflows/*.yaml"],
        "pip": ["requirements/*.txt", "uv.lock"],
    },
}

# Only these Dependabot update types may ever reach the green lane. Anything
# else (major, unknown, missing, tooling updates) is yellow at best.
GREEN_UPDATE_TYPES = {
    "version-update:semver-patch",
    "version-update:semver-minor",
}


def _matches(path, patterns):
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def parse_policy_text(text):
    """Parse the parts of automation-policy.yml the classifier consumes.

    Deliberately tiny and indentation-based (stdlib has no YAML parser):
    it understands the shipped file's shape — top-level keys, two-space
    lane keys, and dash lists — and ignores everything else (comments,
    required_checks, prose). Failing to recognise the file shape raises
    ValueError via missing sections in load_policy, never silently
    falling back to permissive defaults.
    """
    policy = {
        "trusted_authors": [],
        "manual_dependencies": [],
        "red_paths": [],
        "green_files": {},
    }
    top = lane = sub = eco = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        item = re.match(r"^(\s*)- (.+)$", line)
        if item:
            value = item.group(2).strip().strip('"').strip("'")
            if top == "trusted_authors":
                policy["trusted_authors"].append(value)
            elif top == "manual_dependencies":
                policy["manual_dependencies"].append(value)
            elif top == "lanes" and lane == "red" and sub == "paths":
                policy["red_paths"].append(value)
            elif top == "lanes" and lane == "green" and sub == "allowed_files" and eco:
                policy["green_files"].setdefault(eco, []).append(value)
            continue
        key = re.match(r"^(\s*)([\w-]+):\s*$", line)
        if key:
            indent, name = len(key.group(1)), key.group(2)
            if indent == 0:
                top, lane, sub, eco = name, None, None, None
            elif top == "lanes" and indent == 2:
                lane, sub, eco = name, None, None
            elif top == "lanes" and lane == "green" and sub == "allowed_files" and indent == 6:
                eco = name
            elif top == "lanes" and indent == 4:
                sub = name
    return policy


def load_policy(path):
    with open(path, encoding="utf-8") as fh:
        policy = parse_policy_text(fh.read())
    missing = [k for k in ("trusted_authors", "manual_dependencies", "red_paths", "green_files")
               if not policy[k]]
    if missing or not policy["green_files"]:
        raise ValueError(f"policy {path} is missing or empty sections: {', '.join(missing)}")
    policy["manual_dependencies"] = [d.lower() for d in policy["manual_dependencies"]]
    return policy


def classify(pr, policy=None):
    policy = policy or DEFAULT_POLICY
    reasons = []
    author = pr.get("author", "")
    if author not in policy["trusted_authors"]:
        return "ignored", [f"author {author!r} is not a trusted factory author"]

    files = pr.get("files") or []
    paths = [f.get("filename", "") for f in files]
    deps = [d.strip().lower() for d in pr.get("dependencies") or [] if d.strip()]
    manual_set = {d.lower() for d in policy["manual_dependencies"]}
    manual = [d for d in deps if d in manual_set]
    ecosystem = (pr.get("ecosystem") or "").strip()
    # Dependabot's metadata ecosystem names differ from the policy's:
    # fetch-metadata v3 reports "github_actions" as package-ecosystem (and
    # "npm_and_yarn" for web bumps). Normalize separators and map the short
    # aliases so all forms land on the policy's "github-actions" / "npm".
    ecosystem = ecosystem.replace("_", "-")
    ecosystem = {"actions": "github-actions", "npm-and-yarn": "npm"}.get(
        ecosystem, ecosystem
    )
    update_type = pr.get("update_type") or ""

    red_hits = [p for p in paths if _matches(p, policy["red_paths"])]
    if red_hits:
        reasons.append(f"touches red-lane path(s): {', '.join(sorted(red_hits))}")
    if manual:
        reasons.append(
            f"bumps deliberately pinned dependenc(ies): {', '.join(sorted(manual))} "
            "(policy manual_dependencies: manual bumps only)"
        )
    if reasons:
        return "red", reasons

    if ecosystem == "npm":
        return "yellow", [
            "npm bump in web/: production Next.js/React dependencies, not "
            "dev-only tooling; needs a maintainer to check the site still "
            "builds and deploys cleanly"
        ]

    green_files = policy["green_files"]
    if ecosystem not in green_files:
        return "yellow", [f"ecosystem {ecosystem!r} is not green-listed; defaulting to yellow"]

    if update_type not in GREEN_UPDATE_TYPES:
        return "yellow", [
            f"update type {update_type or '(missing)'!r} is not a known patch/minor bump; "
            "only known patch/minor updates may go green"
        ]

    if not files:
        return "yellow", ["no changed files reported; refusing to guess"]

    unmodified = [f"{f.get('filename')} ({f.get('status')})" for f in files
                  if f.get("status") != "modified"]
    if unmodified:
        return "yellow", [
            "non-modified file(s) (added/removed/renamed): "
            + ", ".join(sorted(unmodified))
        ]

    allowed = green_files[ecosystem]
    outside = [p for p in paths if not _matches(p, allowed)]
    if outside:
        return "yellow", [
            f"file(s) outside the {ecosystem} green allowlist: {', '.join(sorted(outside))}"
        ]

    return "green", [
        f"{ecosystem} bump by a trusted bot, confined to allowlisted "
        f"file(s) ({', '.join(sorted(paths))}), update type {update_type}"
    ]


def markdown(pr, lane, reasons):
    mode = pr.get("mode") or "dry-run"
    title = {
        "green": "🟢 Software factory: **green lane**",
        "yellow": "🟡 Software factory: **yellow lane** (maintainer approval required)",
        "red": "🔴 Software factory: **red lane** (manual PR only, never automatic)",
        "ignored": "Software factory: ignored",
    }[lane]
    action = (
        "Dry-run mode: this decision is recorded for review only; "
        "nothing was merged or queued by the factory."
        if mode == "dry-run"
        else "See .github/automation-policy.yml for what happens next in this lane."
    )
    body = "\n".join(
        [
            "<!-- software-factory -->",
            f"## {title}",
            "",
            *[f"- {r}" for r in reasons],
            "",
            f"Mode: `{mode}` · Policy: `.github/automation-policy.yml` · "
            "Classifier: `.github/scripts/factory-classify.py`",
            "",
            action,
            "",
        ]
    )
    return body


def self_test():
    base_files = [{"filename": "requirements/runtime.txt", "status": "modified"}]
    lock_files = base_files + [{"filename": "uv.lock", "status": "modified"}]
    workflow_files = [
        {"filename": ".github/workflows/unified-pipeline.yml", "status": "modified"}
    ]
    cases = [
        # (name, pr, expected lane)
        ("pip green",
         {"author": "dependabot[bot]", "ecosystem": "pip",
          "update_type": "version-update:semver-minor",
          "dependencies": ["filelock"], "files": lock_files}, "green"),
        ("pip requirements-only green candidate (lock drift is CI's to catch)",
         {"author": "dependabot[bot]", "ecosystem": "pip",
          "update_type": "version-update:semver-minor",
          "dependencies": ["filelock"], "files": base_files}, "green"),
        ("actions green",
         {"author": "dependabot[bot]", "ecosystem": "github-actions",
          "update_type": "version-update:semver-minor",
          "dependencies": ["actions/checkout"],
          "files": workflow_files}, "green"),
        ("pip unknown update type yellow",
         {"author": "dependabot[bot]", "ecosystem": "pip",
          "update_type": "",
          "dependencies": ["filelock"], "files": base_files}, "yellow"),
        ("pip major yellow",
         {"author": "dependabot[bot]", "ecosystem": "pip",
          "update_type": "version-update:semver-major",
          "dependencies": ["filelock"], "files": lock_files}, "yellow"),
        ("actions alias green",
         {"author": "dependabot[bot]", "ecosystem": "actions",
          "update_type": "version-update:semver-patch",
          "dependencies": ["actions/checkout"],
          "files": workflow_files}, "green"),
        ("github_actions underscore green",
         {"author": "dependabot[bot]", "ecosystem": "github_actions",
          "update_type": "version-update:semver-patch",
          "dependencies": ["actions/checkout"],
          "files": workflow_files}, "green"),
        ("npm web yellow",
         {"author": "dependabot[bot]", "ecosystem": "npm",
          "update_type": "version-update:semver-patch",
          "dependencies": ["next"],
          "files": [{"filename": "web/package-lock.json", "status": "modified"}]}, "yellow"),
        ("npm_and_yarn yellow",
         {"author": "dependabot[bot]", "ecosystem": "npm_and_yarn",
          "update_type": "version-update:semver-patch",
          "dependencies": ["cross-spawn"],
          "files": [{"filename": "web/package-lock.json", "status": "modified"}]}, "yellow"),
        ("pywhispercpp manual pin red",
         {"author": "dependabot[bot]", "ecosystem": "pip",
          "update_type": "version-update:semver-patch",
          "dependencies": ["pywhispercpp"],
          "files": lock_files}, "red"),
        ("app source red",
         {"author": "dependabot[bot]", "ecosystem": "pip",
          "update_type": "version-update:semver-patch",
          "dependencies": ["filelock"],
          "files": lock_files
          + [{"filename": "src/vocalinux/main.py", "status": "modified"}]}, "red"),
        ("installer red",
         {"author": "dependabot[bot]", "ecosystem": "github-actions",
          "update_type": "version-update:semver-patch",
          "dependencies": ["actions/checkout"],
          "files": [{"filename": "install.sh", "status": "modified"}]}, "red"),
        ("factory itself red",
         {"author": "dependabot[bot]", "ecosystem": "github-actions",
          "update_type": "version-update:semver-minor",
          "dependencies": ["actions/checkout"],
          "files": [{"filename": ".github/workflows/factory.yml", "status": "modified"}]}, "red"),
        ("release workflow red",
         {"author": "dependabot[bot]", "ecosystem": "github-actions",
          "update_type": "version-update:semver-minor",
          "dependencies": ["actions/checkout"],
          "files": [{"filename": ".github/workflows/release.yml", "status": "modified"}]}, "red"),
        ("actions major yellow",
         {"author": "dependabot[bot]", "ecosystem": "github-actions",
          "update_type": "version-update:semver-major",
          "dependencies": ["actions/checkout"],
          "files": workflow_files}, "yellow"),
        ("actions added file yellow",
         {"author": "dependabot[bot]", "ecosystem": "github-actions",
          "update_type": "version-update:semver-patch",
          "dependencies": ["actions/checkout"],
          "files": [{"filename": ".github/workflows/new.yml", "status": "added"}]}, "yellow"),
        ("unknown ecosystem yellow",
         {"author": "dependabot[bot]", "ecosystem": "cargo",
          "update_type": "version-update:semver-patch",
          "dependencies": ["left-pad"], "files": base_files}, "yellow"),
        ("human ignored",
         {"author": "Mr-Sunglasses", "ecosystem": "github-actions",
          "update_type": "version-update:semver-patch",
          "dependencies": ["actions/checkout"],
          "files": workflow_files}, "ignored"),
    ]
    failures = []
    for name, pr, expected in cases:
        lane, _ = classify(pr)
        status = "ok" if lane == expected else "FAIL"
        print(f"{status}: {name} -> {lane} (expected {expected})")
        if lane != expected:
            failures.append(name)

    # The shipped policy must be parseable and must actually drive decisions:
    # a synthetic policy that manual-pins some-dep has to turn that bump red,
    # proving classify() reads policy instead of baked-in constants.
    sample = """
trusted_authors:
  - "dependabot[bot]"
manual_dependencies:
  - "some-dep"
lanes:
  green:
    allowed_files:
      pip:
        - "requirements/*.txt"
  red:
    paths:
      - "src/**"
"""
    parsed = parse_policy_text(sample)
    policy_ok = (
        parsed["trusted_authors"] == ["dependabot[bot]"]
        and parsed["manual_dependencies"] == ["some-dep"]
        and parsed["red_paths"] == ["src/**"]
        and parsed["green_files"] == {"pip": ["requirements/*.txt"]}
    )
    lane, _ = classify(
        {"author": "dependabot[bot]", "ecosystem": "pip",
         "update_type": "version-update:semver-patch",
         "dependencies": ["some-dep"],
         "files": [{"filename": "requirements/runtime.txt", "status": "modified"}]},
        policy=parsed,
    )
    policy_lane_ok = lane == "red"
    print(f"{'ok' if policy_ok else 'FAIL'}: policy parser extracts shipped-policy shape")
    print(f"{'ok' if policy_lane_ok else 'FAIL'}: policy manual_dependencies drives red lane")
    if not (policy_ok and policy_lane_ok):
        failures.append("policy")

    if failures:
        print(f"self-test FAILED: {', '.join(failures)}", file=sys.stderr)
        return 1
    print("self-test passed")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", help="JSON file describing the PR")
    parser.add_argument("--policy", help="automation-policy.yml to classify by")
    parser.add_argument("--markdown-out", help="also write the PR comment body here")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    with open(args.input, encoding="utf-8") as fh:
        pr = json.load(fh)
    policy = load_policy(args.policy) if args.policy else DEFAULT_POLICY
    lane, reasons = classify(pr, policy=policy)
    print(json.dumps({"lane": lane, "reasons": reasons}))
    if args.markdown_out:
        with open(args.markdown_out, "w", encoding="utf-8") as fh:
            fh.write(markdown(pr, lane, reasons))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
