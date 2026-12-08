# Gate your agent in CI in 10 minutes

The Scrumple release gate replays the rule your agent proposes on synthetic held-out
cases, checks it with the verifiers and reports **RELEASE**, **HOLD** or **BLOCK** on
every pull request. It runs inside your GitHub Actions job: no account, no sales call,
and nothing is sent to Scrumple. Every number it reports comes from the synthetic
simulator.

## 1. Add the files (2 minutes)

From your repository root, with Python 3.12:

```bash
pip install "git+https://github.com/thedhruvhegde/scruple@main#subdirectory=engine"
scrumple ci init --dry-run      # print what it would write
scrumple ci init                # write it (existing files are kept; --force overwrites)
```

`scrumple ci init` writes three files:

| File | What it is |
|---|---|
| `scruple.toml` | what to gate and how strictly; starts on the free plan's 200 cases |
| `rules/candidate.json` | an example candidate rule from the synthetic library; replace it with your agent's |
| `.github/workflows/scrumple-gate.yml` | runs the gate on every pull request |

`--ref <tag or SHA>` pins the action in the workflow; the default is `main`. Pin a
commit SHA before you make the check required.

## 2. The workflow it writes

```yaml
# .github/workflows/scrumple-gate.yml
name: scrumple gate
on:
  pull_request:
  workflow_dispatch:
permissions:
  contents: read
  pull-requests: write   # the PR comment
jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - id: scrumple
        uses: thedhruvhegde/scruple@main   # pin to a commit SHA for production
        with:
          config: scruple.toml
          mode: gate               # fails the job on BLOCK; "report" never fails it
          api-key: ${{ secrets.SCRUMPLE_API_KEY }}   # optional: empty runs the free plan
      - if: always()
        uses: actions/upload-artifact@v4
        with:
          name: scrumple-scorecard
          path: ${{ steps.scrumple.outputs.scorecard }}
```

The action is the `action.yml` at the root of the Scrumple repository, so it is used as
`thedhruvhegde/scruple@<ref>`. It installs the engine from the same ref (the `engine/`
directory), so the action and the engine never drift apart.

## 3. Commit and open a pull request (5 minutes)

The job prints the verdict, writes a markdown table to the job summary, comments on
the pull request (one comment, edited on later pushes) and uploads the JSON scorecard.
To make it required, add the `gate` check to the branch protection rule for your
default branch.

### Inputs

| Input | Default | Meaning |
|---|---|---|
| `config` | `scruple.toml` | path to the config |
| `candidate` | empty | candidate rule JSON; empty uses the file named in the config |
| `mode` | `gate` | `gate` fails the job on BLOCK (and on HOLD if `fail_on_hold = true`); `report` never fails on the verdict |
| `api-key` | empty | Scrumple API key; empty runs the free plan |
| `comment` | `true` | post or update the pull request comment |
| `github-token` | `github.token` | token for the comment |
| `scorecard` | `scrumple-scorecard.json` | where the JSON scorecard goes |
| `python-version`, `install` | `3.12`, empty | empty `install` uses the engine shipped with the action |

A run that cannot produce a scorecard (a bad config, a missing candidate) fails the job
in both modes with verdict `ERROR`.

### Outputs

| Output | Meaning |
|---|---|
| `verdict` | `RELEASE`, `HOLD` or `BLOCK` (`ERROR` if no scorecard) |
| `score` | the share of the gate's checks that passed, 0 to 100 |
| `scorecard` | path to the JSON scorecard |
| `exit-code` | exit code of `scrumple ci run`: 0 pass, 1 gate failed, 2 bad input |

## Free plan and paid plans

Without a key, `scrumple ci run` runs on the free plan:

| | Free | Startup ($2k/mo) | Growth ($6k/mo) |
|---|---|---|---|
| Held-out and canary cases per run | 200 | 5,000 | 100,000 |
| Scenario set | public (built-in) | public (built-in) | custom profiles |
| Partner history (`--history`) | no | no | yes |
| Evidence pack (`--evidence`) | no | no | yes |

When the config asks for more than the plan allows, the run does the part it can (for
example 200 of 3,000 cases, on the public scenario set) and says what it left out. On
the free plan it prints one line:

```
Free plan, up to 200 cases a run. Paid plans (annual commitment): Startup ($2k/mo) runs up to 5,000 cases a run; Growth ($6k/mo) up to 100,000, with custom scenarios, partner history and evidence packs. https://www.scrumple.org/pricing/
```

What 200 cases means in practice: a clear regression still blocks (the library's bad
example rule is BLOCK on 200 synthetic cases), but a real improvement usually does not
have enough evidence on 200 cases and comes back HOLD (the library's good example rule
is HOLD on 200 cases and RELEASE on 3,000). That is why the starter config sets
`fail_on_hold = false`. Plans and prices: https://www.scrumple.org/pricing/.

With a key, put it in a repository secret named `SCRUMPLE_API_KEY`; the action passes
it to the engine as the `SCRUMPLE_API_KEY` environment variable (on GitLab, set it as
a masked CI/CD variable). The limits live in one table, `scruple/accounts/plans.py`
(read by `scruple/ci/plans.py`).

How keys are checked (docs/ACCOUNTS.md):

- **Keys are verified with the Scrumple API** (`POST /v1/keys/verify` on
  `SCRUMPLE_API_URL`, default https://api.scrumple.org) with a 3-second timeout, and the
  answer is cached locally for 24 hours. If the API cannot be reached the run uses the
  last verified plan, else the free plan; billing being down never fails a run.
  `SCRUMPLE_OFFLINE_KEYS=1` keeps the old offline behaviour (the plan is read from the
  key's prefix and nothing is sent).
- **The cap is per run; usage is metered per month.** After a run with an account key,
  the cases it ran are reported as `ci_cases` (fire-and-forget). Monthly allowances are
  reported by `scrumple usage`; they never stop a run.
- The action has been checked structurally and its mode logic run locally with bash
  (tests/test_release_gate_action.py); it has not been run on github.com.

## Run it locally

```bash
scrumple ci run --config scruple.toml          # same verdict as the job
scrumple ci render --scorecard scrumple-scorecard.json   # the PR comment body
```

The older engine action (`engine/.github/actions/scruple-gate`) and the GitLab template
still work and are described in [CI.md](CI.md); both take the same key.
