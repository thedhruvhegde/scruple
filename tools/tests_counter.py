"""Count the engine test cases actually executed in CI, for the homepage counter.

Method (this is what the number on the homepage means, nothing more):

  1. List every run of the `engine` GitHub Actions workflow (.github/workflows/engine.yml).
  2. For each run, read the logs of its pytest jobs (test, slow, postgres) and parse pytest's own
     summary line, e.g. "35012 passed, 4 skipped, 143 deselected in 812.3s". Executed test cases
     = passed + failed + errors + xfailed + xpassed. Skipped and deselected tests are not counted.
     A job with no summary line (cancelled, or failed before pytest finished) counts as 0.
  3. Sum over all runs. The window is from the first run to the last run counted.
  4. The average rate is that sum divided by the window in seconds.

The page shows the counted total as of the last run, then extends it forward at the average rate,
labelled as an estimate with the date it was last counted. Re-run this script to recount:

  python3 tools/tests_counter.py            # needs the gh CLI, authenticated, with repo read access

It writes assets/data/tests-run.json. Logs older than GitHub's retention (90 days by default) cannot
be read; runs whose logs are gone count as 0, so the figure can only understate.
"""
import datetime as dt, json, pathlib, re, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO = "thedhruvhegde/scruple"
WORKFLOW = "engine.yml"
PYTEST_JOBS = {"test", "slow", "postgres"}
OUT = ROOT / "assets" / "data" / "tests-run.json"
COUNTED = ("passed", "failed", "error", "errors", "xfailed", "xpassed")
SUMMARY = re.compile(r"(?:^|\s|=)(\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?)(?:, \d+ \w+)*) in [\d.]+s")


def gh(path, raw=False):
    r = subprocess.run(["gh", "api", path] + ([] if raw else ["--paginate"]), capture_output=True, text=True, timeout=300)
    if r.returncode:
        return None
    return r.stdout if raw else r.stdout


def runs():
    out = gh(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?per_page=100")
    rows = []
    # --paginate concatenates JSON objects; split them
    for chunk in re.split(r"(?<=\})\s*(?=\{\"total_count\")", out.strip()):
        rows += json.loads(chunk)["workflow_runs"]
    return rows


def executed(job_id):
    log = gh(f"repos/{REPO}/actions/jobs/{job_id}/logs", raw=True)
    if not log:
        return 0
    n = 0
    for m in SUMMARY.finditer(log):
        for part in m.group(1).split(", "):
            k, word = part.split(" ", 1)
            if word in COUNTED:
                n += int(k)
    return n


def per_run(run):
    jobs = gh(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")
    total = 0
    if jobs:
        for chunk in re.split(r"(?<=\})\s*(?=\{\"total_count\")", jobs.strip()):
            for j in json.loads(chunk)["jobs"]:
                if j["name"] in PYTEST_JOBS:
                    total += executed(j["id"])
    return run["id"], run["created_at"], run["head_sha"][:7], total


def main():
    rs = runs()
    with ThreadPoolExecutor(6) as ex:
        res = sorted(ex.map(per_run, rs), key=lambda r: r[1])
    counted = [r for r in res if r[3] > 0]
    if not counted:
        sys.exit("no pytest summaries found")
    t0 = dt.datetime.fromisoformat(counted[0][1].replace("Z", "+00:00"))
    t1 = dt.datetime.fromisoformat(counted[-1][1].replace("Z", "+00:00"))
    total = sum(r[3] for r in counted)
    secs = max(1.0, (t1 - t0).total_seconds())
    data = {
        "what": "engine test cases executed in CI (GitHub Actions, workflow engine.yml): passed + failed + errors + xfailed + xpassed, from pytest's summary line in each test, slow and postgres job log",
        "method": "tools/tests_counter.py",
        "repo": REPO,
        "runs_listed": len(res),
        "runs_counted": len(counted),
        "first_run": counted[0][1],
        "counted_to": counted[-1][1],
        "total": total,
        "rate_per_second": round(total / secs, 4),
        "generated": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "runs": [{"id": r[0], "at": r[1], "sha": r[2], "executed": r[3]} for r in res],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, indent=1) + "\n")
    print(f"{len(counted)}/{len(res)} runs, {total:,} test cases, {data['rate_per_second']}/s, {data['first_run']} .. {data['counted_to']}")


if __name__ == "__main__":
    main()
