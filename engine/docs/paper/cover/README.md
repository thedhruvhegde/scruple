# Pricing a Guarantee Before the First Loss

Preprint, January 1, 2027. Everything in it is simulated. Nobody is offered cover.

- `cover.tex`, `cover.bib`, `cover.pdf`: the paper
- `data/extra.json`: runs made only for the paper, by `extra.py` (a few minutes). The rest come from `results/cover/`, by `python -m scruple.cover.experiments all`
- `make_numbers.py`: writes every number, table row and curve into `generated/`

From `engine/`, with the environment active and LaTeX installed:

    python docs/paper/cover/extra.py
    python docs/paper/cover/make_numbers.py
    cd docs/paper/cover && pdflatex cover && bibtex cover && pdflatex cover && pdflatex cover
