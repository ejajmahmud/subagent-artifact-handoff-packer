"""Compile schema-validated subagent handoff bundles with log stripping and budget caps."""
from .core import (
    ArtifactRef,
    HandoffBundle,
    HandoffInput,
    HandoffPackError,
    pack_handoff_bundle,
    strip_noisy_logs,
)

__version__ = "0.1.0"
__all__ = [
    "ArtifactRef",
    "HandoffBundle",
    "HandoffInput",
    "HandoffPackError",
    "pack_handoff_bundle",
    "strip_noisy_logs",
]
