# Supplier iScan: Functional Specification

Product behaviour of Supplier iScan: what it does, for whom, and how each feature is checked. Every acceptance
criterion below is meant to be verifiable by looking at the running application.

## Roles

- **Member:** a person in an organisation workspace who builds, reviews and compares supplier profiles.
- **Administrator:** runs an instance. Creates organisations, sets limits and provider configuration, sees usage and
  cost, never the content of an organisation's profiles.
- **Visitor:** opens the public demo without an account.

## User flows

### Flow 1: A member builds and reviews a supplier profile
1. The member opens an invitation link, sets a password, and lands in their organisation's workspace.
2. They choose the language (English or French) and start a new profile by typing a supplier name, optionally with hints (website, country, sector).
3. The identity agent searches public registries and presents the most likely company. The member confirms it, or corrects it in chat ("no, the French subsidiary"; "their site is …"). After confirmation, a structured identity record is stored (F1).
4. A profile run starts in the background. The screen shows progress by stage (identity → collection → extraction → assessment) and the organisation's remaining quota.
5. The worker collects evidence (F2), extracts the profile fields with verified quotes (F3), and drafts the assessment (F8).
6. The member reviews the supplier card in a side panel: approves or corrects each fact (F4) and each assessment statement, recommendations included (F8). They may enter buyer context to have the recommendations redrafted for their own situation.
7. The member ticks two or more profiles from their organisation's previous runs and opens the side-by-side comparison (F5).
8. The member downloads the card or the comparison as PDF (F9).

### Flow 2: An administrator onboards an organisation
1. The administrator creates an organisation and a first single-use invitation for the person who will accept the instance's terms on the organisation's behalf.
2. That person identifies the organisation's legal entity, chooses the document language, downloads the terms documents, ticks an unticked box confirming their authority, and confirms. Only then is the organisation activated.
3. Further members are invited up to the configured seat limit; each accepts the individual account-use rules.
4. The administrator sees, per organisation: members, profiles used against the quota, access end date, LLM cost and errors. Never supplier names or profile content.

### Flow 3: A visitor explores the demo
1. A visitor opens the public URL and chooses "Explore the demo" (no account).
2. They browse a fixed set of pre-built demo profiles, the comparison and the PDF export, with the AI assessment drafts and a visible disclaimer.
3. Actions that would trigger an LLM call (new profile, re-run) are disabled with an explanation.

### Flow 4: Self-hosting
1. A developer clones the repository, copies the example environment file, sets their own provider API keys and starts everything with one command.
2. A single local administrator account is created on first start; limits are configurable and off by default.

## Features

### F1: Confirm supplier identity
**Description:** a conversational agent turns a supplier name and optional hints into a confirmed identity record. Candidates come from public registries (Wikidata, GLEIF) and web retrieval. Hints change the ranking and never exclude a candidate. The website hint, once it responds, is also kept: a candidate without a website shows it as given by the buyer, and at confirmation it becomes the entity's website or, when it belongs to the entity's group, the group's website. The member can always fall back to entering the website directly.

