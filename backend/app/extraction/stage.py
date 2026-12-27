"""The extraction stage of a run (spec Flow 1 step 4, F3; #23 and #24).

The structuring provider fills the `fact` fields of the profile definition from the stored
(redacted) text of the run's sources. Code keeps a value only when it passes the grounding check
(`app.extraction.grounding`); everything else is discarded and counted on the run.

Boundaries that hold here:
- `ask` is the single call site of the model for extraction. The prompt comes from the prompt set
  (id `extraction`); the data part is redacted again before the request is built (see `ask`):
  the stored source text by the fast pass without the detector (it passed the detector when it
  was stored), the rest by the full gate. A name added to the suppression list after collection
  is also redacted, and nothing but `RedactedText` is sent. The model has no tools: it returns
  a `FieldExtractionAnswer`, and code makes the call and decides what is kept.
- Only `fact` fields are requested, never `assessment` or `buyer` fields.
- Prompt and completion text are never logged: counts and ids only.
- The stage can run again after a pause or a crash. A section's facts are written in one
  transaction together with its counts, and a section with stored facts is skipped, so there is
  one fact per run and field and the counts are never counted twice.
- A provider outage raises `DependencyUnavailable("structuring_provider")`: the run pauses (#13).
- When `EXTRACT_CONCURRENCY` > 1, all source-chunk calls for a batch run in a bounded
  `ThreadPoolExecutor`. Database writes stay on the stage thread. Results are merged in canonical
  source order after all futures settle; first found per field wins.
- Once every section was examined, the targeted search for empty fields (#191,
  `app.extraction.gap_search`) may fill a `gap_search` field still `not_found`, from new sources.
- A field declared `list` (#230, `app.list_fields`) stays requested until it holds
  `LIST_MAX_ENTRIES` entries; each found item is judged like any other value and merged in
  canonical order (a value naming a site already kept is dropped, values beyond the cap are only
  counted). Entry 1 is stored under the field id, entry n under `<field id>#<n>`.
"""

import concurrent.futures
import logging
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Final

from pydantic import ValidationError
from sqlalchemy import select

from app.collection.source_store import IdentityRedaction, identity_redaction
from app.countries import country_name
from app.db import Database
from app.extraction.grounding import (
    MAX_QUOTE_CHARS,
    fold,
    group_entities,
    group_names,
    is_redacted_quote,
    names_group,
    names_supplier,
    normalise,
    passages,
    printed_passages,
    quote_in_text,
    quote_long_enough,
    supplier_names,
    value_supported,
    website_labels,
)
from app.extraction.settings import ExtractionSettings, load_extraction_settings
from app.extraction.source_type import (
    _is_own,
    classify_source,
    host_of,
    is_official_register,
    registry_domains,
    through_website,
)
from app.limits.budget import RunBudgetExhausted
from app.list_fields import LIST_MAX_ENTRIES, Merged, add_entry, entry_key
from app.llm_schemas import FieldExtraction, FieldExtractionAnswer
from app.models import Fact, ProfileRun, Source, SupplierIdentity
from app.profile_definition import FieldDefinition, ProfileDefinition
from app.prompts import PromptSet, log_render
from app.providers import (
    ProviderError,
    Providers,
    StructuredOutputInvalid,
    StructuringClient,
    StructuringRequest,
)
from app.redaction import RedactedText, RedactionGate, StoredSourceText, concat, gate_for
from app.runs.stages import DependencyUnavailable, RunStopped, Stage, StageContext, StageOutcome

logger = logging.getLogger(__name__)

PROMPT_ID: Final = "extraction"
# One call may answer for every fact field (46 today): up to about 160 tokens per found item (a
# quote of 300 characters, a value, a source id), so 46 items need about 7400; twice the default
# of the interface leaves room for a longer profile definition.
MAX_OUTPUT_TOKENS: Final = 16_384
WEBSITE_FIELD: Final = "website"
PDF_CONTENT_TYPE: Final = "application/pdf"


