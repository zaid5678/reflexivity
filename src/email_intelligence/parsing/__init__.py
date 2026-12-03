"""Parsing: split each source document into message segments and parse their headers.

Owns: dash-only segment separators (29 or 41 dashes in the supplied corpus),
export-style FROM/TO/SUBJECT headers, Outlook and Lotus Notes variants, RFC 822,
wrapped recipient lists, quoted-printable repair, loose dates, and attachment
references. Every parsed field keeps character offsets.
Must not: decide who a person is (see entities) or whether two messages are the same
(see deduplication).

Not implemented yet.
"""
