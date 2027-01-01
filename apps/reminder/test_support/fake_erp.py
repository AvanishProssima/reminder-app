"""In-process stand-in for the ERP App's live revalidation capability.

Holds the current source-of-truth projections and answers ``revalidate`` with a fresh
copy of each requested subject. A test can change or delete a subject between
scheduling and firing to exercise the revalidation fence (ADR 0031).
"""

from __future__ import annotations

from contracts.v1.delivery import RevalidatedSubject
from contracts.v1.identifiers import ResourceReference

Key = tuple[str, str, str]


def _key(subject: ResourceReference) -> Key:
    return (subject.installation_id, subject.resource_type, subject.resource_id)


class SubjectUnavailable(Exception):
    """The ERP App no longer knows this subject (deleted, or access withdrawn)."""


class FakeErp:
    def __init__(self) -> None:
        self._subjects: dict[Key, RevalidatedSubject] = {}

    def put(self, subject: RevalidatedSubject) -> None:
        self._subjects[_key(subject.subject)] = subject.model_copy(deep=True)

    def remove(self, subject: ResourceReference) -> None:
        self._subjects.pop(_key(subject), None)

    async def revalidate(self, subject: ResourceReference) -> RevalidatedSubject:
        """Effect-free live read. Raises ``SubjectUnavailable`` for an unknown subject."""
        found = self._subjects.get(_key(subject))
        if found is None:
            raise SubjectUnavailable(f"{subject.resource_type}/{subject.resource_id} is gone")
        return found.model_copy(deep=True)
