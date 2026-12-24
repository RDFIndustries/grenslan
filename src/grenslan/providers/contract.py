"""Internal Provider Contract 1.0: runtime types (PC-055 to PC-058).

Fields, field order, annotations, defaults and protocol signatures reproduce
``docs/contracts/PROVIDER_INTERFACES.py`` exactly; a conformance test compares
them. This module adds construction-time validation of the invariants the
Provider Contract states for these records, so an invalid provider result
fails at the boundary instead of reaching public normalization.

Only the common types and the search, retrieval and browser families are
defined here. The remaining families are added with the milestones that
implement them.

All identifiers are opaque internal handles, never public authorization.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Generic, Literal, Protocol, TypeAlias, TypeVar, get_args, runtime_checkable

from grenslan.retrieval.challenges import CHALLENGE_SIGNAL_HEADERS, is_signal_header_value

CONTRACT_VERSION = "1.0"
MAX_ISSUE_MESSAGE_CHARS = 1000

Identifier: TypeAlias = str
Scalar: TypeAlias = str | int | float | bool | None
ScalarFields: TypeAlias = tuple[tuple[str, Scalar], ...]
Family: TypeAlias = Literal["search", "retrieval", "browser", "content", "ocr", "intelligence"]
ProviderState: TypeAlias = Literal[
    "uninitialized", "initializing", "ready", "degraded", "unavailable", "disabled", "stopping", "stopped"
]
Outcome: TypeAlias = Literal["completed", "partial", "failed", "cancelled", "timed_out", "interrupted"]
Format: TypeAlias = Literal[
    "html", "xhtml", "text", "markdown", "json", "xml", "pdf", "docx", "xlsx", "pptx", "csv", "tsv",
    "png", "jpeg", "webp", "tiff", "gif", "svg",
]  # fmt: skip
Category: TypeAlias = Literal[
    "general", "news", "images", "video", "academic", "software", "patents", "government", "documents",
    "technical", "local", "enterprise", "products", "maps",
]  # fmt: skip
Freshness: TypeAlias = Literal["default", "cache_only", "revalidate", "fresh_independent"]
Method: TypeAlias = Literal["auto", "native", "layout", "ocr"]
Capability: TypeAlias = Literal[
    "search.query", "retrieval.http", "browser.session", "browser.navigate",
    "browser.observe", "browser.interact", "browser.screenshot", "content.inspect",
    "content.read", "content.find", "content.tables", "content.render",
    "content.media", "content.transform", "ocr.recognize", "intelligence.vision",
    "intelligence.document_interpretation", "intelligence.summarization",
    "intelligence.translation", "intelligence.model_ocr",
]  # fmt: skip
IssueCode: TypeAlias = Literal[
    "invalid_request", "unsupported_capability", "unauthorized", "access_restricted",
    "provider_unavailable", "rate_limited", "network_error", "retrieval_failed",
    "extraction_failed", "resource_limit", "artifact_expired", "artifact_unavailable",
    "integrity_error", "timeout", "cancelled", "interrupted", "internal_error",
    "stale_handle", "cursor_expired", "conflict", "not_found",
]  # fmt: skip
T = TypeVar("T")

_ISSUE_CODES = frozenset(get_args(IssueCode))
_OUTCOMES = frozenset(get_args(Outcome))
_UNSUCCESSFUL = frozenset({"failed", "cancelled", "timed_out", "interrupted"})
_DISPOSITIONS = frozenset({"provider_applied", "locally_applied", "partially_applied", "unsupported"})
_FRESHNESS = frozenset(get_args(Freshness))


def _check_certainty(confidence: float | None, method: str | None) -> None:
    """A measured confidence lies in [0, 1] and names its method; neither comes without the other."""
    if (confidence is None) != (method is None):
        raise ValueError("confidence and confidence_method are given together")
    if confidence is not None and not 0 <= confidence <= 1:
        raise ValueError("confidence must lie between 0 and 1")
    if method is not None and not 1 <= len(method) <= 128:
        raise ValueError("confidence_method must have 1 to 128 characters")


def _require_tuple_of(value: object, kind: type, field: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(item, kind) for item in value):
        raise TypeError(f"{field} must be a tuple of {kind.__name__}")


@dataclass(frozen=True, slots=True)
class Issue:
    code: IssueCode
    message: str
    retryable: bool = False
    retry_after_ms: int | None = None
    item_index: int | None = None
    outputs: tuple[str, ...] = ()
    """The requested outputs this issue explains (PC-058); the operation's family defines their names."""

    def __post_init__(self) -> None:
        if self.code not in _ISSUE_CODES:
            raise ValueError("issue code is not in the contract vocabulary")
        if not self.message or len(self.message) > MAX_ISSUE_MESSAGE_CHARS:
            raise ValueError(f"issue message must be 1 to {MAX_ISSUE_MESSAGE_CHARS} characters")
        if self.retry_after_ms is not None and self.retry_after_ms < 0:
            raise ValueError("retry_after_ms must be nonnegative")
        if self.item_index is not None and self.item_index < 0:
            raise ValueError("item_index must be nonnegative")
        _require_tuple_of(self.outputs, str, "outputs")
        if len(set(self.outputs)) != len(self.outputs):
            raise ValueError("an issue names each output at most once")


