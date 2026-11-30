"""Checks shared by request-facing service validators."""
import re


_SURROGATE = re.compile(r'[\ud800-\udfff]')


def has_surrogate(value):
    return _SURROGATE.search(value) is not None