**Acceptance criteria**
- [ ] Given a name with several homonyms, the agent presents the top candidate with name, website, country, sector and a one-line description, and offers the other candidates on request.
- [ ] When the proposed candidate has an LEI, its ultimate parent (else direct parent) is read from GLEIF: when it is another entity the proposal shows "Part of group: <legal name>, <city>, <country>" and the parent is added to the session's candidates (found in GLEIF) so the member can choose it. At confirmation, a candidate without an LEI gets the one of the single active GLEIF candidate of the session with the same legal name (case, accents, punctuation and legal-form suffix ignored) and the same country. A GLEIF failure changes nothing.
- [ ] At confirmation, the parent group is stored with the identity: its legal name and, when known, its website. It comes from GLEIF (another entity; the candidate's own GLEIF ultimate, else direct parent; its website when the registry gives one) or, for an entity without a website, from the buyer's website hint (next criterion). No parent: nothing is stored and the run behaves as before. A GLEIF failure changes nothing.
- [ ] Website hint (#229): once the buyer's website hint responds (checked as for "None of these, enter the website"; a host whose terms forbid automated collection is not requested), a candidate without a website shows it, labelled "Given by you". At confirmation of an entity without a website, the hint becomes the group's website when a company of the session, or the GLEIF parent, is not a natural person, has a legal name (legal form ignored) made of the first whole words of the entity's legal name, and has its website on the hint's host (or has no website and the host's first label is that name). The group's name is then the GLEIF parent's when there is one, else that company's; the group's website is the GLEIF parent's when known, else the hint; the entity keeps no website of its own. Otherwise the hint becomes the entity's website. An entity with its own website keeps it. A hint that does not respond changes nothing.
- [ ] A hint that contradicts the true company (e.g. wrong country) lowers its rank but never removes it from the candidate list.
- [ ] The member can correct the agent in free text; the agent searches again and presents a new candidate.
- [ ] "None of these, enter the website" creates an identity from the given domain, after checking that the domain responds.
- [ ] The exchange ends only when the member explicitly confirms; the stored identity record conforms to the `IdentityRecord` schema.
- [ ] After collection, the profile is flagged "identity to verify" when nothing has confirmed the identity: the confirmed company name does not appear in the collected content of its website, or the website gave no source but other sources were found (for example through the retrieval provider). A run that finds no source at all is not flagged: it ends "insufficient sources" (F2).
- [ ] If both registries are unreachable, the agent says so and offers the website fallback; no error page.
- [ ] At the first interaction, before any input, the chat states that the member is talking to an AI assistant, in the UI language, with exactly this text:
  - English: "You are talking to an AI assistant. Its role: supplier research. As AI can make mistakes, please verify the legal entity of the selected supplier and the sources provided."
  - French: "Vous échangez avec un assistant IA. Son rôle : effectuer des recherches fournisseur. L’IA pouvant faire des erreurs, veuillez vérifier l’entité légale du fournisseur sélectionné ainsi que les sources proposées."
- [ ] When the confirmed legal form is a sole trader or another natural-person business, the identity record is flagged `natural_person` (see F8, excluded uses).

### F2: Adaptive evidence collection
**Description:** a background job collects public evidence about the confirmed supplier: website pages (sitemap and link discovery), linked PDF reports, and web retrieval through the retrieval provider. When a source fails, the job changes strategy within a capped number of attempts.

**Acceptance criteria**
- [ ] For a reachable website, the job collects at least the home, about, sustainability/ESG, certifications/quality and locations pages when they exist, plus linked PDF reports up to a size limit.
- [ ] The collection ladder is: the supplier's website, then the retrieval provider, on every run that has a provider, also when the website had every page kind. The provider is asked for the page kinds still lacking, or, when none lacks, for independent sources (official registers, certification bodies, news and trade press). The retrieval step makes one request per focus, in this order: `registers` (official company, lobby or transparency registers, filed annual accounts or annual report), `certifications` (certification bodies' listings), `news` (news and trade press of the last two years), `customers` (pages naming the supplier's customers or brand partners); the focus list is `COLLECT_RETRIEVAL_FOCUSES` (an empty list keeps one request). The addresses are merged without duplicates, round-robin across focuses. When the website already gave sources, at most one retrieved address on the supplier's own domain is fetched; the other slots go to other domains (default 12 retrieved addresses tried per run, `COLLECT_MAX_RETRIEVAL_URLS`; when the website gave no source, its unused pages, `COLLECT_MAX_PAGES` minus `COLLECT_RESERVED_INDEPENDENT`, are added for other domains; the request cap, 200 requests, `COLLECT_MAX_REQUESTS`, and the website cap, 25 websites per run, `COLLECT_MAX_DOMAINS`, still bind; the cap is logged once). Within each focus the addresses are ranked: those matching a lacking page kind first, then those whose snippet names the supplier (first significant word of the legal name, case- and accent-insensitive), and inside each group those on a low-value host (business directories and phone listings, `COLLECT_LOW_VALUE_HOSTS`, comma-separated host suffixes, empty disables) last, never dropped; the snippet only ranks and is never stored. An address whose domain refuses the crawler (bot check, robots.txt, unreadable crawl rules) or closes for no answer does not count against the retrieved addresses tried; only an address that was read does. Domains whose terms forbid automated collection (`COLLECT_NEVER_CONTACT_HOSTS`, comma-separated host suffixes, default `linkedin.com,pappers.fr`, empty lists none; owner decisions 15 Nov and 25 Dec 2026) are never contacted: they are named to the retrieval provider as excluded from the first request, and an address on one of them (from the provider, a sitemap, a page, or the buyer's website) is not requested at all, with no robots.txt, TDM or page request, no source slot and no count against the website, attempt or request ceilings; one failure-log row (`not_contacted`: "Not contacted: the site's terms do not allow automated collection") per domain per run, never a statement about the supplier; an address the retrieval provider merely suggests on such a domain gets no row, since nothing was tried. A website the buyer gives in the identity chat on such a domain is not fetched either. A domain that answers with a bot check, is excluded, has unreadable crawl rules, or gives no answer after the retries on its home page or on two of its pages is not tried again in the run: one failure-log row, and the provider is asked to leave it out. When such a domain closes during retrieval and fewer than `COLLECT_RESERVED_INDEPENDENT` sources were found, the provider is asked once more without it. Part of the page budget is reserved for sources outside the supplier's website: the website crawl stores at most `COLLECT_MAX_PAGES` minus `COLLECT_RESERVED_INDEPENDENT` (default 6, never below 1) pages. A failed request is recorded and the other focuses still run; a retrieval failure does not stop the run. At most `COLLECT_RETRIEVAL_CONCURRENCY` requests (default 2, minimum 1) are in flight at the same time and the answers are merged in the configured order, whatever the order of arrival; a request refused as rate-limited (HTTP 429) is retried at most twice, after 2 s then 4 s, unless the run was stopped or its budget is exhausted.
- [ ] When the identity has a parent group (#195), the retrieval request names both, each quoted (`Legal name: "<entity>"`, `Parent group: "<group>"`, and the group's website when known), and asks for evidence about the supplier entity itself and about its group. The group's legal name is protected from the name detector like the entity's (a company name kept in the text stored and sent to a provider). The "identity to verify" notice is not raised only because the entity's name is absent from the website collected when the group's name is on it.
- [ ] When the confirmed entity has no website of its own and its parent group has one (#229), the group's website is crawled in its place as a supplier website is (key pages, sitemaps, linked PDF reports), within the same page, PDF, attempt and request limits; its pages are the group's own claim (`supplier_claim`), never the entity's own website: their facts are labelled by the Group level rules of F3 (#195), "Group level: <group name>", and they do not confirm the entity's identity (the "identity to verify" rule of an entity without a website applies).
- [ ] For each retrieved page on a site other than the supplier's own, the PDFs it links and hosts on its own host are fetched and stored as sources linked from that page, those whose address or anchor text names a financial document (annual report, annual accounts, financial statements, Jahresabschluss, Geschäftsbericht, Bilanz, comptes annuels, rapport annuel, bilan, a file named `EA` plus a year) first: at most 2 per page and `COLLECT_MAX_LINKED_PDFS` (default 3) per run; PDFs on other hosts are not followed, a PDF already stored is not fetched again, and such a PDF is never typed "Supplier's own claim" because of the link.
- [ ] A linked PDF whose file name has a whole word part (split on non-letters) among exemple(s), example(s), sample(s), specimen, modele(s) is a sample document: it is not fetched, it is logged as skipped (`not_a_page`) and it does not count against the PDF limits.
- [ ] When the confirmed identity has an LEI, one source built from GLEIF (the entity's record, its direct and ultimate parent, and the active ultimate children of the ultimate parent, at most 100) is stored first, at the address `https://search.gleif.org/#/record/<LEI>`, so the extraction reads it first; it is an official register, independent of the supplier. GLEIF unavailable or slow: the run goes on without it and the failure log says so.
- [ ] French register (owner decision, 25 Dec 2026): when that GLEIF record is a French company with a valid SIREN, one source built from the State's open company register (`recherche-entreprises.api.gouv.fr`, no key) is stored next, at the address `https://annuaire-entreprises.data.gouv.fr/entreprise/<SIREN>`: status, legal form, creation date, seat, staff band and its year, open sites, latest published turnover and net result, and the source credit its licence (Licence Ouverte 2.0) asks for. The company is found by its SIREN only, never by name. Directors' names are never requested. Nothing is requested for a natural person, and a sole trader or an entry that is not public gives no source. It is an official register, independent of the supplier. Unavailable or slow: the run goes on without it and the failure log says so.
- [ ] A retrieved address on `api.gleif.org` or `search.gleif.org` is neither requested nor logged as a failure, and takes no slot: these addresses hold no readable page, and GLEIF is read directly.
- [ ] Every fetched source is stored with its URL, fetch timestamp, content type and extracted text.
- [ ] A fetched page or PDF whose text is identical (after whitespace normalisation) to a source already kept in the run is not stored; the check runs before redaction, and the address takes no retrieval or linked-PDF slot (it still counts against the request cap).
- [ ] robots.txt is respected; requests are rate-limited per domain.
- [ ] Before crawling a domain, the job checks and records its crawl-permission signals (robots.txt, the TDM Reservation Protocol `tdm-reservation` header and `/.well-known/tdmrep.json`, the suppression list) in a `CrawlPermission` record. A domain with a reservation is not crawled, and the member sees "source excluded at the site owner's request". A robots.txt block aimed at AI crawlers by name (e.g. GPTBot, ClaudeBot, Google-Extended, CCBot, PerplexityBot) also counts as a reservation.
- [ ] The crawler identifies itself with a User-Agent that names the service and links to a contact page; it never bypasses authentication, CAPTCHA or other access controls.
- [ ] Before any text is sent to an external LLM provider, personal data is redacted: email addresses and phone numbers removed, every person's name replaced by `[…]`. Facts keep the role without the name. For an identity flagged `natural_person`, the confirmed legal name and the registry address are always redacted, whatever detection finds, before every LLM call and before storage. Only the redacted text is stored.
- [ ] Each failure (HTTP error, timeout, empty content, blocked by robots.txt) is logged with the strategy tried and the next strategy chosen; the attempt cap is enforced.
- [ ] Time bounds of collection: one address never holds the collection for more than the fetch timeout plus its retries, waits for the shared rate limit excluded; a wait between two attempts, a `Retry-After` included, is at most 10 seconds and is logged; a source's text is cut at `COLLECT_MAX_SOURCE_CHARS` (default 200,000 characters) before it is redacted and stored, because redaction takes minutes on a long text. A `429` from the retrieval provider is retried at most twice, after its `Retry-After` (capped at 30 seconds) or else a short backoff, within the run's cost and request ceilings; the retrieval requests run `COLLECT_RETRIEVAL_CONCURRENCY` (2 on the hosted instances) at a time.
- [ ] Each stage of a run (identity check, collection, extraction, assessment) logs one line with the run id, the stage, its duration in seconds and its outcome; no supplier name and no content.
- [ ] Targets resolving to private, loopback or link-local addresses are refused.
- [ ] If every strategy fails, the run ends in "insufficient sources" with the failure log visible to the member; it does not count against the quota.

### F3: Grounded extraction
**Description:** the structuring provider fills the profile fields (see *Profile definition*) from the collected sources. Every value carries a verbatim quote, its source URL and fetch date; a value without a verifiable quote is rejected.

**Acceptance criteria**
- [ ] The second redaction pass before an extraction request is a fast pass over the stored source text, which already went through the person-name detector when it was stored: it redacts the active suppression-list entries (also those added after collection), the names and addresses of a natural-person identity, email addresses and phone numbers, keeps the supplier's company names, and does not run the detector. The type system allows it only for text read from a stored source. Any other text sent to a provider (queries, chat turns, the field list and supplier line of the request, facts, buyer input) goes through the full redaction with the detector.
- [ ] One extraction call asks for the fields of several sections at once (`EXTRACT_GROUPS_PER_CALL`, default 0 = all sections in one call per source chunk, 1 = one call per section); facts, counts and `not_found` are still kept per section.
- [ ] `EXTRACT_CONCURRENCY` (default 1, maximum 8) controls how many source-chunk calls run in parallel per batch inside a bounded `ThreadPoolExecutor`; results are merged in source order (`fetched_at`, `url`) and chunk order, so the stored facts are identical to those at concurrency 1 for the same model answers. The overrun guarantee holds: at most one call may be in flight when the budget is exhausted at concurrency 1; at most n calls when `EXTRACT_CONCURRENCY` is n.
- [ ] Every extracted value conforms to the `FieldExtraction` schema: value, quote, source id, or the explicit status `not_found`.
- [ ] A value is kept only if its quote is found in the stored text of the cited source (after whitespace and typography normalisation); otherwise it is discarded and counted as a grounding failure.
- [ ] The extraction knows the supplier (name, website, country): a passage about another company is never a fact. An item the model marks as not about the supplier is discarded, and so is any item from a third-party source whose text never names the supplier; both are counted as grounding failures.
- [ ] Passage check (#202): for a third-party source other than the group's own website and an official register (GLEIF, the French register), a value is kept only if the supplier's name, its group's name or its website label (the whole-word rules above) appears in the quote or in the passage around it: the quote's paragraph (a line of the stored text; in a PDF, the block between blank lines), cut to at most `EXTRACT_PASSAGE_CHARS` characters (default 600) before and after the quote, whichever is shorter. A page naming the supplier in one paragraph does not lend that name to a quote about another company in another paragraph. A value dropped by this check is counted as a grounding failure, with the reason `not_named_near_quote` in the stage log line (counts only, never a quote or a name). Facts of the supplier's own website, of its group's own website, of a registry domain and of the GLEIF record, and facts of a natural person's identity, keep the rules above. The extraction prompt asks the model to take a statement from a page covering several companies only when the passage is about the supplier or its group.
- [ ] Group level (#195): when the identity has a parent group, a third-party source that names the group (its legal name, also without its legal form, as a whole word, or its website) is about the supplier's group and is not discarded for lacking the entity's name; the quote must still be verbatim in the stored text. A page whose company name is a different word (for example "Amcorp" for the group "Amcor plc") is not accepted. A page naming a company that shares the group's name (for example "Amcor Foods") is accepted as group evidence, labelled "Group level: <group name>", and arrives as Proposed for the member to review. A fact whose source names the group but not the entity carries `group_level` (the group's name) and the card and the PDF label it "Group level: <group name>" (FR: "Niveau groupe : <nom du groupe>"), in the style of "Redacted extract"; a fact about the entity itself has no such label, nor has a page of the entity's own website unless the quote's passage names another entity of the group (#209). A source on the group's own website is the group's own claim (`supplier_claim`), not the entity's. The label is evidence wording: a group-level fact is evidence about the group, stated as such.
- [ ] Another entity of the group (#209): when the identity has a parent group and the passage of a quote (as in #202) names a company made of the supplier's or the group's name without its legal form, followed by a legal form that is not the confirmed entity's (the confirmed legal name ends in another legal form or, when it has none, the form is used only in countries other than the supplier's), the fact is about that other entity, whatever the source. A field declared `entity_specific` in the profile definition (for example legal form, registration identifiers, head office) never takes such a value: it is discarded and counted as a grounding failure, with the reason `other_group_entity` in the stage log line, and the field is filled from another source or reads "No public evidence found". Any other fact from such a passage is labelled "Group level: <entity name as printed in the source>" (the group's name when that entity is the parent group) and arrives as Proposed. A bare name without a legal form, a legal form also used in the supplier's country, and a supplier without a parent group leave the fact as before.
- [ ] List fields (#230): a field declared `list` may take several values from each source; each value is checked like any other (grounding, supplier named, passage check, other group entity, group level, source type, quote length). Two values naming the same site (the same text before the first comma or bracket, ignoring case, accents and punctuation) are one entry, which keeps the first value found in source and chunk order. Two values that only give the same total ("31 production sites", "31 plants in 26 countries") are also one entry, which keeps the first value giving the number of countries; totals with different counts stay separate entries. At most 12 entries are kept, in that order; further values are not stored and are counted in the stage log line. With no value kept the field reads "No public evidence found" once. The targeted search for empty fields may keep several entries of a list field under the same rules. The assessment receives every entry as a fact of its own.
- [ ] One language per card (owner decision, 25 Dec 2026): the supplier card and its PDF are entirely in the profile language chosen when the profile was started, whatever the UI language: labels, fact values, assessment, recommendations, dates and numbers. The run keeps that language. Quotes are the exception: they are stored and shown in their source language, because they are the proof. Names, titles, standards and what the member typed stay as written. A value is checked against its quote in the profile language: every figure must be in the quote, and a value without a figure that shares no word with a quote written in the same language is dropped. The comparison keeps the UI language for its labels.
- [ ] A `website` fact field is not sent to the model: it is proposed from the confirmed identity once a page on that domain was fetched, with the address of the first such source as its quote; otherwise it is not found.
- [ ] Targeted search for empty fields (#191): once every section was examined, when a field declared `gap_search` in the profile definition reads `not_found`, one retrieval request names those fields (label and extraction hint) and at most `COLLECT_GAP_SEARCH_URLS` (default 3, 0 disables) new addresses are read under every collection rule, without following linked PDFs and with at most 20 requests. Only those fields are extracted, only from those sources, under every rule above; a value kept replaces the `not_found` fact, otherwise the field still reads "No public evidence found". The search runs once per run, not for a natural person without a website, and only while the run's spend leaves `COLLECT_GAP_SEARCH_RESERVE_EUR` (default EUR 0.50) of `RUN_BUDGET_EUR`; a provider failure or an exhausted budget ends it without failing the run.
- [ ] "Not found" is displayed as "No public evidence found", never as a negative statement about the supplier.
- [ ] Each fact shows "Found in <source> on <date>".
- [ ] Each fact carries a source type, `supplier_claim` or `third_party`, derived from the source's domain relative to the confirmed supplier website and its registry identifiers, or to the website of its parent group when known (the group's own website counts as the supplier's own claim); the card labels it "Supplier's own claim" or "Third-party source".
- [ ] Quotes are limited to the passage needed to support the fact (at most 300 characters), attributed (author when identified, publisher, URL, date) and visually distinct from the app's own text. A passage containing redactions is labelled "Redacted extract", each omission marked `[…]`, and matched against the stored redacted text.
- [ ] Text produced by the retrieval provider is never shown as a fact; only passages matched in a fetched source become facts.
- [ ] Certification facts show a "Verify on IAF CertSearch" link; the app never states that a supplier is not certified.

### F4: Review
**Description:** organisation members approve or correct each extracted fact.

**Acceptance criteria**
- [ ] Each fact has the status `proposed`, `approved` or `corrected`; any organisation member can change it; the change records who and when.
- [ ] A correction keeps the original AI value and quote alongside the corrected value.
- [ ] The card shows how many facts are still `proposed`.

### F5: Supplier card and side-by-side comparison
**Description:** the supplier card opens in a side panel. The member ticks profiles from their organisation's previous runs and compares them field by field.

**Acceptance criteria**
- [ ] The card shows: a header (name, website, country, sector, last refresh) with a band of key figures repeating selected facts, each with its source chip, one row per field with value, status and a source chip that reveals the quote and link, and the assessment section with its procurement recommendations.
- [ ] When the web address of a source carries a year earlier than the year it was fetched, the fact is labelled "Source dated <year>" (FR: "Source datée de <année>") on the card, in the comparison and in the PDF.
- [ ] A list field shows one row per entry, in order, under its label, each with its value, status, labels, source chip and its own review; with two or more entries the label carries their count. In the header details and key figures its values are shown in order, each with its source note; in the comparison its cell gives the count and every entry with its source chip.
- [ ] The comparison accepts from 2 profiles up to a configured maximum, chosen from the organisation's own runs; up to 4 are shown as side-by-side columns, beyond that as a compact matrix.
- [ ] Every compared value keeps its source chip.
- [ ] A profile from another organisation can never be selected or opened (see *Security model*).

### F6: LLM provider choice
**Description:** the provider is chosen per role, retrieval and structuring, among Claude, Gemini, OpenAI, Mistral and Perplexity. Defaults: Perplexity for retrieval, Gemini Flash for structuring, both subject to the evaluation results.

**Acceptance criteria**
- [ ] The administrator sets the provider per role; a self-hoster sets providers and keys in configuration. Keys are never written to the database, logs or telemetry.
- [ ] Each run records the provider and model ID used per role, its token usage and its cost.
- [ ] A provider error is reported with the provider name and without the key; the run can be retried.
- [ ] Runs use only **approved provider configurations**: one record per exact API, model ID, endpoint, training setting, retention, region and transfer mechanism. A run never falls back to a configuration outside this list; a configuration with an unverified point stays disabled.
- [ ] SDK versions are pinned. The same extraction contract tests (schema, citations, quote matching) run for every approved provider, model and output mode.

### F7: Access, limits and data control
**Description:** invitation-only organisations with configurable limits, terms acceptance, member-controlled deletion, and a read-only demo mode.

**Acceptance criteria**
- [ ] An invitation link is single-use and expires after a configured delay; an organisation has at most the configured number of seats.
- [ ] An organisation's access lasts a configured period from its activation; the administrator can extend it. A profile run is refused once the organisation's profile quota is used or its access has ended, with the reason stated. Runs that end in "insufficient sources" do not count.
- [ ] A profile run is refused once the instance's recorded LLM spend for the month reaches the configured cap; existing profiles remain readable.
- [ ] Each run has a hard cost budget with a bounded number of retries, measured from billed usage (failed and retried calls, search tools and reasoning tokens included). When the budget is exhausted, the run stops and the profile is marked "partial" with the sections not yet covered.
- [ ] Every run, login and failed login is recorded in the usage log with user, organisation and timestamp.
- [ ] An organisation is activated only after a representative has identified its legal entity, received the complete terms documents in the selected language before activation, ticked an unticked box stating their authority, and confirmed. The app records acceptor, organisation, authority statement, timestamp, language and exact document versions, keeps immutable copies, and generates the accepted package for the administrator to send. Further members accept individual account-use rules. A material change to the documents requires renewed acceptance; earlier versions are preserved.
- [ ] A member can stop a running run, delete any profile of the organisation at any time, and request deletion of all the organisation's data. At the end of access, the organisation chooses deletion or return; return is one archive (each profile as PDF plus a JSON file following a published schema), after which the data is deleted. Deletion covers source text, facts, assessments, buyer inputs, identity chats and derived data, and is confirmed to the requester. A deleted profile still counts against the quota, unless it was paused when deleted (a paused profile does not count).
- [ ] Demo mode needs no account, shows only the pre-built demo profiles, and cannot start an LLM call.

### F8: Evidence-backed assessment draft
**Description:** the structuring provider drafts SWOT points, risk indicators, fit statements and procurement recommendations. Recommendations are: an overall procurement implication, a proposed relationship level (strategic / preferred / transactional), a suggested contract approach (duration, pricing mechanism), a suggested volume share (as a share of category spend), next actions with their timing, and a procurement priority (low / medium / high). Every statement cites at least one fact of the profile, or is an explicit evidence gap stating what evidence would close it. Recommendations also take into account the buyer context the member entered for the profile; the AI never asserts the buyer's own situation.

**Acceptance criteria**
- [ ] Every statement conforms to the `AssessmentStatement` schema; statements citing no existing fact are rejected automatically. A statement may carry a level (low / medium / high) only together with its cited facts; the relationship level is a label among strategic, preferred and transactional; there is no aggregate numerical score.
- [ ] Group-level facts (#195) may be cited. The facts sent to the model say which are group level (with the group's name) and that a group figure (revenue, employees, capacity) is the group's and is never presented as the supplier entity's.
- [ ] An evidence gap names the missing evidence. For financial stability, the message comes from the financial guidance (see *Financial evidence guidance*), never from the LLM.
- [ ] Every statement, recommendations included, is labelled "AI draft, pending your validation" until a member approves, corrects or deletes it, and stores its provenance: provider, model ID and version, generation time, and review status (`ai_draft`, `approved`, `corrected`, `deleted`, with reviewer and time), shown on demand.
- [ ] Fit statements are drafted only against criteria the member entered for this profile; with none entered, the fit section reads "Enter your criteria to assess fit". Fields of kind `buyer` are never drafted by the AI; they are free-text fields for the member.
- [ ] Each recommendation kind (procurement implication, relationship level, contract approach, volume share, next actions with timing, procurement priority) is drafted at most once per draft and cites the facts it rests on.
- [ ] The member may enter buyer context for the profile: incumbent or new supplier, current share of category spend, contract end date, strategic intent (e.g. dual sourcing, cost reduction, capacity security, risk reduction) and free-text notes; all optional. A recommendation drafted with buyer context records the context version it used and shows it among its citations; redrafting replaces earlier `ai_draft` recommendations, never reviewed ones.
- [ ] Without buyer context, recommendations are drafted for a first evaluation of the supplier, and each says so explicitly ("If you are reviewing this supplier for the first time: …"). No statement asserts a fact about the buyer's situation that the buyer did not enter.
- [ ] No statement claims that the supplier has a single or sole production site or plant unless a cited fact's quote states it; such a statement is rejected and counted. One site cited is evidence about that site, not evidence that no other exists.
- [ ] **Excluded uses:** no assessment of natural persons. No statement, recommendations included, evaluates an individual employee or manager; no credit, financial-stability or risk statement, and no recommendation, is drafted for an identity flagged `natural_person`, whose section reads "Not assessed: natural-person business".

### F9: PDF download
**Description:** server-side PDF of a supplier card, in the profile language of the card (F3), and of a comparison, in the UI language, using the design system.

**Acceptance criteria**
- [ ] The PDF contains every fact with its status, quote excerpt, source URL and date, and the assessment, recommendations and buyer context with their labels; a list field prints one fact row per entry under its label. The financial evidence guidance is printed once, in its own block, with its provenance.
- [ ] The PDF shows the disclaimer, the generation date and the source-content deletion date.
- [ ] AI-generated sections are visibly labelled ("AI draft" or "reviewed by …") with their provenance (model, version, generation time, review status), and the file carries this provenance in its metadata.
- [ ] PDF generation for a 4-profile comparison completes in under 15 seconds.

## Profile definition

The sections and fields of a supplier profile are **loaded at runtime from a profile-definition file**, not hard-coded.
Each field declares its kind:

- **`fact`:** extracted with a verified quote (F3)
- **`assessment`:** drafted from cited facts (F8)
- **`buyer`:** entered by the member only, never generated

A `fact` field may be declared `entity_specific` (default false): a value that belongs to the confirmed legal entity alone, which a passage about another entity of its group never fills (F3).

A `fact` field may be declared `gap_search` (default false): when it is still empty after extraction, the targeted search of F3 looks for it.

A `fact` field may be declared `list` (default false): it holds one fact per entry (for example one per production site), at most 12, each with its own quote, source, date, labels and review; with no entry kept it holds one `not_found` fact. The example definition declares production sites as a list.

Procurement recommendations (F8) and the buyer context are not declared in the profile definition: they are part of every profile's assessment, whatever the definition.

The repository ships an **example definition** with four sections (company overview, production footprint,
certifications, SWOT). An instance can supply its own definition through configuration; the application validates it
at startup against a published schema.

## Financial evidence guidance

When financial evidence is missing, the message is built from rules in code and a **country table loaded at runtime**
(the repository ships a minimal example table). The LLM never writes it.

1. **Entity and period.** Guidance is computed for the confirmed legal entity and a financial year; the supplier's own accounts are distinguished from parent-company or consolidated accounts.
2. **Existence is separate from accessibility.** Each document gets one access status: `public_download`, `free_registration`, `paid`, `reduced_disclosure`, `confidentiality_declared`, `no_filing_identified`, `registry_unavailable`. A paid, reduced or temporarily unreachable document is never reported as "unavailable"; a failed registry request is never read as evidence that no filing exists.
3. **Name the missing evidence:** income statement, full notes, audit report, a more recent period, or supplier-entity rather than group accounts. Evidence already collected is named with its own financial year (or "year not stated"), never with the year the guidance is computed for; when it is older, a more recent period is named as missing.
4. **Specific fallback:** when public filings are unavailable, outdated or insufficient, the message names the documents to request from the supplier. Supplier-provided documents are recorded by type (statutory accounts, audited statements, tax schedules, management accounts).
5. **Commercial sources are a separate evidence class.** No credit score, estimate or commercial report replaces filed financial statements.

Each country row carries a "last checked" date. Where access is paid, the app links to the registry and never buys documents.

## Architecture constraints
- **API client layer:** every backend call from the frontend goes through one isolated client module (`frontend/src/lib/api.ts`), typed against the OpenAPI contract. No vendor SDK and no direct database call from a component.
- **Contract first:** `openapi.yaml` is the source of truth; it changes before the code.
- **Long-running work:** profile runs execute in a worker through a PostgreSQL job queue, never in the request path.
- **Deployment and cost model (owner decision, 16 Nov 2026, #200):** no always-on worker on the hosted instance. The worker is a Cloud Run job that the API starts after each commit that queues work; it processes the queue and stops by itself once the queue has stayed empty for one poll interval, so nothing is billed for compute while no run is waiting. A failed start never fails the buyer's request: the work stays queued. Each execution is capped by the job's task timeout (one hour) and each run by its cost budget (`RUN_BUDGET_EUR`). The first run after idle waits for the job to start. A self-hosted instance may keep an always-on worker.
- **LLM output:** structured output validated against typed schemas; no parsing of free-text LLM output.
- **Runtime content:** the profile definition, the financial country table and the prompts of the LLM features are data files loaded at startup, validated against published schemas; example versions ship with the repository, and an instance can supply its own through configuration. An invalid or missing file stops startup with an error naming it.
- **Supply chain:** `pnpm` with exact pinned versions and a committed lockfile, never `npm install` or `npx`; `uv` with a committed `uv.lock`. Any pre-1.0 or little-used dependency is audited before use (install scripts, dependency count, domains contacted, `exec`/`eval`). Secrets are referenced by name only and never committed.
- **Identifier language:** English for all identifiers (tables, columns, fields, routes, variables), whatever the UI language.

## Data model & ownership
| Entity | Key fields | Created by | Contains personal data |
| :--- | :--- | :--- | :--- |
| Organisation | id, name, status (`pending_activation`, `active`, `acceptance_renewal_required`), seat limit, profile quota, access_ends_at, created_at | Administrator | no |
| User | id, organisation_id, email, password_hash, role (`admin`, `member`), created_at, last_login_at | Administrator (invitation) / user (password) | yes |
| Session | id, user_id, token_hash, created_at, expires_at, revoked_at | System (login) | yes (linked to a user) |
| Invitation | id, organisation_id, token_hash, expires_at, used_at | Administrator | yes (email) |
| DocumentVersion | id, kind (`terms`, `data_processing`, `account_rules`, `privacy_notice`, `legal_notices`), language, version, material, content_hash, published_at, file (immutable) | Administrator | no |
| Acceptance | id, organisation_id, user_id, kind (`organisation`, `account_rules`), legal_entity, authority_statement, document_version_ids, language, accepted_at | Representative / member | yes |
| IdentitySession | id, organisation_id, created_by, transcript (chat turns), identity_id, prompt-set hash, created_at, last_message_at | Member (F1) | possible (free text typed by the member; kept for the redacted-source-text retention period) |
| SupplierIdentity | id, organisation_id, legal_name, website, country, sector, registry ids, natural_person, group_name and group_website (the parent group, when the identity check found one in a public registry or from the buyer's website hint, F1), registered_address (`natural_person` identities only: the registry address of the confirmed candidate, empty if the registry gave none; always empty for a company; never in an API response, a log or text sent to a model), confirmed_by, confirmed_at | Member (F1) | yes for `natural_person` identities (the sole trader's name and registry address, both always redacted); no for companies |
| ProfileRun | id, organisation_id, identity_id (null once the profile is deleted), profile_language (`en`, `fr`: the language of the card and its PDF), status, stage, provider configuration, provider and model ID per role, profile-definition hash, prompt-set hash, tokens, cost, started_at, finished_at, gap_search_at (when the targeted search was made; null when it was not), deleted_at (set when the profile is deleted; the row then keeps no supplier content, so that the quota and the cost records stay), error_code, error_provider, error_config_id, errored_at (why and when a run is paused or failed: codes and configuration ids only, cleared when it resumes or ends otherwise) | Member | no |
| Source | id, run_id, url, linked_from_source_id, fetched_at, content_type, redacted_text, author, delete_after | Worker | residual only (redaction can miss a name; treated as personal data) |
| CrawlPermission | domain, robots_result, tdm_reservation, suppression_hit, decision (`allowed`, `excluded`, `not_crawled`, `blocked`: HTTP 401, 403 or CAPTCHA), checked_at | Worker | no |
| SuppressionEntry | id, kind (`domain`, `person_name`), value, reason, requested_at, added_by, removed_at, removed_by, removal_reason | Administrator (on objection or rights request) | yes (`person_name`) |
| Fact | id, run_id, section, field (the field id; entry n ≥ 2 of a `list` field is stored as `<field id>#<n>`, and the API returns the field id for every entry), value, quote, quote_redacted, source_id, source_type, status, original_value, version, reviewed_by, reviewed_at | Worker / member | possible (identifiable quotes are treated as personal data) |
| AssessmentStatement | id, run_id, kind (`strength`, `weakness`, `opportunity`, `threat`, `risk_indicator`, `evidence_gap`, `fit`, `procurement_implication`, `relationship_level`, `contract_approach`, `volume_share`, `next_action`, `procurement_priority`), text, level, label (`relationship_level` only: `strategic`, `preferred`, `transactional`), timing (`next_action` only), cited_fact_ids, buyer_context_version (null when drafted on the first-evaluation assumption), gap_evidence, provider, model_id, generated_at, status, version, reviewed_by, reviewed_at | Worker / member | no |
| BuyerInput | id, run_id, field (a `buyer` field of the profile definition, or the reserved `fit_criteria` or `buyer_context`), text (for `buyer_context`: a structured value {relationship: `incumbent` \| `new`, current_share_pct?, contract_end_date?, strategic_intent[]?, notes?}), version, updated_by, updated_at | Member | no |
| SupplierDocument | id, run_id, type (`statutory_accounts`, `audited_statements`, `tax_schedules`, `management_accounts`), entity_scope (`supplier`, `parent`, `consolidated`), financial_year, received_on, recorded_by, recorded_at | Member | no (refused for `natural_person` identities) |
| ProviderConfig | id, provider, api, model_id, endpoint, training_setting, retention, region, transfer_mechanism, verified_at, enabled | Administrator | no |
| ProviderSetting | id, role (`retrieval`, `structuring`), provider_config_id (null: configuration default), previous_config_id, updated_by, updated_at; one row per change, the latest is the choice | Administrator | no |
| LlmUsage | id, organisation_id, run_id (optional), provider_config_id, provider, model_id, role, input_tokens, output_tokens, reasoning_tokens, tool_calls, attempt, outcome, cost, created_at | System | no (never the prompt or response text) |
| UsageEvent | id, organisation_id, user_id, kind, cost, created_at | System | yes |
| DataDeletionRequest | id, organisation_id, requested_by, status (`pending`, `completed`, `failed`), counts per data class, requested_at, completed_at | Member (F7) | yes (requester) |
| EndOfAccessChoice | id, organisation_id, choice (`deletion`, `return`), chosen_by, language, status, archive_ready_at, receipt_confirmed_at, deleted_at, created_at | Member (F7) | yes (chooser) |
| DemoProfile | read-only copy of selected runs, flagged `demo` | Administrator | no (names stripped) |

## Security model
- **Authentication:** invitation link, then email and password (argon2 hash), session cookie (HttpOnly, Secure, SameSite=Lax); accepting an invitation signs the person in. Self-hosted: one local administrator created on first start from configured credentials (startup stops if they are missing; no generated password), also a member of a default organisation; self-hosted organisations skip activation. Demo mode: no authentication, read-only.
- **Access rules:**

  | Entity | Read | Write |
  | :--- | :--- | :--- |
  | Organisation | its members; administrator | administrator |
  | User, Invitation | the user themself; administrator | administrator (create, revoke); user (own password) |
  | SupplierIdentity, ProfileRun, Fact, AssessmentStatement, Source, BuyerInput | members of the owning organisation only | members (review, buyer inputs); worker (create facts and statements) |
  | Run metadata (status, cost, errors) | owning organisation; administrator | system |
  | Supplier names, fact values, quotes, corrections, criteria, buyer context, notes, assessments and recommendations | owning organisation only, **not the administrator** | owning organisation; worker |
  | UsageEvent | administrator | system |
  | DocumentVersion | everyone (published documents) | administrator |
  | Acceptance | owning organisation; administrator | the accepting user (create only, never edited) |
  | ProviderConfig, SuppressionEntry, CrawlPermission | administrator | administrator (configs, suppression); worker (crawl permissions) |
  | Session | the user themself (own sessions) | system (login, logout) |
  | IdentitySession | members of the owning organisation only, **not the administrator** | members; system |
  | LlmUsage | administrator | system |
  | DataDeletionRequest, EndOfAccessChoice | owning organisation; administrator (status only) | members (create); system |
  | ProviderSetting | administrator | administrator |
  | DemoProfile | everyone | administrator |

  A request for another organisation's resource returns 404 (no existence leak). A member can delete a profile or request deletion of the organisation's data even while the organisation's renewed acceptance or their own account-use rules are pending.
- **Allowed origins (CORS):** local `http://localhost:5173`; deployed environments: exactly the frontend origin of each environment, set by configuration. No wildcard.
- **Secrets:** provider API keys, database URL, the first administrator's credentials: a secret manager in deployed environments, CI secrets for the pipeline, a gitignored `.env` (with a committed `.env.example`) for self-hosting. Never in the repository, logs or telemetry.

## Data protection and source safeguards
- **Redaction before any LLM call** and storage of redacted text only (F2). Names are detected by a multilingual model (GLiNER, run locally on CPU, fetched at build time and never downloaded at run time) and by precise rules, on the text and on a case-restored copy. Stated limits, measured on a synthetic set: Chinese names are hidden in 97% of cases in Han characters (at least 94% in every context and 96% in every kind of name, except a Han name written right beside its own romanised form, 75%) and in 100% of cases romanised; about 11% of the Chinese company, place and product names in that set lose a word, mostly a place name in pinyin that reads like a person's name; a name on its own in a lower-case line with no clue can be missed; a few ordinary lines (sign-offs, a company with a surname) lose a word; detection takes about 70 to 80 seconds per 100 kB of Latin text and about 2 minutes per 100,000 Han characters on 4 CPU threads. Redaction can miss a name, so stored text is treated as personal data (data model). The detector runs once per source, when it is stored; the extraction request re-redacts the stored text without it (suppression list, identity, emails, phones), so that a name added to the suppression list after collection is still removed. All other text sent to a provider passes the full redaction, detector included.
- **Crawl permissions** checked and recorded per domain; TDM reservations and AI-crawler blocks honoured (F2). Domains whose terms forbid automated collection (LinkedIn and Pappers by default, `COLLECT_NEVER_CONTACT_HOSTS`) are never contacted and never asked for in a search.
- **Quotes:** short, attributed, visually distinct from the app's own analysis; a rights-complaint and takedown route is published.
- **Suppression list:** a person or domain can ask to be excluded; matching extracts are redacted in existing profiles and in future runs. The administrator can remove an entry (for example one added by mistake), stating a reason; each addition and removal is recorded with who and when, and a removal applies to future runs only.
- **No cross-organisation reuse:** source text, profiles, indexes and caches containing personal data are never shared between organisations.
- **Retention per data class,** configurable: redacted source text (identity-chat transcripts included), profiles, accounts and usage events, security logs, telemetry. Each profile shows when its source content will be deleted. The registry address of a `natural_person` identity is kept with the identity and deleted with it (and with the organisation's data on request).
- **AI transparency:** AI disclosure at the first chat interaction (F1); provenance and review status on every AI statement and in the PDF (F8, F9).
- **Excluded uses:** no natural-person credit scoring, no employee or candidate evaluation, no automated decision about individuals.

## Integrations
| System | Direction | Payload | Failure behaviour |
| :--- | :--- | :--- | :--- |
| Wikidata API | out | candidate: label, website, country, industry, Wikidata id | skip source, continue with others, tell the member; descriptive User-Agent; honour `429` / `Retry-After`; at most 5 parallel queries; identifiers cached |
| GLEIF API | out | candidate: legal name, LEI, registered address, legal form | skip source, continue with others, tell the member; throttled below 60 requests per minute; identifiers cached |
| French company register (`recherche-entreprises.api.gouv.fr`) | out (one GET per run of a French company with an LEI) | SIREN → status, legal form, creation date, seat, staff band, open sites, latest turnover and net result; never directors' names | wait for `Retry-After` on 429, else skip the source and log it |
| Supplier websites and PDFs | out (HTTP GET) | HTML / PDF → extracted text, URL, fetched_at | retry with backoff, then next strategy; logged (F2) |
| Retrieval provider | out | query → cited URLs; cited URLs are fetched and verified like any source; the provider's answer text is never shown as a fact | next strategy; the run continues with other sources |
| Structuring provider | out | structured `IdentityProposal`, `FieldExtraction[]`, `AssessmentStatement[]`, validated against schemas | retry once; on schema failure the item is dropped and counted; on outage the run pauses and can be resumed |

## LLM features
| Feature | Input | Structured output | What "good" looks like |
| :--- | :--- | :--- | :--- |
| Identity agent (F1) | name, hints, registry candidates, chat turns | `IdentityProposal` {candidate, confidence, question_to_user} → `IdentityRecord` on confirmation | right company in ≤ 3 exchanges; never discards a candidate because of a hint |
| Field extraction (F3) | field definitions, source texts | `FieldExtraction[]` {field, value, quote, source_id} or `not_found` | 100% of kept quotes found in source; ≥ 90% accuracy and ≥ 70% exhaustiveness on the reference set |
| Assessment drafting and recommendations (F8) | facts, buyer criteria, buyer context when entered (redacted like any other input) | `AssessmentStatement[]` {kind, text, level?, label?, timing?, cited_fact_ids, cites_buyer_context, gap_evidence?} | 100% of statements cite valid facts or name the missing evidence; 100% of recommendations drafted without buyer context state the first-evaluation assumption, and none asserts a buyer situation that was not entered; ≥ 80% judged useful by a domain reviewer |
| Retrieval (F2) | identity record, field groups lacking evidence | `RetrievalResult` {urls: [{url, snippet}]}; snippets used only to rank | finds sources the website crawl missed; every URL verifiable |

The instructions sent to the model for each feature are **loaded at runtime from a prompt file**, not hard-coded, so that an instance can adapt them like the profile definition. Prompts carry instructions only: schema validation, the grounding check, citation checks, redaction and the excluded uses are enforced in code whatever a prompt says. Collected text, chat turns, facts, buyer criteria and buyer context are inserted as delimited data, never into the instructions. Each run records the version of the prompts it used, and the evaluation reports results for a given prompt version.

## Non-functional requirements
- **Performance:** a profile run completes in under 10 minutes; API responses outside runs under 500 ms at p95; a scale-to-zero cold start is acceptable.
- **Availability:** best effort; the public demo mode stays reachable.
- **Accessibility:** WCAG 2.1 AA, 0 critical issues; keyboard-operable review and comparison.
- **Localisation:** English and French UI, chosen by the user and remembered; a supplier card and its PDF stay in their profile language (F3); quotes stay in their source language; dates and numbers formatted per locale.
- **Design:** each screen is built from an approved mock-up; shared design tokens and components; the PDF uses the same design system.
- **Operability:** one command starts the whole system locally (Docker Compose, database included); one command runs unit and integration tests; CI runs tests on every pull request, deploys to dev automatically and promotes to prod manually; the profile run is instrumented with metrics, traces and structured logs sharing a trace ID, with no personal data or credentials in telemetry; an alert fires on user impact (profile-run failure rate); an on-call agent is woken by the alert and proposes or applies a fix.

## Robustness cases
| Case | Expected behaviour |
| :--- | :--- |
| A dependency is down (registry, website, LLM provider, database) | The member sees which dependency failed in plain language; the run pauses or ends without counting against the quota; nothing crashes; the failure is logged and traced |
| Malformed input (empty name, invalid URL, oversized PDF, invalid schema from the LLM) | Validation error with a clear message; oversized documents skipped and logged; invalid LLM items dropped and counted |
| Special characters / non-English text (accents, CJK names, French and German sites) | Names, quotes and search work in any script; quotes matched after Unicode normalisation; the UI renders them correctly |
| Unauthorised request (no session, another organisation's resource, demo visitor starting a run) | 401 without session; 404 for another organisation's resource; 403 for a demo visitor attempting a write |
| Prompt injection inside a crawled page | Collected text is passed as data, never as instructions; values still require a verbatim quote, so injected claims cannot appear without a source |
| URL pointing to a private network address | Refused before any request is made |
| Quota, access period or monthly cap reached mid-run | The running job finishes; new runs are refused with the reason |
| Seat limit exceeded | Refused; unusual login patterns visible to the administrator in the usage log |
| Site expresses a TDM reservation or is on the suppression list | Domain not crawled; recorded in `CrawlPermission`; the member sees "source excluded at the site owner's request" |
| Rights request or objection from a person named in a source | Name added to the suppression list; matching extracts redacted in existing profiles; future runs redact it |
| Run budget exhausted | Run stops; profile marked "partial" with the uncovered sections listed |
| Provider configuration not approved, or a failover target outside the list | Call refused; run pauses with an administrator-facing error; no silent fallback |

## Out of scope
- Free-form Q&A chat about a supplier; Excel export.
- Sharing profiles between organisations.
- Aggregate numerical scores about named companies.
