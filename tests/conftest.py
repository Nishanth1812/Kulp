import os

# Tests must never send traces anywhere, whatever is set on this machine.
os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
