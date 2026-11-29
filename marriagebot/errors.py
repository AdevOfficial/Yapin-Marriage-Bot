"""Domain errors that map to friendly bot replies."""

from __future__ import annotations


class MarriageError(Exception):
    """Base class for expected marriage-rule failures."""


class AlreadyMarried(MarriageError):
    pass


class NoMarriage(MarriageError):
    pass


class NotMarriageMember(MarriageError):
    pass


class ProposalConflict(MarriageError):
    pass


class NoPendingProposal(MarriageError):
    pass


class ProposalNotFound(MarriageError):
    pass


class ProposalInactive(MarriageError):
    pass


class ProposalExpired(MarriageError):
    pass


class NotProposalTarget(MarriageError):
    pass


class NotProposalProposer(MarriageError):
    pass


class GiftLimitReached(MarriageError):
    pass