@dataclass(frozen=True)
class SourceText:
    """A stored source, with what extraction derives from it once."""

    id: uuid.UUID
    url: str
    fetched_at: datetime
    author: str | None
    text: str
    source_type: str
    publisher: str
    normalised: str = field(repr=False)
    folded: str = field(repr=False, default="")
    # Set only by `_load`, from a Source row of the database. Without it (the reference-set
    # harness) the text never passed the detector and `ask` uses the full gate on it.
    stored: StoredSourceText | None = field(repr=False, default=None)
    content_type: str = "text/html"
    # The page that linked to this source (a PDF), when the collection recorded it.
    linked_from_url: str | None = None


@dataclass(frozen=True)
class Supplier:
    """The confirmed identity, as far as extraction uses it (#140)."""

    name: str
    website: str | None
    country: str | None
    # A natural person's name is redacted from the stored text: the check cannot look for it.
    natural_person: bool = False
    # The parent group of the entity (#195): its evidence is kept, labelled "Group level".
    group_name: str | None = None
    group_website: str | None = None
    # The language the values are written in: the run's, when the prompt set asks for it.
    language: str = "en"

    def text(self) -> str:
        # Quoted, so that the name detector keeps it apart from the next line (see retrieval).
        lines = [f'Legal name: "{self.name}"']
        if self.website:
            lines.append(f"Website: {self.website}")
        if self.country:
            name = country_name(self.country)
            lines.append(
                f"Country: {name} ({self.country})" if name != self.country else f"Country: {name}"
            )
        if self.group_name and not self.natural_person:
            lines.append(f'Parent group: "{self.group_name}"')
            lines.append("A fact about the parent group is about the supplier's group: keep it.")
        return "\n".join(lines)

    def _entity_in(self, folded: str) -> bool:
        host = host_of(self.website) if self.website else None
        return names_supplier(folded, supplier_names(self.name), host, website_labels(host))

    def _group_in(self, folded: str) -> bool:
        if not self.group_name or self.natural_person:
            return False
        host = host_of(self.group_website) if self.group_website else None
        return names_group(folded, group_names(self.group_name), host, website_labels(host))

    def _on_group_website(self, source: SourceText) -> bool:
        if not self.group_name or self.natural_person or not self.group_website:
            return False
        host = host_of(self.group_website)
        own = host_of(source.url)
        return bool(host and own and _is_own(own, host))

    def via_group_website(self, source: SourceText) -> bool:
        """Whether the source was reached through the group's website for an entity without a
        website of its own (#229): a page of the group's website, which the collection crawls in
        that case, or a PDF linked from one, wherever hosted. It is the group's own claim."""
        if self.website or not self.group_name or self.natural_person:
            return False
        return through_website(source.url, self.group_website, source.linked_from_url)

    def names_entity(self, source: SourceText) -> bool:
        return self._entity_in(source.folded)

    def names_group(self, source: SourceText) -> bool:
        return self._group_in(source.folded) or self._on_group_website(source)

    def named_in(self, source: SourceText) -> bool:
        if self.natural_person:
            return True
        return self.names_entity(source) or self.names_group(source)

    def needs_passage(self, source: SourceText) -> bool:
        """Whether a fact of this source must name the supplier near its quote (#202): a
        third-party source, other than the group's own website and an official register (GLEIF).
        The supplier's own website and registry domains are `supplier_claim`; a natural person's
        name is redacted from the stored text, so the check cannot look for it."""
        return not (
            self.natural_person
            or source.source_type != "third_party"
            or is_official_register(source.url)
            or self._on_group_website(source)
        )

    def named_near(self, source: SourceText, quote: str, chars: int) -> bool:
        """Whether the supplier's name, its group's name or a website label is in the quote's
        passage (`passages`) at one of the places where the quote stands."""
        blank_lines = source.content_type == PDF_CONTENT_TYPE
        return any(
            self._entity_in(passage) or self._group_in(passage)
            for passage in passages(source.text, quote, chars, blank_lines)
        )

    def other_entity(self, source: SourceText, quote: str, chars: int) -> str | None:
        """The label name of another entity of the group the quote's passage is about (#209):
        the supplier's or the group's name followed by a legal form that is not the confirmed
        entity's (`GroupEntities`). Any source; None without a parent group and for a natural
        person."""
        if not self.group_name or self.natural_person:
            return None
        rules = group_entities(self.name, self.group_name, self.country)
        blank_lines = source.content_type == PDF_CONTENT_TYPE
        return rules.other_entity(quote, printed_passages(source.text, quote, chars, blank_lines))

    def group_level(self, source: SourceText) -> str | None:
        """The group's name when the source names the group and not the entity (#195). A page of
        the entity's own website is about the entity, whatever it names (unless the quote's
        passage names another entity of the group: `other_entity`, applied first). A source
        reached through the group's website (`via_group_website`) is the group's, whatever it
        names."""
        if self.via_group_website(source):
            return self.group_name
        if not self.group_name or self.natural_person or self.names_entity(source):
            return None
        own = host_of(self.website) if self.website else None
        host = host_of(source.url)
        if own and host and _is_own(host, own):
            return None
        return self.group_name if self.names_group(source) else None


