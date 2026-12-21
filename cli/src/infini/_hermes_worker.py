"""One text turn in a fresh Hermes profile. Invoked by infini.hermes only."""

import json
import os
import sys
from contextlib import redirect_stdout


def main():
    with redirect_stdout(sys.stderr):
        from run_agent import AIAgent

        agent = AIAgent(
            provider="custom",
            api_mode="chat_completions",
            model=os.environ["INFINI_HERMES_MODEL"],
            base_url=os.environ["INFINI_HERMES_BASE_URL"],
            api_key="no-key-required",
            enabled_toolsets=[],
            skip_context_files=True,
            skip_memory=True,
            quiet_mode=True,
            max_iterations=1,
            platform="cli",
        )
        try:
            if agent.tools:
                raise RuntimeError("Hermes unexpectedly enabled tools")
            result = agent.run_conversation(sys.stdin.buffer.read().decode("utf-8"))
        finally:
            agent.close()

    # Some provider errors populate final_response with an error message.
    if result.get("completed") is not True or any(
        result.get(flag) for flag in ("failed", "partial", "interrupted")
    ):
        raise RuntimeError("Hermes did not complete the turn")
    print(
        json.dumps(
            {
                "output": result.get("final_response"),
                "tokens_in": result.get("input_tokens"),
                "tokens_out": result.get("output_tokens"),
                "dollars": result.get("estimated_cost_usd") or 0,
                "cost_status": result.get("cost_status", "unknown"),
            },
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
