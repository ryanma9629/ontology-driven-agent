"""pgvector-backed T-Box recall index (SPEC §7, §9, §11; ADR-0002).

Hybrid recall over the T-Box only:

- Exact match on names, aliases, and property/link/action names; exact
  hits always rank first with score 1.0.
- Semantic match via pgvector cosine similarity over a per-object-type
  embedding blob; hits below the threshold are dropped.
- Merged results are capped (hard cap 16) and bounded by a token budget
  (default 2000); the recall unit is the concept card (one Object Type).

The index table lives in an ``oda`` schema inside the tenant's
PostgreSQL, keyed by the T-Box snapshot hash (ADR-0005).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal, Optional, Sequence

import sqlalchemy as sa

from ...tbox.model import LinkDef, TBox
from .embed import Embedder
from .errors import RecallError

_WORD_RE = re.compile(r"[a-z0-9_]+")
OntologyKind = Literal["object_type", "rule"]


def tbox_hash(tbox: TBox) -> str:
    """Content hash of a T-Box (SPEC §11: snapshot versioning)."""
    canonical = json.dumps(
        tbox.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ConceptCard:
    """The recall unit: a compact Object Type or Rule summary."""

    kind: OntologyKind
    name: str
    domains: tuple[str, ...]
    description: str
    payload: dict[str, Any]
    score: float


@dataclass
class RecallResult:
    cards: list[ConceptCard]
    exact_matches: int


class RecallIndex:
    def __init__(
        self,
        engine: sa.Engine,
        embedder: Embedder,
        schema: str = "oda",
        table: str = "recall_index",
        threshold: Optional[float] = None,
        token_budget: Optional[int] = None,
        hard_cap: Optional[int] = None,
        top_k: Optional[int] = None,
    ) -> None:
        from ...runtime.config import DEFAULT_CONFIG

        rc = DEFAULT_CONFIG.recall
        self._engine = engine
        self._embedder = embedder
        self._schema = schema
        self._table = table
        self._qualified = f"{schema}.{table}"
        self._threshold = rc.threshold if threshold is None else threshold
        self._token_budget = rc.token_budget if token_budget is None else token_budget
        self._hard_cap = rc.hard_cap if hard_cap is None else hard_cap
        self._default_top_k = rc.top_k if top_k is None else top_k

    # -- schema ---------------------------------------------------------

    def ensure_schema(self) -> None:
        """Create the extension, schema, and index table if missing.

        If the table exists with a different embedding dimension (e.g. the
        embedder changed), it is dropped and recreated — embeddings are
        fully derived from the T-Box, so reindexing is cheap.
        """
        expected = f"vector({self._embedder.dimension})"
        with self._engine.begin() as conn:
            conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.execute(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{self._schema}"'))
            columns = dict(conn.execute(
                sa.text(
                    """
                    SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod)
                    FROM pg_attribute a
                    JOIN pg_class c ON c.oid = a.attrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema AND c.relname = :table
                      AND a.attname IN ('embedding', 'kind', 'domains')
                    """
                ),
                {"schema": self._schema, "table": self._table},
            ).all())
            current = columns.get("embedding")
            if columns and (
                current != expected
                or columns.get("kind") != "text"
                or columns.get("domains") != "text[]"
            ):
                conn.execute(sa.text(f"DROP TABLE IF EXISTS {self._qualified}"))
                current = None
            if current is None:
                conn.execute(
                    sa.text(
                        f"""
                        CREATE TABLE {self._qualified} (
                            snapshot_hash TEXT NOT NULL,
                            kind          TEXT NOT NULL,
                            entry_id      TEXT NOT NULL,
                            domains       TEXT[] NOT NULL DEFAULT '{{}}',
                            name          TEXT NOT NULL,
                            tokens        TEXT[] NOT NULL DEFAULT '{{}}',
                            embedding     vector({self._embedder.dimension}) NOT NULL,
                            PRIMARY KEY (snapshot_hash, kind, entry_id)
                        )
                        """
                    )
                )

    # -- indexing -------------------------------------------------------

    def index_tbox(self, tbox: TBox, snapshot_hash: str) -> int:
        """(Re)index a T-Box snapshot; returns the number of entries."""
        self.ensure_schema()
        rows = []
        for name, ot in tbox.object_types.items():
            rows.append(self._entry(snapshot_hash, "object_type", name, (ot.domain,) if ot.domain else (), ot))
        if tbox.version >= 3:
            for name, rule in tbox.rules.items():
                rows.append(self._entry(snapshot_hash, "rule", name, tuple(rule.domains), rule))
        embeddings = self._embedder.embed([row["text"] for row in rows])
        insert = sa.text(
            f"""
            INSERT INTO {self._qualified}
                (snapshot_hash, kind, entry_id, domains, name, tokens, embedding)
            VALUES (:snapshot_hash, :kind, :entry_id, :domains, :name, :tokens,
                    CAST(:embedding AS vector))
            """
        )
        with self._engine.begin() as conn:
            conn.execute(
                sa.text(f"DELETE FROM {self._qualified} WHERE snapshot_hash = :h"),
                {"h": snapshot_hash},
            )
            for row, vector in zip(rows, embeddings):
                conn.execute(insert, {**row, "embedding": _vector_literal(vector)})
        return len(rows)

    # -- recall ---------------------------------------------------------

    def recall(
        self,
        tbox: TBox,
        snapshot_hash: str,
        query: str,
        top_k: Optional[int] = None,
        domain: Optional[str] = None,
        threshold: Optional[float] = None,
        token_budget: Optional[int] = None,
        kinds: Sequence[OntologyKind] | None = None,
    ) -> RecallResult:
        top_k = self._default_top_k if top_k is None else top_k
        threshold = self._threshold if threshold is None else threshold
        token_budget = self._token_budget if token_budget is None else token_budget
        query = query.strip()
        if not query:
            raise RecallError("validation_error", "query must not be empty")
        if top_k < 1:
            raise RecallError("validation_error", "top_k must be >= 1")
        if not 0.0 <= threshold <= 1.0:
            raise RecallError("validation_error", "threshold must be between 0 and 1")
        if token_budget < 1:
            raise RecallError("validation_error", "token_budget must be >= 1")
        if kinds is not None and (not kinds or any(kind not in {"object_type", "rule"} for kind in kinds)):
            raise RecallError("validation_error", "kinds must contain object_type and/or rule")
        top_k = min(top_k, self._hard_cap)
        selected_kinds: tuple[OntologyKind, ...] = tuple(
            kinds or (("object_type", "rule") if tbox.version >= 3 else ("object_type",))
        )  # type: ignore[arg-type]

        self.ensure_schema()
        with self._engine.connect() as conn:
            indexed = conn.execute(
                sa.text(f"SELECT 1 FROM {self._qualified} WHERE snapshot_hash = :h LIMIT 1"),
                {"h": snapshot_hash},
            ).first()
        if indexed is None:
            raise RecallError(
                "not_found",
                f"snapshot {snapshot_hash[:12]}… is not indexed; run index first",
            )

        # exact match (in-memory; the T-Box is the source of truth)
        exact: list[tuple[OntologyKind, str]] = []
        for name, ot in tbox.object_types.items():
            if "object_type" not in selected_kinds or (domain is not None and ot.domain != domain):
                continue
            if self._exact_match(query, name, ot):
                exact.append(("object_type", name))
        if "rule" in selected_kinds:
            for name, rule in tbox.rules.items():
                if domain is not None and domain not in rule.domains:
                    continue
                if self._exact_match(query, name, rule):
                    exact.append(("rule", name))
        exact_names = set(exact)

        # semantic match (pgvector), excluding exact hits
        query_vec = _vector_literal(self._embedder.embed([query])[0])
        sql = sa.text(
            f"""
            SELECT kind, entry_id,
                   1 - (embedding <=> CAST(:q AS vector)) AS sim
            FROM {self._qualified}
            WHERE snapshot_hash = :h
              AND 1 - (embedding <=> CAST(:q AS vector)) >= :threshold
              AND kind = ANY(:kinds)
              {"AND :domain = ANY(domains)" if domain is not None else ""}
              {"AND NOT ((kind, entry_id) IN (SELECT * FROM unnest(CAST(:exact_kinds AS text[]), CAST(:exact_ids AS text[]))))" if exact_names else ""}
            ORDER BY embedding <=> CAST(:q AS vector)
            LIMIT :n
            """
        )
        params: dict = {
            "q": query_vec,
            "h": snapshot_hash,
            "threshold": threshold,
            "n": top_k, "kinds": list(selected_kinds),
        }
        if domain is not None:
            params["domain"] = domain
        if exact_names:
            params["exact_kinds"] = [kind for kind, _ in exact_names]
            params["exact_ids"] = [name for _, name in exact_names]

        with self._engine.connect() as conn:
            semantic = [
                ((row[0], row[1]), float(row[2])) for row in conn.execute(sql, params).all()
            ]

        # merge: exact first (T-Box declaration order), then semantic by score
        ranked: list[tuple[tuple[OntologyKind, str], float]] = [(entry, 1.0) for entry in exact]
        ranked.extend(semantic)

        cards: list[ConceptCard] = []
        total_tokens = 0
        for (kind, name), score in ranked:
            card = self._card(tbox, kind, name, score)
            tokens = self._card_tokens(card)
            if len(cards) >= top_k:
                break
            if cards and total_tokens + tokens > token_budget:
                break
            cards.append(card)
            total_tokens += tokens

        return RecallResult(cards=cards, exact_matches=len(exact))

    # -- helpers --------------------------------------------------------

    def _entry(
        self,
        snapshot_hash: str,
        kind: OntologyKind,
        name: str,
        domains: tuple[str, ...],
        entry: object,
    ) -> dict[str, Any]:
        return {
            "snapshot_hash": snapshot_hash,
            "kind": kind,
            "entry_id": name,
            "domains": list(domains),
            "name": name,
            "tokens": self._tokens(name, entry),
            "text": self._blob(name, entry, kind),
        }

    def _tokens(self, name: str, ot: object) -> list[str]:
        """Exact-match vocabulary of an Object Type (SPEC §9: name + aliases).

        Property, link, and action names are deliberately excluded: they
        stay in the semantic blob, so a query word that merely coincides
        with a link name (e.g. 'customers' on Employee) cannot hijack the
        exact-match slot.
        """
        toks = {name.lower()}
        toks.update(alias.lower() for alias in ot.aliases)
        if hasattr(ot, "code"):
            toks.add(ot.code.lower()) if ot.code else None
            toks.add(ot.name.lower())
        return sorted(toks)

    def _exact_match(self, query: str, name: str, ot: object) -> bool:
        normalized = query.lower()
        words = set(_WORD_RE.findall(normalized))
        tokens = set(self._tokens(name, ot))
        return normalized in tokens or bool(words & tokens)

    def _blob(self, name: str, ot: object, kind: OntologyKind) -> str:
        """The semantic embedding text of an Object Type."""
        if kind == "rule":
            return (
                f"{name}. Code: {ot.code or ''}. Name: {ot.name}. "
                f"Aliases: {', '.join(ot.aliases)}. Purpose: {ot.purpose or ''}. "
                f"Definition: {ot.definition}. Domains: {', '.join(ot.domains)}."
            )
        props = ", ".join(
            f"{p} ({prop.type})"
            for p, prop in ot.properties.items()
            if prop.visibility == "public"
        )
        links = ", ".join(f"{l} -> {link.target}" for l, link in ot.links.items())
        actions = "; ".join(
            f"{name}: {action.description} (aliases: {', '.join(action.aliases)})"
            for name, action in ot.actions.items()
        )
        return (
            f"{name}. {ot.description} "
            f"Properties: {props}. Links: {links}. Actions: {actions}."
        )

    def _card(self, tbox: TBox, kind: OntologyKind, name: str, score: float) -> ConceptCard:
        if kind == "rule":
            rule = tbox.rules[name]
            return ConceptCard(
                kind=kind,
                name=name,
                domains=tuple(rule.domains),
                description=rule.definition,
                payload={"code": rule.code, "display_name": rule.name, "purpose": rule.purpose},
                score=score,
            )
        ot = tbox.object_types[name]
        return ConceptCard(
            kind=kind,
            name=name,
            domains=(ot.domain,) if ot.domain else (),
            description=ot.description,
            payload={
                "domain": ot.domain,
                "properties": {
                    property_name: prop.type
                    for property_name, prop in ot.properties.items()
                    if prop.visibility == "public"
                },
                "links": {
                    link_name: _link_card_payload(link)
                    for link_name, link in ot.links.items()
                },
                "actions": {action_name: action.description for action_name, action in ot.actions.items()},
            },
            score=score,
        )

    def _card_tokens(self, card: ConceptCard) -> int:
        text = (
            f"{card.name} {card.description} "
            + json.dumps(card.payload, sort_keys=True)
        )
        return len(text) // 4 + 1


def _link_card_payload(link: LinkDef) -> dict[str, Any]:
    """Return the compact semantic Link contract for one recall card.

    A v4 Link has no legacy ``cardinality`` field: its two dimensions are
    distinct relationship facts.  Keep the old field only for a legacy T-Box
    that is still accepted during normalization.
    """
    payload = {"target": link.target}
    if link.multiplicity is not None:
        payload["multiplicity"] = link.multiplicity.model_dump()
    else:
        payload["cardinality"] = link.cardinality
    return payload


def _vector_literal(vector: Sequence[float]) -> str:
    """Render a float vector as a pgvector literal, e.g. '[0.1,0.2]'."""
    return "[" + ",".join(repr(float(v)) for v in vector) + "]"