@dataclass(frozen=True)
class Kept:
    value: str
    quote: str
    quote_redacted: bool
    source: SourceText
    group_level: str | None = None


@dataclass
class Tally:
    grounding_failures: int = 0
    invalid_items: int = 0
    # Of the grounding failures: third-party facts whose quote's passage does not name the
    # supplier (#202). Logged as `not_named_near_quote`, never stored apart.
    not_named_near_quote: int = 0
    # Of the grounding failures: values of an `entity_specific` field whose quote's passage is
    # about another entity of the group (#209). Logged as `other_group_entity`.
    other_group_entity: int = 0
    # Values of a `list` field kept by `judge` beyond `LIST_MAX_ENTRIES` (#230): not stored,
    # counted in the log line only (`list_over_cap`).
    list_over_cap: int = 0


# The values kept per field: one for an ordinary field, up to `LIST_MAX_ENTRIES` for a `list`
# field (#230), in canonical order.
KeptValues = dict[str, list[Kept]]


def chunks(text: str, size: int) -> Iterator[str]:
    """`text` in pieces of at most `size` characters, cut at a line or a word when there is one in
    the second half of the piece (CJK text has none and is cut where the size ends)."""
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = max(text.rfind("\n", start, end), text.rfind(" ", start, end))
            if cut > start + size // 2:
                end = cut
        yield text[start:end]
        start = end


LIST_MARK: Final = f"(list: one item per entry, at most {LIST_MAX_ENTRIES})"


def fields_text(fields: list[FieldDefinition]) -> str:
    return "\n".join(
        f"- {item.id} {LIST_MARK}: {item.extraction_hint}"
        if item.list
        else f"- {item.id}: {item.extraction_hint}"
        for item in fields
    )


def field_complete(item: FieldDefinition, kept: KeptValues) -> bool:
    """Whether a field needs no more values: an ordinary field once one is kept, a `list` field
    once it holds `LIST_MAX_ENTRIES` entries (#230)."""
    values = kept.get(item.id, [])
    return len(values) >= LIST_MAX_ENTRIES if item.list else bool(values)


def take(
    item: FieldExtraction,
    source: SourceText,
    tally: Tally,
    requested: dict[str, FieldDefinition],
    kept: KeptValues,
    limits: ExtractionSettings | None = None,
    supplier: Supplier | None = None,
) -> None:
    """One item of an answer, in canonical order: judged (`judge`) and kept when it passes. An
    ordinary field keeps the first value found; a `list` field merges each value under the rule
    of `app.list_fields.add_entry` (#230). Shared by both concurrency paths, the targeted search
    for empty fields and the evaluation harness."""
    if item.status != "found":
        return
    definition = requested.get(item.field)
    is_list = definition is not None and definition.list
    if not is_list and item.field in kept:
        return  # first found wins
    result = judge(item, source, tally, requested, limits, supplier)
    if result is None:
        return
    if not is_list:
        kept[item.field] = [result]
        return
    entries = kept.setdefault(item.field, [])
    if add_entry(entries, result, lambda entry: entry.value) is Merged.OVER_CAP:
        tally.list_over_cap += 1


