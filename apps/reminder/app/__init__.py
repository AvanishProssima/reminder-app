"""Reminder App microservice — service package.

Lands in M1. Production-shaped from the start: governed capabilities, audit/event
outbox that commits atomically with business state, structured opaque-ID logging,
and explicit invocation-token validation at the boundary.
"""
