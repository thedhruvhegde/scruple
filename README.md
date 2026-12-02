![scrumple](assets/readme/hero.png)

# scrumple

verifiers for agents that move money. this repo holds the website and the engine.

site: [www.scrumple.org](https://www.scrumple.org/) · [environments](https://www.scrumple.org/environments/) · [results](https://www.scrumple.org/results/) · [paper](https://www.scrumple.org/paper/) · [pilot](https://www.scrumple.org/pilot/)

train on it. evaluate on it. ship through it.

## what scrumple is

- an rl environment: seeded card disputes on a double-entry ledger, 6 hidden case types across visa and mastercard reason codes, a 12-tool api, a python api and an mcp server.
- verifiers: 17 episode checks read cost from ledger postings and ground truth, never from the agent's own report. every case type scored on its own. 12 exploit suites attack them.
- a gate: replay on held-out cases, a canary on live traffic, a named approver, one-step rollback, a hash-chained audit log.
- three buyers, one asset: ai labs train on it, finance-agent teams test releases on it, banks approve changes with it.
- the engine lives in `engine/`: python 3.12, uv. `cd engine && make install test demo`.

## the engine

- `engine/`: simulator, verifiers, statistics, formal checks, gate, auth, deploy, integrations, pilot kit. 8,500+ tests. [engine/README.md](engine/README.md).
- real models on real cfpb complaints: [engine/docs/results/REAL_MODELS.md](engine/docs/results/REAL_MODELS.md).
- claude haiku, sonnet and opus working simulated disputes: [engine/docs/results/MODEL_EPISODES.md](engine/docs/results/MODEL_EPISODES.md).
- pre-registered experiments, e1 to e5, failures published: [engine/docs/experiments](engine/docs/experiments).
- the maths: [engine/docs/math](engine/docs/math). the paper, by dhruv hegde: [engine/docs/paper/scruple_paper.pdf](engine/docs/paper/scruple_paper.pdf).
- on the site: [results](https://www.scrumple.org/results/), with replays of every real model case and a leaderboard, [the paper](https://www.scrumple.org/paper/), and [the pilot](https://www.scrumple.org/pilot/).
- open models through real apis, many kinds of agents, z3 proofs of the money rules: [engine/README.md](engine/README.md).

## the site

- static html, one shared stylesheet (`site.css`) and one small script (`nav.js`). no build step, no framework, no tracking, no cookies. inter and jetbrains mono from google fonts.
- the home page: a hero with a product view of a release-gate report and a guard payment check, a credibility strip, train / test / explain / certify, how it works in three steps, the demo videos, proof and research, the company and a closing call for the free 48-hour agent report.
- every number on the site comes from the engine's docs (`engine/docs/results/`) or its output. scrumple lens is labelled in development everywhere it appears.
- demo videos live in `assets/demos/` (mp4 + webm + poster). regenerate them from the engine with `tools/demos/`: `cd engine && uv run python ../tools/demos/capture.py`, then `node tools/demos/record.js` from the repo root (needs playwright and ffmpeg).
- the previous ascii site is kept, not indexed, at `classic/` (www.scrumple.org/classic/), copied from commit 0d70070.

## speed

- glyphs are drawn from pre-rendered sheets, one per size and colour, not typeset per frame.
- ambient motion steps at 24 fps. scrolling runs at full rate. the canvas skips frames when nothing moved.
- 60 fps in headless chromium at desktop and phone sizes, with no gpu.
- reduced motion: no intro, no flights, screens switch in place.

## run it

```
python3 -m http.server 8080
```

open `localhost:8080`.

## what's here

```
engine/             the python engine: simulator, verifiers, gate, audit
index.html          the site
results/ paper/     the results and paper pages
results/*.py        build_data.py and build_leaderboard.py, run from engine/, write results/data
pilot/              the six-week pilot offer, a mailto contact form, the one-page pdf
site.css            the design tokens, buttons, the top nav and the footer, shared by all pages
nav.js              the top nav (menu, hairline on scroll), the skip link, reveal on scroll
classic/            the previous ascii site, kept at /classic/ (noindex)
assets/demos        the demo videos: mp4, webm and a poster each
assets/logos        5 colourways + 2 transparent sets: mark, horizontal, stacked, wordmark. svg + png
assets/banners      github social 1280x640, og 1200x630, x header 1500x500, linkedin 1584x396
assets/posts        claim 1080x1080, wonders 1080x1080, definition 1080x1350, story 1080x1920
assets/thumbnails   1280x720
assets/avatars      400x400, flat and ascii
assets/readme       images for this file
tools/              logos.py, wordmark.json, assets.html, render.js, leave-behind.js; demos/ records the demo videos
```

## brand

| name | hex | use |
|---|---|---|
| bone | `#EDEAE1` | light ground |
| pine | `#1D4A3A` | brand, approvals |
| deep pine | `#12301F` | band |
| night | `#0E1626` | band, dark ground |
| sand | `#E3D8BF` | band |
| brass | `#E8C46A` | the weight, highlights |
| vermilion | `#F27B55` | blocked, only |
| screen | `#0A1120` | every panel |

- type: martian mono for display and every character on a screen. ibm plex sans condensed for reading. both sil open font license.
- mark: a beam on a fulcrum, tipped by one small weight.
- name: scrumple. a unit of weight, 20 grains, the smallest on an apothecary's scale. also, a hesitation before doing something that may be wrong.
- never: gradients, emoji, rounded pills, glass, fade-in on scroll, icon sets.

![posts and banners](assets/banners/og-1200x630.png)

## redraw the assets

```
python3 tools/logos.py      # every logo svg, no dependencies
node tools/render.js        # every png, needs playwright + chromium
node tools/leave-behind.js  # pilot/scruple-pilot.pdf from pilot/leave-behind.html
```

## commit keys

one key per commit, ten words or fewer after it, lowercase.

| key | means | example |
|---|---|---|
| `[+]` | add something new | `[+] add a reef wonder with schools of fish` |
| `[!]` | fix something broken | `[!] fix caption contrast on the pine band` |
| `[~]` | change how something works or looks | `[~] tune great wall contrast against the ridges` |
| `[#]` | words only: readme, comments, notes | `[#] note how the field picks a panel` |

## notes

- no customer data anywhere. all figures are synthetic.
- the brand name is not trademark-cleared yet.
