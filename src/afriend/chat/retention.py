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


def handle(ctx: Context) -> Fields:
    cutoff = ctx.now - ctx.fields["older_than"] * 86400
    db = ctx.db
    db.execute("CREATE TEMP TABLE prune_threads(thread TEXT PRIMARY KEY)")
    db.execute(_CANDIDATES, (cutoff, ctx.now - RETENTION, ctx.now, ctx.now))
    db.execute(_KEEP_GROUPS)
    (count,) = db.execute("SELECT COUNT(*) FROM prune_threads").fetchone()
    if not ctx.fields.get("confirm"):
        return {"eligible": count, "deleted": 0}
    db.execute("""DELETE FROM reviews WHERE request_id IN (
                  SELECT id FROM requests WHERE thread IN (SELECT thread FROM prune_threads))""")
    db.execute("""DELETE FROM review_groups WHERE NOT EXISTS (
                  SELECT 1 FROM reviews WHERE group_id=review_groups.id)""")
    db.execute("DELETE FROM requests WHERE thread IN (SELECT thread FROM prune_threads)")
    db.execute("DELETE FROM events WHERE thread IN (SELECT thread FROM prune_threads)")
    db.execute("DELETE FROM retries WHERE expires<=?", (ctx.now,))
    return {"eligible": count, "deleted": count}