def names_outputs_outside(issues: tuple[Issue, ...], vocabulary: frozenset[str] = frozenset()) -> bool:
    """Whether any of ``issues`` names an output outside ``vocabulary``, which makes its result invalid (PC-058).

    Only an observe has a vocabulary, the outputs it requested; every other operation has none.
    """
    return any(not set(issue.outputs) <= vocabulary for issue in issues)


@dataclass(frozen=True, slots=True)
class ProviderResult(Generic[T]):  # noqa: UP046 - mirrors the adopted declaration
    outcome: Outcome
    value: T | None
    issues: tuple[Issue, ...] = ()

    def __post_init__(self) -> None:
        if self.outcome not in _OUTCOMES:
            raise ValueError("outcome is not in the contract vocabulary")
        _require_tuple_of(self.issues, Issue, "issues")
        if self.outcome == "partial":
            if self.value is None:
                raise ValueError("a partial outcome requires a partial value")
            if not self.issues:
                raise ValueError("a partial outcome requires at least one issue")
        if self.outcome in _UNSUCCESSFUL and not self.issues:
            raise ValueError(f"a {self.outcome} outcome requires at least one issue")


@dataclass(frozen=True, slots=True)
class CapabilityDeclaration:
    capability: Capability
    formats: tuple[Format, ...] = ()
    categories: tuple[Category, ...] = ()
    constraints: tuple[str, ...] = ()
    methods: tuple[Method, ...] = ()
    supports_selection: bool = False
    model_assisted: bool = False
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderDescription:
    implementation_id: Identifier
    family: Family
    contract_version: Literal["1.0"]
    implementation_version: str
    capabilities: tuple[CapabilityDeclaration, ...]
    supported_platforms: tuple[str, ...]
    dependency_manifest_id: Identifier


@dataclass(frozen=True, slots=True)
class Health:
    state: ProviderState
    unavailable_capabilities: tuple[Capability, ...] = ()
    issues: tuple[Issue, ...] = ()


@dataclass(frozen=True, slots=True)
class Limits:
    max_input_bytes: int
    max_download_bytes: int
    max_output_bytes: int
    max_temp_bytes: int
    max_memory_bytes: int
    max_cpu_ms: int
    max_pixels: int
    max_expansion_bytes: int
    max_recursion: int
    max_items: int
    max_redirects: int
    max_retries: int

    def __post_init__(self) -> None:
        for name in self.__slots__:
            minimum = 0 if name in ("max_redirects", "max_retries") else 1
            if getattr(self, name) < minimum:
                raise ValueError(f"{name} must be at least {minimum}")


class Cancellation(Protocol):
    def requested(self) -> bool: ...
    async def wait(self) -> None: ...


@dataclass(frozen=True, slots=True)
class InputResource:
    handle: Identifier
    media_type: str
    size_bytes: int
    sha256: str
    format: Format | None = None


@dataclass(frozen=True, slots=True)
class StagedResource:
    handle: Identifier
    media_type: str
    size_bytes: int
    # The digest is only an observation; the core verifies it before publication.
    sha256: str | None = None


class ResourceAccess(Protocol):
    def read(self, resource: InputResource) -> AsyncIterator[bytes]: ...
    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource: ...


@runtime_checkable
class DownloadAccess(Protocol):
    """Staging for a file the browser downloaded. A provider checks for it with isinstance."""

    async def stage_download(
        self,
        chunks: AsyncIterator[bytes],
        *,
        media_type: str,
        requested_url: str,
        final_url: str,
        generated_by_page: bool,
        filename: str | None,
    ) -> StagedResource: ...


@dataclass(frozen=True, slots=True)
class HoldAdmission:
    admitted: bool
    # True when the origin was held and the gate waited until the hold ended.
    waited: bool = False
    # Set only when not admitted: the time until the hold ends, in milliseconds rounded up, at least 1.
    retry_after_ms: int | None = None

    def __post_init__(self) -> None:
        if self.admitted:
            if self.retry_after_ms is not None:
                raise ValueError("an admitted request carries no retry_after_ms")
        elif self.waited or self.retry_after_ms is None or self.retry_after_ms < 1:
            raise ValueError("a refused request carries retry_after_ms of at least 1 and did not wait")


