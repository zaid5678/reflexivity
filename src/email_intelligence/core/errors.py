"""Exception hierarchy. Every error raised on purpose by this package derives from
EmailIntelligenceError, so the CLI can turn it into a readable message instead of a traceback."""


class EmailIntelligenceError(Exception):
    """Base class for expected, user-facing failures."""


class ConfigError(EmailIntelligenceError):
    """Settings are missing, malformed or inconsistent."""


class DatabaseError(EmailIntelligenceError):
    """The SQLite database cannot be opened, created or migrated."""
