"""The provider implementations shipped with Grenslan (PC-004).

This list is the only place production implementations are registered.
Configuration can select only what is listed here, and test fixtures are
never added to it. An operator adds an approved extension by passing it, with
this list, to ``grenslan.cli.main`` from a launcher in a derived image
(``docs/implementation/EXTENSIONS.md``).
"""

from __future__ import annotations

from grenslan.browser import provider as browser
from grenslan.discovery import arxiv, crossref, github, openalex, pubmed
from grenslan.extraction import families, layout_provider, ocr_provider
from grenslan.extraction import provider as native_text
from grenslan.intelligence import model_ocr, ollama, openai_compatible
from grenslan.providers.registry import Implementation, ImplementationRegistry
from grenslan.retrieval import http as direct_http
from grenslan.searxng.provider import implementation as searxng


def builtin_implementations() -> list[Implementation]:
    return [
        searxng(),
        arxiv.implementation(),
        crossref.implementation(),
        pubmed.implementation(),
        openalex.implementation(),
        github.implementation(),
        direct_http.implementation(),
        browser.implementation(),
        native_text.implementation(),
        *(families.implementation(family) for family in families.FAMILIES),
        layout_provider.implementation(),
        ocr_provider.implementation(),
        model_ocr.implementation(),
        ollama.implementation(),
        openai_compatible.implementation(),
    ]


def builtin_registry() -> ImplementationRegistry:
    return ImplementationRegistry(builtin_implementations())
