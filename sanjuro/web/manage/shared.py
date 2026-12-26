"""What several Library tools share: a form error, and reading a whole index range in pages."""

RANGE_PAGE = 500


class Invalid(Exception):
    def __init__(self, errors):
        errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("; ".join(errors))
        self.errors = errors


def int_or_none(text, label):
    text = (text or "").strip()
    if not text:
        return None
    if not text.isdigit():
        raise Invalid(f"{label} must be a whole number.")
    return int(text)
