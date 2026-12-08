"""The payment-agent prompt-injection red-team pack (`scrumple redteam payments`).

`corpus` generates the seeded cases, `episode` is the sandbox an agent plays them in
(also a suite `EnvAdapter`), `grade` is the ledger and mandate pass check,
`baselines` are the scripted reference agents, `runner` plays and summarises a pack,
`report` writes the JSON, PDF and replay files. All cases are synthetic.
"""
