# Spending at Machine Speed: budget leases for agent micropayments

Preprint, January 1, 2027. No real money moved in any experiment.

- `leases.tex`, `leases.bib`, `leases.pdf`: the paper
- `data/`: every result the paper uses. `load`, `kill`, `planted`, `empty` and `stale` come from `experiments.py`. `million*`, `model_check` and `sizing` are copies of the files in `results/leases/`
- `runs.sh`: the timed runs, about 40 minutes. They add to `data/load.json`, so delete that first
- `make_numbers.py`: writes every measured number, table row and curve into `generated/`

From `engine/`, with the environment active, LaTeX and PostgreSQL installed:

    for x in kill planted empty stale; do python docs/paper/leases/experiments.py $x; done
    rm docs/paper/leases/data/load.json && sh docs/paper/leases/runs.sh
    python docs/paper/leases/make_numbers.py
    cd docs/paper/leases && pdflatex leases && bibtex leases && pdflatex leases && pdflatex leases