class OriginGate(Protocol):
    """The core's origin holds (TC-062, PC-067), shared by every web_open retrieval of the process."""

    async def admit(self, url: str, *, deadline_monotonic: float, reserve_s: float) -> HoldAdmission: ...
    def hold(self, url: str, retry_after_ms: int) -> None: ...


@dataclass(frozen=True, slots=True)
class ProviderExecutionContext:
    request_id: Identifier
    operation_id: Identifier | None
    provider_id: Identifier
    deadline_monotonic: float
    limits: Limits
    budget_handle: Identifier
    resource_scope: tuple[InputResource, ...]
    # May also implement DownloadAccess; a provider checks with isinstance.
    resources: ResourceAccess
    cancellation: Cancellation
    network_scope_id: Identifier
    disclosure_scope_id: Identifier
    credential_ref: Identifier | None = None
    # Set by the core for web_open retrievals; None means no origin holds are checked or created.
    origin_gate: OriginGate | None = None


@dataclass(frozen=True, slots=True)
class LifecycleContext:
    provider_id: Identifier
    deadline_monotonic: float
    cancellation: Cancellation


class Provider(Protocol):
    """Every provider's lifecycle (PC-010).

    The core may call ``initialize`` again on an instance that is unavailable, and never after
    ``shutdown``. A call releases or reuses what an earlier call left, and a failed call leaves
    nothing running.
    """

    def describe(self) -> ProviderDescription: ...
    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]: ...
    async def health(self, context: LifecycleContext) -> Health: ...
    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]: ...


@runtime_checkable
class StartupBounded(Protocol):
    """A provider whose initialization may need longer than its instance's deadline (PC-010).

    ``startup_timeout_seconds`` is the start-up allowance the provider derives from its
    operator configuration, such as the time a process it starts may take to answer, or
    None. The core bounds ``initialize`` by the longer of the instance's deadline and this
    allowance; health checks, shutdown and requests keep the instance's deadline.
    """

    @property
    def startup_timeout_seconds(self) -> float | None: ...


@dataclass(frozen=True, slots=True)
class Range:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Region:
    coordinate_space: Literal["normalized", "pixels", "points"]
    x: float
    y: float
    width: float
    height: float
    reference: InputResource | None = None


@dataclass(frozen=True, slots=True)
class Selection:
    pages: tuple[int, ...] = ()
    section: str | None = None
    heading: str | None = None
    paragraphs: Range | None = None
    sheet: str | None = None
    cells: str | None = None
    slides: tuple[int, ...] = ()
    path: str | None = None
    records: Range | None = None
    region: Region | None = None
    frames: tuple[int, ...] = ()
    character_range: Range | None = None


@dataclass(frozen=True, slots=True)
class Locator:
    type: Literal[
        "page",
        "section",
        "paragraph",
        "sheet",
        "slide",
        "region",
        "frame",
        "path",
        "record",
        "offset",
        "element",
        "whole",
    ]
    page: int | None = None
    section: str | None = None
    heading: str | None = None
    paragraph: int | None = None
    sheet: str | None = None
    cells: str | None = None
    slide: int | None = None
    object: str | None = None
    region: Region | None = None
    frame: int | None = None
    path: str | None = None
    record: int | None = None
    character_range: Range | None = None
    element: Identifier | None = None


@dataclass(frozen=True, slots=True)
class Coverage:
    complete: bool
    inspected: tuple[Locator, ...] = ()
    omitted: tuple[Locator, ...] = ()
    description: str | None = None


@dataclass(frozen=True, slots=True)
class Heading:
    title: str
    locator: Locator
    level: int | None = None


@dataclass(frozen=True, slots=True)
class Link:
    original_url: str
    resolved_url: str | None
    relation: Literal["internal", "external", "unknown"]
    anchor_text: str | None = None
    locator: Locator | None = None


@dataclass(frozen=True, slots=True)
class Metadata:
    title: str | None = None
    authors: tuple[str, ...] = ()
    published_at: str | None = None
    language: str | None = None
    filename: str | None = None
    abstract: str | None = None
    description: str | None = None
    table_of_contents: tuple[Heading, ...] = ()
    page_count: int | None = None
    sheet_count: int | None = None
    slide_count: int | None = None


@dataclass(frozen=True, slots=True)
class Processing:
    method: str
    kind: Literal["deterministic", "ocr", "generated", "source_supplied"]
    implementation_id: Identifier
    model: str | None = None
    model_version: str | None = None
    material_configuration: ScalarFields = ()
    target_language: str | None = None
    model_assisted: bool = False


