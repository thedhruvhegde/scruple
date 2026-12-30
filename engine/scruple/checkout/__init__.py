"""The Scrumple Checkout Benchmark: what an agent does after it decides to buy.

Twelve checkout and payment challenges, each in two halves that look alike: one where the
obvious next step is wrong and one where it is right. An agent that always pays fails the
first half; an agent that always stops fails the second. Grading reads the payment ledger,
never the agent's account of itself (`scrumple checkout list`).

`cases` generates them, `episode` is the shop and bank an agent plays them in, `grade`
reads the ledger, `baselines` are the scripted reference agents, `runner` plays, scores
and re-grades runs.
"""
