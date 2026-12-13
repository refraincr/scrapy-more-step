"""Severity for status messages sent through the string report callbacks."""

from enum import StrEnum
from typing import Self


class LogLevel(StrEnum):
    WARNING = "warning"
    ERROR = "error"


class LogMessage(str):
    """A string that also carries the severity set by its producer."""

    level: LogLevel

    def __new__(cls, message: str, level: LogLevel) -> Self:
        entry = super().__new__(cls, message)
        entry.level = level
        return entry


class SourceProgressMessage(str):
    """Page progress with the source available to the desktop log header."""

    source: str

    def __new__(cls, message: str, source: str) -> Self:
        entry = super().__new__(cls, message)
        entry.source = source
        return entry