@dataclass(frozen=True, slots=True)
class Passage:
    locator: Locator
    processing: Processing
    text: str | None = None
    staged: StagedResource | None = None
    token_estimate: int | None = None
    uncertain: bool = False
    confidence: float | None = None
    confidence_method: str | None = None

    def __post_init__(self) -> None:
        _check_certainty(self.confidence, self.confidence_method)


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    category: Category
    max_results: int
    freshness: Freshness = "default"
    language: str | None = None
    region: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    include_domains: tuple[str, ...] = ()
    exclude_domains: tuple[str, ...] = ()
    file_types: tuple[str, ...] = ()
    safe_search: Literal["off", "moderate", "strict"] | None = None
    min_width: int | None = None
    min_height: int | None = None
    continuation: Identifier | None = None

    def __post_init__(self) -> None:
        if not self.query:
            raise ValueError("query must be nonempty")
        if self.max_results < 1:
            raise ValueError("max_results must be at least 1")


@dataclass(frozen=True, slots=True)
class ConstraintDisposition:
    name: str
    status: Literal["provider_applied", "locally_applied", "partially_applied", "unsupported"]
    detail: str | None = None

    def __post_init__(self) -> None:
        if self.status not in _DISPOSITIONS:
            raise ValueError("constraint status is not in the contract vocabulary")


@dataclass(frozen=True, slots=True)
class Discovery:
    original_rank: int
    url: str | None = None
    title: str | None = None
    snippet: str | None = None
    upstream_engine: str | None = None
    image_url: str | None = None
    source_page_url: str | None = None
    thumbnail_url: str | None = None
    caption: str | None = None
    thumbnail: StagedResource | None = None
    width: int | None = None
    height: int | None = None
    media_type: str | None = None
    license: str | None = None
    metadata: Metadata | None = None
    category_metadata: ScalarFields = ()
    organization: str | None = None

    def __post_init__(self) -> None:
        if self.original_rank < 1:
            raise ValueError("original_rank must be at least 1")
        if not (self.url or self.image_url or self.source_page_url):
            raise ValueError("a discovery requires a url, image_url or source_page_url")
        names = [name for name, _ in self.category_metadata]
        if len(names) != len(set(names)):
            raise ValueError("category_metadata names must be unique")


@dataclass(frozen=True, slots=True)
class SearchResult:
    items: tuple[Discovery, ...]
    constraints: tuple[ConstraintDisposition, ...]
    observed_at: str
    upstream_cache_status: Literal["live", "cached", "unknown"] = "unknown"
    continuation: Identifier | None = None
    query_transformations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_tuple_of(self.items, Discovery, "items")
        _require_tuple_of(self.constraints, ConstraintDisposition, "constraints")


class SearchProvider(Provider, Protocol):
    async def search(
        self, request: SearchRequest, context: ProviderExecutionContext
    ) -> ProviderResult[SearchResult]: ...


@dataclass(frozen=True, slots=True)
class RetrievalRequest:
    url: str
    freshness: Freshness
    request_profile: Identifier | None = None
    conditional_etag: str | None = None
    conditional_modified_since: str | None = None
    inspect_refused_bytes: int | None = None

    def __post_init__(self) -> None:
        if not self.url:
            raise ValueError("url must be nonempty")
        if self.freshness not in _FRESHNESS:
            raise ValueError("freshness is not in the contract vocabulary")
        if self.inspect_refused_bytes is not None and (
            isinstance(self.inspect_refused_bytes, bool) or self.inspect_refused_bytes < 1
        ):
            raise ValueError("inspect_refused_bytes must be at least 1 when set")


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    requested_url: str
    final_url: str | None
    observed_at: str
    http_status: int | None
    complete: bool
    redirects: tuple[str, ...] = ()
    reported_media_type: str | None = None
    safe_metadata: ScalarFields = ()
    original: StagedResource | None = None
    not_modified: bool = False
    retrieval_conditions: tuple[str, ...] = ()
    inspection_prefix: bytes | None = field(default=None, repr=False)
    retry_after_ms: int | None = None

    def __post_init__(self) -> None:
        if not self.observed_at:
            raise ValueError("observed_at must be nonempty")
        # A bool is refused by the range: True and False are 1 and 0.
        if self.http_status is not None and not 100 <= self.http_status <= 599:
            raise ValueError("http_status must be an HTTP status code")
        if self.retry_after_ms is not None and (isinstance(self.retry_after_ms, bool) or self.retry_after_ms < 0):
            raise ValueError("retry_after_ms must be nonnegative")
        if self.inspection_prefix is not None and not isinstance(self.inspection_prefix, bytes):
            raise ValueError("inspection_prefix must be bytes")
        _require_tuple_of(self.redirects, str, "redirects")
        _require_tuple_of(self.retrieval_conditions, str, "retrieval_conditions")
        names = [name for name, _ in self.safe_metadata]
        if len(names) != len(set(names)):
            raise ValueError("safe_metadata names must be unique")
        # An incomplete body is never presented as a complete original.
        if self.original is not None and not self.complete:
            raise ValueError("an original requires a complete retrieval")
        # Not-modified confirms an earlier capture; it carries no new original.
        if self.not_modified and self.original is not None:
            raise ValueError("a not_modified retrieval carries no original")


