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

## gate your agent in ci

the release gate is a github action at the root of this repo (`action.yml`), so it is used as `uses: thedhruvhegde/scruple@<ref>`. github resolves `owner/repo@ref` to the root `action.yml` and `owner/repo/path@ref` to an `action.yml` in that folder; the root is also the only place the marketplace reads. (a marketplace listing also needs a repo that holds just the action, with no workflow files, so listing it means mirroring `action.yml` and `engine/` to their own repo.) the older `engine/.github/actions/scruple-gate` still works. `scrumple ci init` writes the config and the workflow; it needs an api key on a paid plan; there is no free plan for the gate. ten-minute guide and plans: [engine/docs/QUICKSTART_CI.md](engine/docs/QUICKSTART_CI.md).

## the site

- one html file and one script. no build step, no framework, no tracking, no cookies.
- the first screen says what scrumple is, with two ways in: run the environment, book a pilot.
- on a first visit it opens on a short chat. the agent says it wins 97% of disputes. scrumple answers: 128 it could never win. the earth then fills the screen and settles into the hero, with a soft glow.
- every panel draws itself in characters, into its own canvas inside its frame, so the glyphs scroll with the page and never trail it. a panel redraws only while it is in view, at 24 frames a second. the intro alone uses a full-screen canvas, then hands the earth to the hero's own. the hero stirs under the pointer.
- every number on the page comes from the engine's synthetic demo, or sits in a panel labelled illustrative.

![the site, first screen](assets/readme/site-hero.png)

| panel | shows | kind |
|---|---|---|
| hero | the earth and the moon from space, turning | art |
| 01 how it works | `scrumple demo` typed out: simulate, verify (each check, a and b), gate | terminal |
| 02 proof | loss per case by case type on an axis, current policy against the bad rule, late evidence flagged | chart |
| 03 red team | the 7 attacks, each slipping past a naive verifier and breaking on the check that stops it | data |
| 04 who it's for | the train, evaluate, ship loop, with an illustrative stream per buyer | diagram |
| 05 audit trail | all 20 entries of one demo run's hash chain, walked link by link. edit entry 14 and every later link fails | data |
| 06 status | a double-entry journal in replay, totals and balances checked as it runs | data |
| footer | the mark in 3d, drag to turn | art |

## the earth

- one view: the blue marble with the moon, turning.
- the sphere is ray-cast once per character cell at layout time: each cell keeps its latitude, its longitude and how the sun and the eye see it. a frame only adds the spin, so turning the planet is a texture lookup per cell.
- textures are built once at load: land from natural earth (public domain, via world-atlas, rasterised to 1024x512 and run-length packed into `globe.js`), biomes, city lights, and a domain-warped cloud deck that drifts slower than the ground.
- light: lambert shading, a sun glint on the sea, a sunset band on the terminator, a blue atmosphere that glows past the limb. stars twinkle and drift, meteors fall, a satellite orbits and passes behind the planet.
- the glyph ramp has no letters, so the planet reads as an image, not as text. `globe.js` keeps the same api as `ocean.js` and `wonders.js`; `wonders.js` still drives the social images in `tools/`.

## speed

- glyphs are drawn from pre-rendered sheets, one per size and colour, not typeset per frame.
- ambient motion steps at 24 fps. scrolling runs at full rate. the canvas skips frames when nothing moved.
- 60 fps in headless chromium at desktop and phone sizes, with no gpu.
- reduced motion: no intro, no flights, screens switch in place.

## run it

```
python3 -m http.server 8080
```

open `localhost:8080`. the intro plays once per tab. open a new tab to see it again.

## what's here

```
engine/             the python engine: simulator, verifiers, gate, audit
index.html          the site
results/ paper/     the results and paper pages
results/*.py        build_data.py and build_leaderboard.py, run from engine/, write results/data
pilot/              the six-week pilot offer, a mailto contact form, the one-page pdf
site.css            every colour token, the bands, buttons and the bar, shared by all pages
nav.js              the bar: section links, the section in view, the reading ruler, keys 1-9
wonders.js          the seven wonders, drawn in characters
assets/logos        5 colourways + 2 transparent sets: mark, horizontal, stacked, wordmark. svg + png
assets/banners      github social 1280x640, og 1200x630, x header 1500x500, linkedin 1584x396
assets/posts        claim 1080x1080, wonders 1080x1080, definition 1080x1350, story 1080x1920
assets/thumbnails   1280x720
assets/avatars      400x400, flat and ascii
assets/readme       images for this file
tools/              logos.py, wordmark.json, assets.html, render.js, leave-behind.js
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
