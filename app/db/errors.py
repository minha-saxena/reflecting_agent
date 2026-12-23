class QueryError(Exception):
    """The query itself failed (syntax, safety, timeout). Fed back to the agent to fix."""


class DatabaseUnavailableError(Exception):
    """The database can't be reached. Not the query's fault — surfaced to the client as 503."""