def groups_of(definition: ProfileDefinition) -> list[tuple[str, list[FieldDefinition]]]:
    """The field groups: the sections of the definition, with their `fact` fields only."""
    groups = []
    for section in definition.sections:
        facts = [item for item in section.fields if item.kind == "fact"]
        if facts:
            groups.append((section.id, facts))
    return groups


def judge(
    item: FieldExtraction,
    source: SourceText,
    tally: Tally,
    requested: dict[str, FieldDefinition],
    limits: ExtractionSettings | None = None,
    supplier: Supplier | None = None,
) -> Kept | None:
    """The grounding check of one `found` item, counted on `tally` when it is discarded.

    An item the model marks as not about the supplier is discarded, and so is any item of a
    third-party source whose text never names the supplier (#140), or does not name it near the
    quote (#202, `Supplier.named_near`). A value whose quote's passage is about another entity of
    the group (#209, `Supplier.other_entity`) is discarded for an `entity_specific` field and
    labelled with that entity otherwise, whatever the source."""
    if (
        item.field not in requested
        or item.value is None
        or item.quote is None
        or item.source_id is None
    ):
        tally.invalid_items += 1  # not a field that was asked for: not an answer to the request
        return None
    quote = item.quote.strip()
    limits = limits or ExtractionSettings()
    if not item.about_supplier or (
        supplier is not None
        and source.source_type == "third_party"
        and not supplier.named_in(source)
    ):
        tally.grounding_failures += 1
        return None
    if (
        item.source_id.strip() != str(source.id)  # a source that is not the one given
        or len(quote) > MAX_QUOTE_CHARS
        or not quote_in_text(quote, source.normalised)
        or not quote_long_enough(quote, limits.min_quote_chars, limits.min_quote_chars_cjk)
    ):
        tally.grounding_failures += 1
        return None
    if (
        supplier is not None
        and supplier.needs_passage(source)
        and not supplier.named_near(source, quote, limits.passage_chars)
    ):
        tally.grounding_failures += 1
        tally.not_named_near_quote += 1
        return None
    other = (
        supplier.other_entity(source, quote, limits.passage_chars) if supplier is not None else None
    )
    if other is not None and requested[item.field].entity_specific:
        # A value of the confirmed entity alone, read about another entity of its group (#209).
        tally.grounding_failures += 1
        tally.other_group_entity += 1
        return None
    language = supplier.language if supplier is not None else "en"
    if not value_supported(item.value, quote, language):  # a guard on figures: counted as invalid
        tally.invalid_items += 1
        return None
    if other is not None:
        group: str | None = other
    else:
        group = supplier.group_level(source) if supplier is not None else None
    if supplier is not None and supplier.via_group_website(source):
        # Reached through the group's website (#229): the group's own claim, never third-party.
        source = replace(source, source_type="supplier_claim")
    elif group is not None and supplier is not None and supplier.group_website:
        own = host_of(supplier.group_website)
        host = host_of(source.url)
        if own and host and _is_own(host, own):
            # The group's own website is the group's own claim, not the entity's.
            source = replace(source, source_type="supplier_claim")
    return Kept(item.value.strip(), quote, is_redacted_quote(quote), source, group)


