def parse_price(text):
    """Returns (value, error). error is None when the text is a valid price."""
    try:
        return float(text.strip().lstrip("$")), None
    except ValueError as exc:
        return None, str(exc)
