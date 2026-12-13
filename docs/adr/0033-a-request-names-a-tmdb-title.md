# A Request names a TMDb title, with releases from every Indexer

ADR-0028 made a Request name a Tracker Film, built from the Tracker Catalogues, and kept the Wish for a film no Tracker holds. ADR-0030 did the same for series and their seasons. Once releases come from every Indexer (ADR-0032), a Catalogue no longer bounds what can be found, and households coming from Seerr or Ombi expect to ask for anything TMDb knows (#275).

A **Request** now names a TMDb film, or a TMDb series and its seasons. The Wish merges into it: a title no Indexer holds yet is still a Request, which waits until the Approver finds a release or a follow does. The Approver's release picker merges c411 Catalogue releases with a live search of every other Indexer, pre-selected by ReleaseScore as before. Quotas, shared Requests, Season Requests, Household Asks, Age Ratings and the rule that Members never see release names, sizes or sources are unchanged. Tracker Films and Tracker Series stay as c411's browsable shelves in Médias.

Existing pending Wishes become Requests on upgrade, keyed by their TMDb id where they have one, else by title and year.

## Considered Options

- **Keep Tracker Films for Requests and let only Wishes use other Indexers**: rejected; two paths for the same ask, and the Approver would search twice.

## Consequences

This amends ADR-0028 and ADR-0030. The `requests` film key becomes a TMDb key that may have no Catalogue release. The glossary drops Wish as a separate term.
