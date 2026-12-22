"""Who may judge what, and what they were told the others said.

The rules a cross-examination round applies before and after dispatch, kept
apart from the loop that drives it: deciding which claims a judge is allowed
to rule on, recording which judges did not report, and assembling the prior
verdicts a judge is shown. Reading a judge's output into verdicts lives in
`judgeanswer`, because judging recovery reruns it on a captured answer.

Every one of these enforces a blind-judging or quorum rule and none of them
needs the round loop to do it, which is why they are testable on their own.

Split out of crossexam.py, which had grown past the then-current line cap.
"""

from .. import verdicts as vd
from ..adapters import FriendSpec, friend_key
from ..ledger import Claim, Verdict


def _slice_for(spec: FriendSpec, contested: list[Claim]) -> list[Claim]:
    """The claims this friend may judge: everything contested it did not
    originate. An empty slice means this friend wrote every claim
    still open, and it is simply not dispatched this round."""
    key = friend_key(spec)
    return [claim for claim in contested if key not in claim.origin]


def _never_reported(missing: dict[str, set[str]], spec: FriendSpec, claims: list[Claim]) -> None:
    """Record `spec` as a judge that did not report on `claims` this round."""
    for claim in claims:
        missing.setdefault(claim.id, set()).add(friend_key(spec))


def _prior_verdicts_by_claim(
    all_verdicts: list[Verdict],
    claim_ids: set[str],
    exclude_judge: str | None = None,
) -> dict[str, list[Verdict]]:
    """One verdict per judge per claim -- `latest_per_judge`, the same
    reduction `state_for` and `verdict_set_signature` apply.

    Blind rendering strips the judge and carries no round, so two verdicts from one
    judge render as two anonymous reviewers: from round 4 a judge weighing
    "what did the others conclude" reads a consensus that does not exist.
    The file's own comment listed the three sites already fixed; this was
    the fourth.

    `exclude_judge` drops the recipient's own verdicts, and is the fifth. One
    result used to be built per round and handed to every judge, so a judge
    read its OWN earlier opinion back as an anonymous reviewer -- blind rendering
    having stripped the name that would have given it away. That is worse than
    leaking identity: it manufactures corroboration in the direction each
    judge already leans, which is the consensus blind presentation exists to
    prevent. A claim left with nothing but the recipient's own verdict drops
    out entirely rather than arriving as an empty block, which would read as
    "the others said nothing" when in truth nobody else has spoken yet."""
    prior: dict[str, list[Verdict]] = {}
    for verdict in all_verdicts:
        if verdict.claim_id not in claim_ids:
            continue
        if exclude_judge is not None and verdict.judge == exclude_judge:
            continue
        prior.setdefault(verdict.claim_id, []).append(verdict)
    return {cid: vd.latest_per_judge(cast) for cid, cast in prior.items() if cast}
