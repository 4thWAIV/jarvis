"""MongoDB: the client, the collections, idempotent index initialization and
the installation's stable server ID.

Collections
  installation           one document, `_id: "installation"`: server ID
  team                   one document, `_id: "team"`: the team and its roster,
                         and its network account key once made
  sessions               product sessions, by SHA-256 of the credential
  oauth_states           one-use GitHub login transactions
  device_authorizations  ten-minute device pairing transactions
  audit                  administrative history (kept AUDIT_DAYS)
  network_nodes          each JARVIS backend's current record, by node ID
                         (removed network.NODE_PURGE_AFTER after its last update)
  network_meta           one document, `_id: "network"`: the snapshot revision
  messages               accepted human messages, immutable (messaging.py)
  message_receipts       each recipient's received/read facts per message
  message_work           each owner's work state per conversation
  message_announcements  the announcement lease per recipient and message
  messaging_nodes        node ids bound to their member for good
  message_sync           sync continuations, by digest (TTL)
  attachment_staging     file staging records (attachment_storage.py)
  attachment_attempts    each upload attempt of a file
  attachment_recovery    the fenced lease of the recovery worker
  attachment_bytes.*     the files' bytes (GridFS)
  github_app             the registered GitHub App, credentials sealed
  github_repos           the watched repositories, by GitHub repository ID
  github_runs            each run with its jobs and steps (github_store.py)
  github_pulls           each pull request
  github_checks          every check result for one commit
  github_releases        each release
  github_changes         the change log JARVIS follows (TTL one hour)
  github_meta            the newest change sequence; runs cut to the cap
  github_deliveries      webhook deliveries already reduced (TTL 7 days)
  github_redeliveries    deliveries GitHub was asked to send again (TTL 7 days)
  github_mergeable       pull requests waiting for GitHub's mergeable answer
  github_worker          the reconciliation worker's lease
  github_logs            each finished job's kept log: size, when last used (github_details.py)
  github_logs.*          the logs' bytes (GridFS), evicted least recently used

TTL indexes only clean up. Every reader compares expiry timestamps itself,
because TTL deletion runs about once a minute.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from pymongo import ASCENDING, AsyncMongoClient, WriteConcern
from pymongo.asynchronous.database import AsyncDatabase

from teamserver import attachment_storage, clock, messaging
from teamserver.github_models import CHANGES_KEEP_SEC

SCHEMA_VERSION = 1
AUDIT_DAYS = 90
DELIVERIES_KEEP_DAYS = 7
# Expired transactions are kept a day past their use window so that an
# exchange after expiry reads "expired" rather than "unknown".
TRANSACTION_PURGE_AFTER = timedelta(days=1)

INSTALLATION_ID = "installation"
TEAM_ID = "team"


def connect(uri: str) -> AsyncMongoClient:
    return AsyncMongoClient(
        uri,
        appname="jarvis-team-server",
        tz_aware=True,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        timeoutMS=10000,
        retryWrites=True,
    )


def database(client: AsyncMongoClient, name: str) -> AsyncDatabase:
    return client.get_database(name, write_concern=WriteConcern(w="majority"))


async def init(db: AsyncDatabase) -> str:
    """Create indexes and the installation document. Idempotent; returns the
    server ID."""
    await db.sessions.create_index([("expires_at", ASCENDING)],
                                   expireAfterSeconds=0, name="ttl_expires")
    await db.sessions.create_index([("github_id", ASCENDING)], name="by_member")
    await db.oauth_states.create_index([("purge_at", ASCENDING)],
                                       expireAfterSeconds=0, name="ttl_purge")
    await db.device_authorizations.create_index(
        [("purge_at", ASCENDING)], expireAfterSeconds=0, name="ttl_purge")
    await db.device_authorizations.create_index(
        [("poll_hash", ASCENDING)], unique=True, name="poll_hash_unique")
    await db.device_authorizations.create_index(
        [("user_code", ASCENDING)], unique=True, name="user_code_unique")
    await db.github_app_states.create_index([("purge_at", ASCENDING)],
                                            expireAfterSeconds=0, name="ttl_purge")
    await db.github_repos.create_index([("full_name_lower", ASCENDING)],
                                       unique=True, name="full_name_unique")
    await db.github_runs.create_index([("repo_id", ASCENDING), ("updated_at", ASCENDING)],
                                      name="by_repo")
    await db.github_pulls.create_index([("repo_id", ASCENDING), ("state", ASCENDING)],
                                       name="by_repo_state")
    await db.github_checks.create_index([("repo_id", ASCENDING)], name="by_repo")
    await db.github_releases.create_index([("repo_id", ASCENDING)], name="by_repo")
    await db.github_mergeable.create_index([("next_at", ASCENDING)], name="by_due")
    await db.github_logs.create_index([("last_used_at", ASCENDING)], name="by_last_used")
    await db.github_logs.create_index([("repo_id", ASCENDING)], name="by_repo")
    await db.github_changes.create_index([("at", ASCENDING)],
                                         expireAfterSeconds=CHANGES_KEEP_SEC,
                                         name="ttl_changes")
    await db.github_deliveries.create_index([("at", ASCENDING)],
                                            expireAfterSeconds=DELIVERIES_KEEP_DAYS * 86400,
                                            name="ttl_deliveries")
    await db.github_redeliveries.create_index([("at", ASCENDING)],
                                              expireAfterSeconds=DELIVERIES_KEEP_DAYS * 86400,
                                              name="ttl_redeliveries")
    await db.audit.create_index([("at", ASCENDING)],
                                expireAfterSeconds=AUDIT_DAYS * 86400,
                                name="ttl_audit")
    await db.network_nodes.create_index([("owner_github_id", ASCENDING)],
                                        name="by_owner")
    await db.network_nodes.create_index([("purge_at", ASCENDING)],
                                        expireAfterSeconds=0, name="ttl_purge")
    await messaging.ensure_indexes(db)
    await attachment_storage.init(db)
    await db.installation.update_one(
        {"_id": INSTALLATION_ID},
        {"$setOnInsert": {"server_id": str(uuid.uuid4()),
                          "schema_version": SCHEMA_VERSION,
                          "created_at": clock.now()}},
        upsert=True)
    doc = await db.installation.find_one({"_id": INSTALLATION_ID})
    return doc["server_id"]