def ask(
    context: StageContext,
    client: StructuringClient,
    gate: RedactionGate,
    redaction: IdentityRedaction,
    prompts: PromptSet,
    source: SourceText,
    chunk: str,
    requested: list[FieldDefinition],
    supplier: Supplier | None = None,
) -> tuple[list[FieldExtraction], int]:
    """The single call site of the model for extraction: the validated items of the answer, and
    the number of items dropped as invalid (after one retry).

    The source text is already redacted in `Source.redacted_text` (the detector ran when it was
    stored). It passes the fast pass (`RedactionGate.redact_stored`: suppression list, identity,
    emails, phones; no detector), which is the only way to a `RedactedText` from stored text that
    skips the detector. Everything else in the data (the field list, the supplier line) goes
    through the full gate, like every other text sent to a provider.
    """
    marker = f"@@{uuid.uuid4().hex}@@"
    values = {"fields": fields_text(requested), "source_id": str(source.id), "source_text": marker}
    if "supplier" in prompts.placeholders(PROMPT_ID):
        # Passes the gate below with the rest of the data. A caller without an identity (the
        # reference-set harness) gets a neutral line, never a missing value.
        values["supplier"] = supplier.text() if supplier else "Legal name: not given"
    if "language" in prompts.placeholders(PROMPT_ID):
        values["language"] = supplier.language if supplier else "en"
    rendered = prompts.render(PROMPT_ID, values)
    log_render(rendered)
    head, found, tail = rendered.data.partition(marker)
    if not found or marker in tail:
        raise ValueError("the extraction prompt must use source_text exactly once")

    def full(part: str) -> RedactedText:
        return gate.redact(
            part,
            person_names=redaction.person_names,
            addresses=redaction.addresses,
            company_names=redaction.company_names,
        )

    if source.stored is None:
        body = full(chunk)  # text that is not from a stored source: the detector runs
    else:
        body = gate.redact_stored(
            source.stored.piece(chunk),
            person_names=redaction.person_names,
            addresses=redaction.addresses,
        )
    data = concat([full(head), body, full(tail)])
    request = StructuringRequest(
        instructions=rendered.instructions, data=data, max_output_tokens=MAX_OUTPUT_TOKENS
    )
    valid: list[FieldExtraction] = []
    invalid = 0
    for _ in range(1 + client.max_retries):  # a retry is a call: it counts against the budget
        context.check_stop()
        try:
            answer = client.structure(request, FieldExtractionAnswer, context.call_context)
        except StructuredOutputInvalid:
            # The whole answer was unusable after the client's retry: every item is lost.
            return [], len(requested)
        valid, invalid = [], 0
        for raw in answer.extractions:
            try:
                fields = raw.model_dump()
                if fields["about_supplier"] is None:
                    del fields["about_supplier"]  # absent means true
                valid.append(FieldExtraction.model_validate(fields))
            except ValidationError:
                invalid += 1
        if invalid == 0:
            break
    return valid, invalid