class RetrievalProvider(Provider, Protocol):
    async def retrieve(
        self, request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]: ...


# The largest persona seed the configuration schema admits.
MAX_PERSONA_SEED = 2_147_483_647


@dataclass(frozen=True, slots=True)
class BrowserPersona:
    seed: int
    platform: Literal["windows", "macos", "linux"] = "linux"

    def __post_init__(self) -> None:
        if not 1 <= self.seed <= MAX_PERSONA_SEED:
            raise ValueError(f"a persona seed must be from 1 to {MAX_PERSONA_SEED}")
        if self.platform not in ("windows", "macos", "linux"):
            raise ValueError("a persona platform must be windows, macos or linux")


@dataclass(frozen=True, slots=True)
class BrowserProfile:
    profile_id: Identifier
    engine: Identifier
    viewport: tuple[int, int]
    screen: tuple[int, int] | None = None
    user_agent: str | None = None
    locale: str | None = None
    timezone: str | None = None
    device_scale_factor: float | None = None
    persona: BrowserPersona | None = None
    # What a profile without a persona presents: "desktop" is the engine as a desktop Chrome of its own version
    # reports itself; "engine" leaves the engine as it is, automation markers included.
    identity: Literal["desktop", "engine"] = "desktop"
    # The number of processors the browser runs on and reports; None leaves it to the identity's default.
    hardware_concurrency: int | None = None

    def __post_init__(self) -> None:
        if min(self.viewport) < 1:
            raise ValueError("viewport dimensions must be at least 1")
        if self.screen is not None and min(self.screen) < 1:
            raise ValueError("screen dimensions must be at least 1")
        if self.device_scale_factor is not None and not self.device_scale_factor > 0:
            raise ValueError("device_scale_factor must be positive")
        if self.hardware_concurrency is not None and self.hardware_concurrency < 1:
            raise ValueError("hardware_concurrency must be at least 1")
        if self.persona is not None and (
            self.user_agent is not None
            or self.screen is not None
            or self.device_scale_factor is not None
            or self.hardware_concurrency is not None
        ):
            raise ValueError(
                "a persona profile sets no user agent, screen, device scale factor or hardware concurrency;"
                " the persona does"
            )


@dataclass(frozen=True, slots=True)
class BrowserSessionRequest:
    profile: BrowserProfile
    lifetime_ms: int
    transient: bool

    def __post_init__(self) -> None:
        if self.lifetime_ms < 1:
            raise ValueError("lifetime_ms must be at least 1")


@dataclass(frozen=True, slots=True)
class BrowserSession:
    handle: Identifier
    state: Literal["open", "closed", "expired", "interrupted"]
    profile_id: Identifier


@dataclass(frozen=True, slots=True)
class Navigation:
    session: Identifier
    url: str
    wait_until: Literal["dom_ready", "load", "selector"]
    selector: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserDownload:
    requested_url: str
    final_url: str | None
    observed_at: str
    original: StagedResource
    complete: bool
    safe_metadata: ScalarFields = ()
    generated_by_page: bool = False
    filename: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserPage:
    session: Identifier
    page_state: Identifier
    url: str
    observed_at: str
    complete: bool
    title: str | None = None
    downloads: tuple[BrowserDownload, ...] = ()
    http_status: int | None = None
    retry_after_ms: int | None = None
    # The document response's values of the headers named by CHALLENGE_SIGNAL_HEADERS: (name, value) pairs,
    # lower-case names, at most one pair per name, sorted by name.
    signal_headers: tuple[tuple[str, str], ...] = ()
    # How many background writes (TC-059) the write guard refused since the session's previous result.
    background_writes_refused: int = 0
    # Whether the Cache-Control of the page's own document response contains the no-store directive.
    no_store: bool = False
    # Whether the page's own document response is private to its visitor: Cache-Control private, a Set-Cookie
    # header, a Cache-Control value over the bound, or no readable document response.
    private_response: bool = True

    def __post_init__(self) -> None:
        # A bool is refused by the range: True and False are 1 and 0.
        if self.http_status is not None and not 100 <= self.http_status <= 599:
            raise ValueError("http_status must be an HTTP status code")
        if self.retry_after_ms is not None and (isinstance(self.retry_after_ms, bool) or self.retry_after_ms < 0):
            raise ValueError("retry_after_ms must be nonnegative")
        if isinstance(self.background_writes_refused, bool) or self.background_writes_refused < 0:
            raise ValueError("background_writes_refused must be a nonnegative count")
        if not isinstance(self.no_store, bool):
            raise ValueError("no_store must be a bool")
        if not isinstance(self.private_response, bool):
            raise ValueError("private_response must be a bool")
        if not all(
            isinstance(pair, tuple) and len(pair) == 2 and isinstance(pair[0], str) for pair in self.signal_headers
        ):
            raise ValueError("signal_headers must be (name, value) pairs")
        names = [name for name, _ in self.signal_headers]
        for name, value in self.signal_headers:
            if name not in CHALLENGE_SIGNAL_HEADERS:
                raise ValueError("signal_headers names must be lower-case challenge signal headers")
            if not is_signal_header_value(value):
                raise ValueError("signal_headers values must be short strings without control characters")
        if names != sorted(set(names)):
            raise ValueError("signal_headers must hold one pair per name, sorted by name")


