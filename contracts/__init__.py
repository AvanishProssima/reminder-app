"""Versioned, frozen contracts for the Reminder App and its collaborators.

Contracts are immutable per version. A change creates a new `vN`, never edits a
published one. Everything downstream — the evaluator, reconcile, Temporal
workflows, and test doubles — is typed against these.
"""