def make_extraction_stage(
    definition: ProfileDefinition,
    prompts: PromptSet,
    settings: ExtractionSettings | None = None,
    gap_search: Callable[[StageContext], None] | None = None,
) -> Stage:
    """The stage. `gap_search` (#191, `app.extraction.gap_search`) runs once every section was
    examined, also when an earlier execution stored them all; it records itself on the run and is
    never made twice."""
    limits = settings or load_extraction_settings()
    groups = groups_of(definition)

    def stage(context: StageContext) -> StageOutcome | None:
        outcome = extract(context)
        if gap_search is not None:
            gap_search(context)
        return outcome

    def extract(context: StageContext) -> StageOutcome | None:
        database = context.database
        sources, redaction, supplier = _load(database, context.run_id, prompts)
        with database.session() as db:
            stored = set(db.scalars(select(Fact.field).where(Fact.run_id == context.run_id)))
        todo = [(name, items) for name, items in groups if any(i.id not in stored for i in items)]
        if not todo:
            return None
        gate = gate_for(database)
        # Create the client once before the batch loop; if there are no sources, no call will be
        # made and the client is not needed.
        client: StructuringClient | None = _client(context.providers) if sources else None
        for batch in _batches(todo, limits.groups_per_call):
            section_of = {item.id: name for name, items in batch for item in items}
            tallies = {name: Tally() for name, _items in batch}
            kept: KeptValues = {}
            # The website comes from the confirmed identity, never from the model (#158).
            website = _website_kept(sources, supplier)
            if website is not None:
                kept[WEBSITE_FIELD] = [website]
            pending = [item for _name, items in batch for item in items if item.id != WEBSITE_FIELD]
            if limits.extract_concurrency == 1:
                # Sequential path: identical to #147.
                try:
                    for source in sources:
                        if not pending:
                            break
                        for chunk in chunks(source.text, limits.max_input_chars):
                            if not pending:
                                break
                            wanted = {item.id: item for item in pending}
                            answered, dropped = _ask_safely(
                                context,
                                client,  # type: ignore[arg-type]  # non-None when sources exist
                                gate,
                                redaction,
                                prompts,
                                source,
                                chunk,
                                pending,
                                supplier,
                            )
                            _count_dropped(tallies, section_of, pending, answered, dropped)
                            for item in answered:
                                tally = tallies[section_of.get(item.field, batch[0][0])]
                                take(item, source, tally, wanted, kept, limits, supplier)
                            pending = [i for i in pending if not field_complete(i, kept)]
                except RunBudgetExhausted:
                    # The budget ended this batch part-way (#30): keep the values already found and
                    # store nothing for the fields not examined (a `not_found` there would say "No
                    # public evidence found" of text that was never read). The run ends `partial`.
                    for name, items in batch:
                        _store(context, name, items, kept, tallies[name], complete=False)
                    raise
            else:
                # Concurrent path: all (source, chunk) pairs submitted to a ThreadPoolExecutor.
                try:
                    if pending:
                        if client is None:
                            raise DependencyUnavailable("structuring_provider")
                        _fill_concurrent(
                            sources,
                            pending,
                            kept,
                            tallies,
                            section_of,
                            batch,
                            limits,
                            context,
                            client,
                            gate,
                            redaction,
                            prompts,
                            supplier,
                        )
                except BaseException:
                    # Budget exhausted, stop signal, or provider dependency error: store the facts
                    # that arrived before the interruption (complete=False leaves unexamined fields
                    # unrecorded, identical to the sequential partial-run behaviour).
                    for name, items in batch:
                        _store(context, name, items, kept, tallies[name], complete=False)
                    raise
            for name, items in batch:
                _store(context, name, items, kept, tallies[name])
        return None

    return stage


def _website_kept(sources: list[SourceText], supplier: Supplier | None) -> Kept | None:
    """The `website` fact (#158): the identity's website, quoted by the address of the first stored
    source (canonical order) on that domain; None when there is no website or no such source."""
    own = host_of(supplier.website) if supplier and supplier.website else None
    if supplier is None or supplier.website is None or own is None:
        return None
    for source in sources:
        host = host_of(source.url)
        if host is not None and _is_own(host, own):
            return Kept(
                value=supplier.website,
                quote=source.url[:300],
                quote_redacted=False,
                source=replace(source, source_type="supplier_claim"),
            )
    return None


