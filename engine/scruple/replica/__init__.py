"""Replica finance apps for computer-use agents, graded by the ledger underneath.

`create_replica_app("ap")` serves Ledgerline, an accounts-payable app whose every page
view and form is a tool call on a `scruple.labs` episode. See docs/REPLICA.md.
"""

from scruple.replica.app import create_replica_app
from scruple.replica.session import ReplicaError, ReplicaSession, SessionStore

__all__ = ["ReplicaError", "ReplicaSession", "SessionStore", "create_replica_app"]
