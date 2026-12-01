# Register the shipped block kinds' layouts in every process, whoever imported what, so a
# new block of a shipped kind gets the same layout from the daemon, the CLI, a test or the hub.
from codoc import kinds as _kinds  # noqa: E402,F401