def _fill_concurrent(
    sources: list[SourceText],
    pending: list[FieldDefinition],
    kept: KeptValues,
    tallies: dict[str, Tally],
    section_of: dict[str, str],
    batch: list[tuple[str, list[FieldDefinition]]],
    limits: ExtractionSettings,
    context: StageContext,
    client: StructuringClient,
    gate: RedactionGate,
    redaction: IdentityRedaction,
    prompts: PromptSet,
    supplier: Supplier | None,
) -> None:
    """Submit all (source, chunk) calls for the batch to a ThreadPoolExecutor and merge results.

    Results are merged into `kept` and `tallies` in canonical order: sources in `(fetched_at,
    url)` order (the order of `sources`), chunks in position order within each source. First found
    per field wins; a `list` field merges its values in that order (#230), so concurrency 1 and n
    store the same entries for the same answers. If any future raises, the exception is re-raised
    after merging completed results so that callers can store the partial facts before
    propagating it.
    """
    # Build all pairs in canonical order. `sources` is already in (fetched_at, url) order from
    # `_load`; chunks are yielded in position order by `chunks`.
    pairs: list[tuple[SourceText, str]] = [
        (source, chunk)
        for source in sources
        for chunk in chunks(source.text, limits.max_input_chars)
    ]
    if not pairs:
        return

    n = limits.extract_concurrency
    # results[i] = (answered, dropped) for pair i, or None if the future did not complete.
    results: list[tuple[list[FieldExtraction], int] | None] = [None] * len(pairs)
    first_exc: BaseException | None = None

    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as executor:
        future_to_idx: dict[concurrent.futures.Future[tuple[list[FieldExtraction], int]], int] = {}
        for i, (source, chunk) in enumerate(pairs):
            future = executor.submit(
                _ask_safely,
                context,
                client,
                gate,
                redaction,
                prompts,
                source,
                chunk,
                pending,
                supplier,
            )
            future_to_idx[future] = i

        for future in concurrent.futures.as_completed(future_to_idx):
            i = future_to_idx[future]
            try:
                results[i] = future.result()
            except concurrent.futures.CancelledError:
                pass  # cancelled after a budget/stop/dependency signal; skip
            except BaseException as exc:
                if first_exc is None:
                    first_exc = exc
                # Cancel queued futures only on budget/stop signals; a provider error on one
                # call must not prevent other already-queued calls from running.
                if isinstance(exc, (RunBudgetExhausted, RunStopped)):
                    for f in future_to_idx:
                        f.cancel()

    # Merge in canonical order. `pairs` is in source/chunk order, so iterating it in index order
    # gives the canonical merge sequence: first found per field wins.
    wanted = {item.id: item for item in pending}
    for i, (source, _chunk) in enumerate(pairs):
        result_i = results[i]
        if result_i is None:
            continue
        answered, dropped = result_i
        _count_dropped(tallies, section_of, pending, answered, dropped)
        for extr in answered:
            tally = tallies[section_of.get(extr.field, batch[0][0])]
            take(extr, source, tally, wanted, kept, limits, supplier)

    if first_exc is not None:
        raise first_exc


def _batches(
    todo: list[tuple[str, list[FieldDefinition]]], per_call: int
) -> list[list[tuple[str, list[FieldDefinition]]]]:
    """The groups in batches of `per_call` consecutive groups (0: all in one batch)."""
    size = per_call if per_call > 0 else max(len(todo), 1)
    return [todo[start : start + size] for start in range(0, len(todo), size)]


def _count_dropped(
    tallies: dict[str, Tally],
    section_of: dict[str, str],
    pending: list[FieldDefinition],
    answered: list[FieldExtraction],
    dropped: int,
) -> None:
    """Items dropped as invalid, counted on the sections of the call. An unusable answer loses
    every field of the call: each section is charged its own pending fields. Otherwise the
    dropped items name no known field and go to the first section of the call."""
    if dropped == 0:
        return
    if not answered and dropped == len(pending):
        for item in pending:
            tallies[section_of[item.id]].invalid_items += 1
        return
    tallies[section_of[pending[0].id]].invalid_items += dropped


def _client(providers: Providers | None) -> StructuringClient:
    if providers is None:
        raise DependencyUnavailable("structuring_provider")
    try:
        return providers.structuring()
    except ProviderError as error:
        logger.warning("The structuring provider is not usable")
        raise DependencyUnavailable("structuring_provider", error) from None


def _ask_safely(
    context: StageContext,
    client: StructuringClient,
    gate: RedactionGate,
    redaction: IdentityRedaction,
    prompts: PromptSet,
    source: SourceText,
    chunk: str,
    pending: list[FieldDefinition],
    supplier: Supplier | None = None,
) -> tuple[list[FieldExtraction], int]:
    try:
        return ask(context, client, gate, redaction, prompts, source, chunk, pending, supplier)
    except ProviderError as error:
        # An outage (StructuredOutputInvalid is handled in `ask`): the run pauses and resumes.
        logger.warning("Structuring provider call failed: %s", type(error).__name__)
        raise DependencyUnavailable("structuring_provider", error) from None


