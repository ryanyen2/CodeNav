"""Block kinds beyond heading and prose (docs/kinds.md). Importing this registers the shipped kinds."""
from codoc.kinds import builtins
from codoc.kinds.kind import Kind, LiftContext, LowerContext, get, kinds, plain, register

builtins.register_all()

__all__ = ["Kind", "LiftContext", "LowerContext", "get", "kinds", "plain", "register"]
