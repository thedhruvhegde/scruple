---
description: Put the Scrumple check in front of a payment tool in this repository and test it
argument-hint: [path to the app, default the current directory]
---

Follow the `scrumple-payments` skill for the code in `$ARGUMENTS` (with no argument, the
current directory).

Show the change before you make it, and wait for the user to agree. Stop after the tests.
The tests use synthetic payments and a simulated rail: no money moves, and the body of the
user's payment function never runs.
