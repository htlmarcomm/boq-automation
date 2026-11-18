"""Stage 3 retrieval: lexical + embedding search over FAISS, per Cost Sheet Type.

The default embedder is LSA (TF-IDF + truncated SVD). It runs offline and needs no model
download. Set EMBEDDING_BACKEND=sentence-transformers to use a neural embedder instead;
nothing else changes.
"""
import threading

import numpy as np
import faiss
from scipy.sparse import hstack
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize

from app.core.config import get_settings
from app.services.item_master.normalize import (
    NOMINAL_TOLERANCE, Attrs, canon, extract_models, forms_conflict, model_base, norm_model, search_terms,
)
from app.services.item_master import exclusions
from app.services.item_master.processor import Component, contextually_reclassified, reclassified


class LsaEmbedder:
    def __init__(self, dims: int = 256):
        self.dims = dims
        self.svd: TruncatedSVD | None = None

    def fit(self, matrix) -> np.ndarray:
        n = min(self.dims, min(matrix.shape) - 1)
        if n < 2:
            return normalize(matrix.toarray().astype("float32"))
        self.svd = TruncatedSVD(n_components=n, random_state=7)
        return normalize(self.svd.fit_transform(matrix)).astype("float32")

    def encode(self, matrix) -> np.ndarray:
        if self.svd is None:
            return normalize(matrix.toarray().astype("float32"))
        return normalize(self.svd.transform(matrix)).astype("float32")


class HybridTextIndex:
    """Lexical (word + character TF-IDF) blended with an embedding search over FAISS.

    Shared by the Item Master index and the historical knowledge index, so both rank text
    the same way. scores() returns one similarity in 0..1 per document.
    """

    def __init__(self, docs: list[str], dims: int = 256):
        docs = docs or [""]
        self.size = len(docs)
        self.word = TfidfVectorizer(analyzer=search_terms, sublinear_tf=True)
        self.char = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), lowercase=False, sublinear_tf=True)
        self.word_m = self.word.fit_transform(docs)
        self.char_m = self.char.fit_transform(docs)
        self.neural = None
        if get_settings().embedding_backend == "sentence-transformers":
            from sentence_transformers import SentenceTransformer
            self.neural = SentenceTransformer(get_settings().embedding_model)
            vectors = self.neural.encode(docs, normalize_embeddings=True).astype("float32")
        else:
            self.lsa = LsaEmbedder(dims)
            vectors = self.lsa.fit(hstack([self.word_m, self.char_m]).tocsr())
        self.faiss = faiss.IndexFlatIP(vectors.shape[1])
        self.faiss.add(vectors)

    def scores(self, query: str, k: int = 40) -> np.ndarray:
        text = canon(query)
        qw, qc = self.word.transform([text]), self.char.transform([text])
        lexical = 0.65 * (self.word_m @ qw.T).toarray().ravel() + 0.35 * (self.char_m @ qc.T).toarray().ravel()
        if self.neural is not None:
            qv = self.neural.encode([text], normalize_embeddings=True).astype("float32")
        else:
            qv = self.lsa.encode(hstack([qw, qc]).tocsr())
        sims, ids = self.faiss.search(qv, min(self.size, max(k * 3, 100)))
        semantic = np.zeros(self.size)
        semantic[ids[0]] = np.clip(sims[0], 0, 1)
        return 0.6 * lexical + 0.4 * semantic


