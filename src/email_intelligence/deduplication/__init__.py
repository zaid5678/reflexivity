"""Deduplication: decide which message segments are the same underlying email.

Owns: exact and near-duplicate matching across documents, independent of how the
sender is written (an outer message in one inbox reappears as an embedded message
in another). Records duplicate groups; never deletes evidence.

Not implemented yet.
"""
