"""
Reference resolution: turns raw extracted references into evidence-backed links between repository facts.

Design: docs/08_Reference_Resolution_Design.md. A language resolver is a pure library over an immutable
`LayerView` (no database, no I/O, never executes repository code); `loader` builds a view from the database,
`sink` writes results back, `service` ties them together.
"""