class ComponentIndex:
    def __init__(self, components: list[Component]):
        self.components = components
        self.model_map: dict[str, list[int]] = {}
        self.base_map: dict[str, list[int]] = {}  # model family: FXFSQ50 -> every FXFSQ50xxxx record
        for i, c in enumerate(components):
            for m in c.attrs.models:
                self.model_map.setdefault(m, []).append(i)
                if model_base(m):
                    self.base_map.setdefault(model_base(m), []).append(i)
        self.text = HybridTextIndex([c.search_text for c in components])

    def search(self, query: str, k: int = 40) -> list[tuple[Component, float]]:
        """Top candidates with a similarity in 0..1. Exact model hits always make the list."""
        if not self.components:
            return []
        blended = self.text.scores(query, k)
        order = list(np.argsort(-blended)[:k])
        for m in extract_models(canon(query)):
            for i in self.model_map.get(norm_model(m), []):
                if i not in order:
                    order.append(i)
        return [(self.components[i], float(blended[i])) for i in order]

    def by_models(self, models: set[str]) -> list[Component]:
        """Every record whose brief, description or Model column states one of these models,
        or another series of the same model family (FXFSQ50 finds FXFSQ50ARV16)."""
        seen, out = set(), []
        for m in models:
            m = norm_model(m)
            for i in self.model_map.get(m, []) + self.base_map.get(model_base(m), []):
                if i not in seen:
                    seen.add(i)
                    out.append(self.components[i])
        return out

    def by_spec(self, attrs: Attrs, limit: int = 40) -> list[Component]:
        """Equipment of the required capacity and a compatible unit type, from the whole index.
        Text search misses records such as "DAIKIN FXFSQ50ARV16 IDU UNIT" for "1.59 TR" under a
        cassette heading: their wording shares nothing with the line, only their specification."""
        keys = [k for k in ("tr", "hp", "cfm") if k in attrs.capacity]
        if not keys:
            return []
        ranked = []
        for c in self.components:
            has = c.attrs
            shared = [k for k in keys if k in has.capacity]
            if not shared or c.deprecated:
                continue
            gap = max(abs(attrs.capacity[k] - has.capacity[k]) / max(attrs.capacity[k], has.capacity[k], 1e-9)
                      for k in shared)
            if gap > NOMINAL_TOLERANCE or forms_conflict(attrs.forms, has.forms):
                continue
            if attrs.sides and has.sides and not attrs.sides & has.sides:
                continue
            ranked.append((gap, c))
        ranked.sort(key=lambda x: x[0])
        return [c for _, c in ranked[:limit]]

    def by_item_nos(self, item_nos: set[str]) -> list[Component]:
        return [c for c in self.components if c.item_no in item_nos]


class MasterIndexes:
    """One FAISS index per Cost Sheet Type, so filtering happens before any search.

    overrides maps Item No -> the Cost Sheet Type that verified historical BOQs (or approved
    corrections) give it. Such a record is indexed under that type, so a component the Item
    Master lists as Lowside but verified BOQs use as Highside is found by a Highside search.
    The Item Master's own value is kept on the record as master_cost_sheet_type.
    """

    def __init__(self, components: list[Component], overrides: dict[str, str] | None = None):
        overrides = overrides or {}
        components = exclusions.mark(components)
        # Verified knowledge first; otherwise a record whose own wording contradicts its master type
        # (installation work filed under supply) is filed under the type its function says.
        components = [reclassified(c, overrides[c.item_no]) if overrides.get(c.item_no, c.cost_sheet_type)
                      != c.cost_sheet_type else c if c.item_no in overrides else contextually_reclassified(c)
                      for c in components]
        # Every record stays findable by Item No. (for traceability and to refuse it by name), but
        # an excluded one is in no index and no list below: nothing can retrieve or rank it.
        self.by_no = {c.item_no: c for c in components}
        self.excluded: dict[str, str] = {c.item_no: c.excluded for c in components if c.excluded}
        self.excluded_models: set[str] = {m for c in components if c.excluded for m in c.attrs.models}
        components = [c for c in components if not c.excluded]
        self.components = components
        self.eligible = frozenset(c.item_no for c in components)
        self.by_type: dict[str, list[Component]] = {}
        for c in components:
            self.by_type.setdefault(c.cost_sheet_type, []).append(c)
        self._indexes: dict[str, ComponentIndex] = {}
        self._lock = threading.Lock()
        # Every model the master states anywhere, for recognising models written with spaces.
        self.models: set[str] = {m for c in components for m in c.attrs.models}

    def index(self, cost_sheet_type: str) -> ComponentIndex:
        """Built on first use. Locked so parallel lines never build the same index twice."""
        found = self._indexes.get(cost_sheet_type)
        if found is not None:
            return found
        with self._lock:
            if cost_sheet_type not in self._indexes:
                self._indexes[cost_sheet_type] = ComponentIndex(self.by_type.get(cost_sheet_type, []))
            return self._indexes[cost_sheet_type]