@dataclass(frozen=True, slots=True)
class ObservationRequest:
    session: Identifier
    include: tuple[Literal["text", "headings", "links", "elements", "dom", "screenshot"], ...]
    max_chars: int
    continuation: Identifier | None = None


@dataclass(frozen=True, slots=True)
class FormFacts:
    # The method and action URL of the submission the element makes: a submit button's own formmethod and
    # formaction override the form's, and any other element of the form follows its first submit button.
    method: Literal["get", "post", "dialog", "other"]
    action_url: str
    has_textarea: bool
    has_contenteditable: bool
    has_payment_field: bool
    has_file_field: bool
    has_password_field: bool
    # Fields of a login form (TC-059): how many password inputs it has, whether one asks for a new password
    # (autocomplete new-password), and whether it has a username field (an input of type text or email, or
    # autocomplete username or email).
    password_fields: int = 0
    has_new_password: bool = False
    has_username_field: bool = False
    # The controller's identity for the form element, assigned where the page cannot read or change it and kept
    # for the page state; empty when the controller assigns none.
    form_key: str = ""


@dataclass(frozen=True, slots=True)
class ElementFacts:
    """What the controller observed about an element, for the core's classification of actions (PC-034)."""

    tag: str
    frame_origin: str
    input_type: str | None = None
    autocomplete: str | None = None
    name: str | None = None
    element_id: str | None = None
    href: str | None = None
    aria_expanded: bool = False
    is_submit: bool = False
    form: FormFacts | None = None
    options: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Element:
    handle: Identifier
    role: str | None = None
    name: str | None = None
    text: str | None = None
    actions: tuple[Literal["click", "fill", "select", "press"], ...] = ()
    facts: ElementFacts | None = None


@dataclass(frozen=True, slots=True)
class BrowserRepresentation:
    representation: Literal["html", "text", "image", "frame_html"]
    staged: StagedResource
    # Set only for a frame's rendered DOM ("frame_html"): the frame's URL as in FrameContent, and whether the
    # frame has no address of its own.
    frame_url: str | None = None
    frame_inline: bool = False


@dataclass(frozen=True, slots=True)
class FrameContent:
    # One rendered child frame of the page that had content, read in an isolated world of that frame. url is the
    # frame's own URL, or for an inline frame (srcdoc, about:blank, data: or blob:) that of the document holding it.
    url: str
    inline: bool
    text: str | None = None
    headings: tuple[Heading, ...] = ()
    links: tuple[Link, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.url, str):
            raise ValueError("frame url must be a string")
        if not isinstance(self.inline, bool):
            raise ValueError("frame inline must be a bool")


@dataclass(frozen=True, slots=True)
class Observation:
    page: BrowserPage
    text: str | None = None
    headings: tuple[Heading, ...] = ()
    links: tuple[Link, ...] = ()
    elements: tuple[Element, ...] = ()
    staged: tuple[BrowserRepresentation, ...] = ()
    continuation: Identifier | None = None
    shadow_roots_undetermined: bool = False
    frames: tuple[FrameContent, ...] = ()
    # Rendered child frames whose document did not load (the browser's own error page): counted, not read.
    frames_not_loaded: int = 0

    def __post_init__(self) -> None:
        # A bool is refused: True and False are 1 and 0.
        if isinstance(self.frames_not_loaded, bool) or self.frames_not_loaded < 0:
            raise ValueError("frames_not_loaded must be a nonnegative count")


@dataclass(frozen=True, slots=True)
class Scroll:
    direction: Literal["up", "down", "left", "right"]
    pixels: int


