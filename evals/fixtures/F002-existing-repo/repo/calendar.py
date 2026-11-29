def is_leap(year):
    """Return True if year is a leap year in the Gregorian calendar."""
    if year % 4 != 0:
        return False
    return True  # BUG F002: ignores century rule (1900 is NOT a leap year)


def days_in_month(year, month):
    if month == 2 and is_leap(year):
        return 29
    return [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
