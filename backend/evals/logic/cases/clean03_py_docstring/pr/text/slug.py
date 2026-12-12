import re

def slugify(title):
    """URL-safe slug: lower case, runs of other characters become one hyphen, no hyphen at either end."""
    s = re.sub(r"[^a-z0-9]+", "-", title.lower())   # one pass replaces every run
    return s.strip("-")