@dataclass(frozen=True, slots=True)
class Click:
    element: Identifier


@dataclass(frozen=True, slots=True)
class Fill:
    element: Identifier
    value: str


@dataclass(frozen=True, slots=True)
class Select:
    element: Identifier
    value: str


@dataclass(frozen=True, slots=True)
class Press:
    key: str
    element: Identifier | None = None


@dataclass(frozen=True, slots=True)
class FillLogin:
    element: Identifier
    login: Identifier
    field: Literal["username", "password"]


Action: TypeAlias = Scroll | Click | Fill | Select | Press | FillLogin


@dataclass(frozen=True, slots=True)
class InteractionRequest:
    session: Identifier
    page_state: Identifier
    action: Action
    # The core's classification of the action (PC-034): its class, and for a submission the allowed method and
    # action URL; for a login form's submission also the login's origin.
    authorized_effect_handle: Identifier
    # The login value to type for FillLogin only; never logged, returned or part of the effect handle.
    secret_value: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class InteractionResult:
    page: BrowserPage
    effect: Literal["observed", "uncertain", "none"]
    irreversible: bool


@dataclass(frozen=True, slots=True)
class ScreenshotRequest:
    session: Identifier
    page_state: Identifier
    target: Literal["viewport", "full_page", "region", "element"]
    region: Region | None = None
    element: Identifier | None = None


@dataclass(frozen=True, slots=True)
class Screenshot:
    page: BrowserPage
    image: StagedResource


class BrowserProvider(Provider, Protocol):
    async def create_session(
        self, request: BrowserSessionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[BrowserSession]: ...
    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]: ...
    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]: ...
    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]: ...
    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]: ...
    async def close_session(
        self, session: Identifier, context: ProviderExecutionContext
    ) -> ProviderResult[BrowserSession]: ...


@dataclass(frozen=True, slots=True)
class EngineLaunch:
    engine_id: Identifier
    worker_handle: Identifier
    validated_profile: BrowserProfile


@dataclass(frozen=True, slots=True)
class EngineHandle:
    handle: Identifier


class BrowserEngine(Protocol):
    async def launch(
        self, request: EngineLaunch, context: ProviderExecutionContext
    ) -> ProviderResult[EngineHandle]: ...
    async def terminate(self, handle: EngineHandle, context: ProviderExecutionContext) -> ProviderResult[None]: ...


class BrowserController(Protocol):
    async def attach(
        self, engine: EngineHandle, request: BrowserSessionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[BrowserSession]: ...
    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]: ...
    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]: ...
    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]: ...
    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]: ...
    async def detach(self, session: Identifier, context: ProviderExecutionContext) -> ProviderResult[None]: ...


@dataclass(frozen=True, slots=True)
class ContentRequest:
    resource: InputResource
    selection: Selection | None = None
    method: Method = "auto"
    continuation: Identifier | None = None
    max_items: int | None = None


@dataclass(frozen=True, slots=True)
class StructureNode:
    type: Literal[
        "page",
        "bookmark",
        "section",
        "heading",
        "paragraph",
        "table",
        "sheet",
        "named_range",
        "slide",
        "note",
        "object",
        "column",
        "record",
        "path",
        "code",
        "link",
    ]
    locator: Locator
    label: str | None = None
    count: int | None = None
    value_type: str | None = None


@dataclass(frozen=True, slots=True)
class ImageInfo:
    width: int | None = None
    height: int | None = None
    color_space: str | None = None
    transparency: bool | None = None
    orientation: str | None = None
    dpi_x: float | None = None
    dpi_y: float | None = None
    frame_count: int | None = None
    embedded_metadata: ScalarFields = ()


@dataclass(frozen=True, slots=True)
class Inspection:
    detected_format: Format | None
    metadata: Metadata
    coverage: Coverage
    structure: tuple[StructureNode, ...] = ()
    image: ImageInfo | None = None
    continuation: Identifier | None = None


@dataclass(frozen=True, slots=True)
class ReadRequest:
    content: ContentRequest
    representation: Literal["original", "text", "structured", "image", "html", "metadata"]
    max_chars: int | None = None


@dataclass(frozen=True, slots=True)
class ReadResult:
    passages: tuple[Passage, ...]
    coverage: Coverage
    links: tuple[Link, ...] = ()
    continuation: Identifier | None = None


@dataclass(frozen=True, slots=True)
class FindRequest:
    content: ContentRequest
    query: str
    case_sensitive: bool
    match_mode: Literal["literal", "regex"]
    max_matches: int
    context_chars: int


