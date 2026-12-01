"""The code side, read without the document: tree-sitter chunks, the cocoindex/LanceDB chunk index, the
dependency graph and git facts (docs/architecture.md). Everything here is derived and can be rebuilt."""
import os

# lancedb reads LANCEDB_LOG once, when it first loads, which is always through this package. Every first
# index warns that its table does not exist yet; other warnings and errors still print. A user's value wins.
os.environ.setdefault("LANCEDB_LOG", "warn,lance::dataset::write::insert=error")

# cocoindex sends usage events to its maintainers unless this is set; a user's value wins.
os.environ.setdefault("COCOINDEX_DISABLE_USAGE_TRACKING", "1")
