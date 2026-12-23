"""Prune whole expired conversations, keeping each review group intact."""

from .common import RETENTION, Context, Fields

# All operations run on a fresh connection under the service's write lock.
# Materialize eligibility once so each delete uses the same snapshot.
_CANDIDATES = """
INSERT INTO prune_threads
SELECT thread FROM events
GROUP BY thread
HAVING MAX(created) < ? AND MAX(created) <= ? AND MAX(expires) <= ?
 AND NOT EXISTS (
   SELECT 1 FROM requests r WHERE r.thread=events.thread AND r.deadline>?
    AND r.state IN ('pending','active','stop_requested'))
"""

# A report must not lose reviewers, even when only one thread got a recent reply.
_KEEP_GROUPS = """
DELETE FROM prune_threads WHERE thread IN (
    SELECT r.thread FROM requests r JOIN reviews v ON v.request_id=r.id
    WHERE v.group_id IN (
        SELECT v.group_id FROM requests r JOIN reviews v ON v.request_id=r.id
        WHERE r.thread NOT IN (SELECT thread FROM prune_threads)
    )
)
"""


def _members(ctx: Context, cutoff: int) -> None:
    # Preview the same membership set as confirmation, excluding references
    # that will disappear with an eligible thread or expired retry.
    ctx.db.execute(
        """CREATE TEMP TABLE prune_members AS
           WITH retained(id) AS (
             SELECT sender FROM events WHERE thread NOT IN prune_threads
             UNION SELECT i.recipient FROM inbox i JOIN events e ON i.event=e.seq
               WHERE e.thread NOT IN prune_threads
             UNION SELECT sender FROM requests WHERE thread NOT IN prune_threads
             UNION SELECT recipient FROM requests WHERE thread NOT IN prune_threads
             UNION SELECT sender FROM retries WHERE expires>?
           )
           SELECT id FROM members WHERE seen <= ? AND seen < ? AND id NOT IN retained""",
        (ctx.now, ctx.now - RETENTION, cutoff),
    )
    ctx.db.execute("""CREATE TEMP TABLE prune_rooms AS SELECT id FROM rooms WHERE id NOT IN
                      (SELECT room FROM members WHERE id NOT IN prune_members)""")


def handle(ctx: Context) -> Fields:
    cutoff = ctx.now - ctx.fields["older_than"] * 86400
    db = ctx.db
    db.execute("CREATE TEMP TABLE prune_threads(thread TEXT PRIMARY KEY)")
    db.execute(_CANDIDATES, (cutoff, ctx.now - RETENTION, ctx.now, ctx.now))
    db.execute(_KEEP_GROUPS)
    _members(ctx, cutoff)
    counts = {
        kind: db.execute(f"SELECT COUNT(*) FROM prune_{kind}").fetchone()[0]
        for kind in ("threads", "members", "rooms")
    }
    summary = {
        label + suffix: count if label == "eligible" or ctx.fields.get("confirm") else 0
        for label in ("eligible", "deleted")
        for suffix, count in (
            ("", counts["threads"]),
            ("_members", counts["members"]),
            ("_rooms", counts["rooms"]),
        )
    }
    if not ctx.fields.get("confirm"):
        return summary
    db.execute("""DELETE FROM reviews WHERE request_id IN (
                  SELECT id FROM requests WHERE thread IN (SELECT thread FROM prune_threads))""")
    db.execute("""DELETE FROM review_groups WHERE NOT EXISTS (
                  SELECT 1 FROM reviews WHERE group_id=review_groups.id)""")
    db.execute("DELETE FROM requests WHERE thread IN (SELECT thread FROM prune_threads)")
    db.execute("DELETE FROM events WHERE thread IN (SELECT thread FROM prune_threads)")
    db.execute("DELETE FROM retries WHERE expires<=?", (ctx.now,))
    db.execute("DELETE FROM members WHERE id IN prune_members")
    db.execute("DELETE FROM rooms WHERE id IN prune_rooms")
    return summary
