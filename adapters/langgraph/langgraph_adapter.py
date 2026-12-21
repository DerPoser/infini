"""Compatibility imports for source checkouts and older adapter clients."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cli" / "src"))

from infini.langgraph_adapter import LangGraphAdapter, run_with_langgraph  # noqa: E402

__all__ = ["LangGraphAdapter", "run_with_langgraph"]