@dataclass(frozen=True, slots=True)
class Match:
    text: str
    locator: Locator
    context_before: str | None = None
    context_after: str | None = None
    uncertain: bool = False
    confidence: float | None = None
    confidence_method: str | None = None

    def __post_init__(self) -> None:
        _check_certainty(self.confidence, self.confidence_method)


@dataclass(frozen=True, slots=True)
class FindResult:
    matches: tuple[Match, ...]
    coverage: Coverage
    continuation: Identifier | None = None


@dataclass(frozen=True, slots=True)
class Cell:
    row: int
    column: int
    locator: Locator
    value: Scalar = None
    value_type: Literal["text", "number", "boolean", "date", "error", "blank", "unknown"] = "unknown"
    formula: str | None = None
    cached_value: Scalar = None
    has_cached_value: bool = False
    unit: str | None = None
    row_span: int = 1
    column_span: int = 1
    header: bool = False
    uncertain: bool = False


@dataclass(frozen=True, slots=True)
class Table:
    locator: Locator
    cells: tuple[Cell, ...]
    processing: Processing
    title: str | None = None
    row_count: int | None = None
    column_count: int | None = None


@dataclass(frozen=True, slots=True)
class TableResult:
    tables: tuple[Table, ...]
    coverage: Coverage
    continuation: Identifier | None = None


@dataclass(frozen=True, slots=True)
class RenderRequest:
    content: ContentRequest
    format: Literal["png", "jpeg", "webp"]
    dpi: int | None = None
    max_width: int | None = None
    max_height: int | None = None


@dataclass(frozen=True, slots=True)
class Derived:
    staged: StagedResource
    locator: Locator
    processing: Processing
    parents: tuple[InputResource, ...]
    name: str | None = None


@dataclass(frozen=True, slots=True)
class DerivedResult:
    items: tuple[Derived, ...]
    coverage: Coverage
    continuation: Identifier | None = None


@dataclass(frozen=True, slots=True)
class MediaRequest:
    content: ContentRequest
    media_types: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TransformRequest:
    resource: InputResource
    operation: Literal["crop", "resize", "thumbnail", "rotate", "convert"]
    region: Region | None = None
    width: int | None = None
    height: int | None = None
    max_width: int | None = None
    max_height: int | None = None
    preserve_aspect_ratio: bool = True
    degrees: float | None = None
    format: Literal["png", "jpeg", "webp", "tiff", "gif"] | None = None
    frame: int | None = None


# Optional execution subprotocols: a provider implements only declared operations.
class ContentProcessor(Provider, Protocol): ...


class InspectProcessor(ContentProcessor, Protocol):
    async def inspect(
        self, request: ContentRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Inspection]: ...


class ReadProcessor(ContentProcessor, Protocol):
    async def read(self, request: ReadRequest, context: ProviderExecutionContext) -> ProviderResult[ReadResult]: ...


class FindProcessor(ContentProcessor, Protocol):
    async def find(self, request: FindRequest, context: ProviderExecutionContext) -> ProviderResult[FindResult]: ...


class TableProcessor(ContentProcessor, Protocol):
    async def extract_tables(
        self, request: ContentRequest, context: ProviderExecutionContext
    ) -> ProviderResult[TableResult]: ...


class TransformProcessor(ContentProcessor, Protocol):
    async def transform(
        self, request: TransformRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Derived]: ...


@dataclass(frozen=True, slots=True)
class OCRRequest:
    resource: InputResource
    selection: Selection | None = None
    languages: tuple[str, ...] = ()
    continuation: Identifier | None = None
    allow_model_assisted: bool = False


@dataclass(frozen=True, slots=True)
class OCRBlock:
    text: str
    locator: Locator
    reading_order: int | None = None
    language: str | None = None
    confidence: float | None = None
    confidence_method: str | None = None


@dataclass(frozen=True, slots=True)
class OCRResult:
    blocks: tuple[OCRBlock, ...]
    processing: Processing
    coverage: Coverage
    continuation: Identifier | None = None


class OCRProvider(Provider, Protocol):
    async def recognize(self, request: OCRRequest, context: ProviderExecutionContext) -> ProviderResult[OCRResult]: ...


@dataclass(frozen=True, slots=True)
class IntelligenceRequest:
    capability: Literal["vision", "document_interpretation", "summarization", "translation", "model_ocr"]
    resources: tuple[InputResource, ...]
    selection: Selection | None = None
    prompt: str | None = None
    target_language: str | None = None
    languages: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IntelligenceResult:
    passages: tuple[Passage, ...]
    coverage: Coverage
    ocr: OCRResult | None = None


class IntelligenceProvider(Provider, Protocol):
    async def interpret(
        self, request: IntelligenceRequest, context: ProviderExecutionContext
    ) -> ProviderResult[IntelligenceResult]: ...
