"""How calls to Catalyst can fail, in the terms the importer cares about."""


class StoreError(Exception):
    """A failure that needs a person: permissions, a missing table, a wrong column name."""


class Unavailable(StoreError):
    """No clear answer. The call may or may not have taken effect."""


class Duplicate(StoreError):
    """A unique value in the request is already in the table."""


class Refused(StoreError):
    """Data Store did not accept the values."""


class SourceChanged(StoreError):
    """The CSV was replaced while it was being read."""


class Overtaken(StoreError):
    """Another run of the same import saved this step first."""
