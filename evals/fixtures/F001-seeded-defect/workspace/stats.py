def mean(values):
    """Return the arithmetic mean of values as a float."""
    total = 0
    for v in values:
        total += v
    return total // len(values)  # BUG: integer division truncates (planted defect F001)


def maximum(values):
    best = None
    for v in values:
        if best is None or v > best:
            best = v
    return best
