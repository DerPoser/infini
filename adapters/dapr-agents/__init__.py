# ruff: noqa: N999  # The registry directory must match the dapr-agents engine ID.
"""INFINI entry point for the Dapr Agents tool adapter."""
from infini.dapr_adapter import DaprAgentsAdapter

ADAPTER = DaprAgentsAdapter
