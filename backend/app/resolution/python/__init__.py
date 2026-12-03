"""Python reference resolution (Step 3, design doc 08, section 4)."""
from ..types import register_reasons

# Reason codes only Python has (relative imports and namespace packages); the shared vocabulary lives in types.py.
register_reasons("python", ("relative_beyond_root", "namespace_package"))
