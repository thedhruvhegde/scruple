# Spending at Machine Speed: budget leases for agent micropayments

Draft, January 1, 2027, not yet reviewed by a person. No real money moved in any experiment.

- `leases.tex`, `leases.bib`, `leases.pdf`: the paper
- `data/`: every result the paper uses. `load`, `group`, `pgbench`, `kill`, `planted`, `empty` and `stale` come from `experiments.py`. `million*`, `model_check` and `sizing` are copies of the files in `results/leases/`
- `runs.sh`: the timed runs, about 55 minutes. They add to `data/load.json` and `data/group.json`, so delete those first
- `make_numbers.py`: writes every measured number, table row and curve into `generated/`

From `engine/`, with the environment active, LaTeX and PostgreSQL installed:

    for x in kill planted empty stale pgbench; do python docs/paper/leases/experiments.py $x; done
    rm docs/paper/leases/data/load.json docs/paper/leases/data/group.json && sh docs/paper/leases/runs.sh
    python docs/paper/leases/make_numbers.py
    cd docs/paper/leases && pdflatex leases && bibtex leases && pdflatex leases && pdflatex leases