def _load(
    database: Database, run_id: uuid.UUID, prompts: PromptSet
) -> tuple[list[SourceText], IdentityRedaction, Supplier | None]:
    # A prompt set that does not name the language keeps writing the values in English.
    names_language = "language" in prompts.placeholders(PROMPT_ID)
    with database.session() as db:
        run = db.get(ProfileRun, run_id)
        identity = (
            db.scalar(select(SupplierIdentity).where(SupplierIdentity.id == run.identity_id))
            if run
            else None
        )
        website = identity.website if identity else None
        registry_hosts = registry_domains(identity.registry_ids if identity else None)
        # The group's website types its sources only for an entity of a group (#195, #229).
        group_website = (
            identity.group_website
            if identity and identity.group_name and not identity.natural_person
            else None
        )
        rows = list(
            db.scalars(
                select(Source)
                .where(Source.run_id == run_id)
                .order_by(Source.fetched_at, Source.url)
            )
        )
        urls = {row.id: row.url for row in rows}
        sources = [
            SourceText(
                id=row.id,
                url=row.url,
                fetched_at=row.fetched_at,
                author=row.author,
                text=row.redacted_text,
                stored=StoredSourceText.of(row),
                source_type=classify_source(
                    row.url,
                    website,
                    registry_hosts,
                    urls.get(row.linked_from_source_id) if row.linked_from_source_id else None,
                    group_website,
                ),
                publisher=host_of(row.url) or row.url[:300],
                normalised=normalise(row.redacted_text),
                folded=fold(row.redacted_text),
                content_type=row.content_type,
                linked_from_url=(
                    urls.get(row.linked_from_source_id) if row.linked_from_source_id else None
                ),
            )
            for row in rows
        ]
        supplier = (
            Supplier(
                identity.legal_name,
                identity.website,
                identity.country,
                identity.natural_person,
                identity.group_name,
                identity.group_website,
                run.profile_language if run and names_language else "en",
            )
            if identity
            else None
        )
        return sources, identity_redaction(db, run_id), supplier


def _store(
    context: StageContext,
    section_id: str,
    items: list[FieldDefinition],
    kept: KeptValues,
    tally: Tally,
    complete: bool = True,
) -> None:
    """One transaction for the section: its facts and its counts, or nothing. A section that was
    not completed (the run budget, #30) stores only the facts that were found. A `list` field
    stores one fact per entry, entry n under `entry_key(field, n)` (#230)."""
    with context.database.session() as db:
        run = db.scalar(select(ProfileRun).where(ProfileRun.id == context.run_id).with_for_update())
        if run is None:
            return
        stored = set(db.scalars(select(Fact.field).where(Fact.run_id == context.run_id)))
        if any(item.id in stored for item in items):
            return  # another execution stored this section first: counted there, not twice
        for item in items:
            values = kept.get(item.id, [])
            if not complete and not values:
                continue
            if not values:
                db.add(
                    Fact(
                        run_id=context.run_id,
                        organisation_id=context.organisation_id,
                        section=section_id,
                        field=item.id,
                        status="not_found",
                    )
                )
            for n, result in enumerate(values, start=1):
                fact = Fact(
                    run_id=context.run_id,
                    organisation_id=context.organisation_id,
                    section=section_id,
                    field=entry_key(item.id, n),
                )
                fill_fact(fact, result)
                db.add(fact)
        run.grounding_failures += tally.grounding_failures
        run.invalid_items += tally.invalid_items
        db.commit()
    logger.info(
        "Extraction for run %s, section %s: %d of %d fields kept, %d grounding failures, "
        "%d invalid items (grounding failures by reason: not_named_near_quote=%d, "
        "other_group_entity=%d), list_over_cap=%d",
        context.run_id,
        section_id,
        sum(1 for item in items if kept.get(item.id)),
        len(items),
        tally.grounding_failures,
        tally.invalid_items,
        tally.not_named_near_quote,
        tally.other_group_entity,
        tally.list_over_cap,
    )


def fill_fact(fact: Fact, result: Kept) -> None:
    """A kept value on its fact row: `proposed`, with its quote, source and labels."""
    fact.status = "proposed"
    fact.value, fact.quote = result.value, result.quote
    fact.quote_redacted = result.quote_redacted
    fact.source_id, fact.source_url = result.source.id, result.source.url
    fact.source_type = result.source.source_type
    fact.group_level = result.group_level
    fact.publisher = result.source.publisher[:300]
    fact.author = result.source.author
    fact.fetched_at = result.source.fetched_at
