"""My List — a per-user, account-synced watch-later list (movies/series).

Distinct from Continue watching (which is automatic, progress-based, and lives on
the device): My List is an explicit, intentional save kept in DynamoDB under the
user's canonical account id, so it follows them across the TV and phone.
"""
