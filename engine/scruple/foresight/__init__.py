"""Foresight: predict whether a payment is wrong before it is sent.

A research package. `snapshots` plays the checkout simulator up to the moment of payment
and labels each payment with the simulator's exact answer. `model` is a small network over
pieces of evidence. `experiment` trains it with one kind of mistake left out and measures
whether it catches that kind anyway, next to fixed rules.
"""
