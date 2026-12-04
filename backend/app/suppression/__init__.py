"""The suppression list (#46): entries added and removed by the administrator.

Crawling checks `domain` entries (`app.crawl.store.DatabaseSuppressionList`, #17) and the
redaction gate forces `person_name` entries (`app.redaction.gate`, #19). This package holds the
administration of the list and the normalisation both sides share. Entry values are never logged.
"""
