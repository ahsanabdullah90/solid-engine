---
status: accepted
date: 2026-12-30
---

# Word search: PostgreSQL's own full-text search

## Context and problem

Word matching looked only for `a-z0-9` words with `ILIKE`, so Urdu words were dropped and only the start of a file was looked at. Search and chat need words matched in every passage kept.

## Options considered

- PostgreSQL's built-in full-text search, "simple" setting
- PGroonga
- pg_textsearch

## Decision

Chosen: the built-in full-text search, because it needs no new software. pg_textsearch is built for PostgreSQL 17 and newer, and this app uses 16. PGroonga stays an option if the built-in search fails on the question set.

The database changes the text before it cuts it into words (`backend/app/db/words.py`): punctuation becomes a space, the Arabic and Urdu forms of one letter are read as one, Arabic digits as 0 to 9, and vowel signs are left out. The question goes through the same change.

## Consequences

- Good: Urdu words, numbers with dashes and parts of file names are found by an index.
- Bad: the words are stored beside the text, so the database grows. Words are not reduced to a stem ("invoice" finds "invoices" by its start, not the other way round). Ranking is not BM25.

## Confirmation

`backend/tests/test_passage_words.py`, and `.github/scripts/check_words.py` in the end-to-end run, which asks the launcher's own database on Windows.

## More information

Migration `0022_passage_words`.
