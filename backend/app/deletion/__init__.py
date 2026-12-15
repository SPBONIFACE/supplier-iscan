"""Deletion of a profile and of all the organisation's profile data (spec F7, Data protection;
#43).

- `data_classes`: the one Data-class list, read by both deletion functions and by the
  completeness scan of the tests (`tests/deletion/completeness.py`).
- `service`: `delete_profile` and `delete_organisation_data`, callable from a job without an HTTP
  request (end of access, retention #45), idempotent, each returning its counts per data class.
- `job`: the queue job that runs an organisation-wide request (`DataDeletionRequest`).
- `pending`: the refusal of new work while an organisation-wide deletion is pending.
- `routes`: the `/organisation/data-deletion` endpoints (`DELETE /runs/{id}` is with the runs).
"""
