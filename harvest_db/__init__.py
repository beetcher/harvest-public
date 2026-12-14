"""Harvest's own database (order 008): ChatGPT zip -> ~/HarvestLibrary/harvest.db -> chunks (harvest-derived.db) -> local vectors -> search.

Commands: `python -m harvest_db.import_zip`, `python -m harvest_db.embed`, `python -m harvest_db.search`,
`python -m harvest_db.library` (order 010: one-time move of data/harvest.db into the library),
`python -m harvest_db.recipes --retire NAME` (order 013: remove a retired recipe's derived rows).
Never touches map.db or archive.db.
"""
