# Proposal: an optional Office converter provider

**Status: Proposed, not adopted.** Nothing here is implemented or normative.
Adopting it would need maintainer decisions, recorded with decision numbers
the maintainer assigns, before any implementation.

Today Grenslan reads Office files as stored and refuses to render them
(`document_render` points to the original). An operator who wants page
images converts the file outside Grenslan and uploads the PDF
([`docs/guides/OFFICE-RENDERING.md`](../guides/OFFICE-RENDERING.md)). This
proposal describes how Grenslan could call such a converter itself, so that
`document_render` and PDF page reading could serve Office files directly.

## Shape

- **A new provider family, `converter`**, with one capability,
  `content.convert`: an input resource in one format becomes a staged output
  resource in another (here DOCX, XLSX or PPTX to PDF).
- **Request:** the input resource, the target format and the request's limits
  (input and output bytes, timeout).
- **Result:** one staged PDF with its processing record: the converter's
  implementation and version, the engine's version where it reports one, and
  the request's options. The provider contract's existing `Derived` and
  `Processing` types would carry it.
- **Implementations:** an HTTP client for a Gotenberg or unoserver endpoint.
  The engine runs in its own container; Grenslan never bundles or starts it.

## Network scope

The converter is an internal endpoint, so the provider needs a scoped
network exception: one approved host and port, named in the provider's
configuration, reached over HTTPS with a validated certificate (a private CA
is fine). Every other private, loopback and link-local destination stays
denied. The converter's own network should have no route out; that is the
operator's deployment, not something Grenslan can enforce.

## Disclosure

Sending the file to the converter moves it outside the parser worker's
boundary. The provider would declare a disclosure scope naming the converter,
and a deployment would have to authorize it before any document is sent. An
application whose policy forbids it would get `access_restricted`, not a
silent fallback.

## Provenance

The PDF would be a derived artifact of the Office original, with
`representation: "converted"` (a new value) and the converter's processing
record. Pages rendered or read from it would name both: their own processing
and the conversion they came from. A reader must be able to tell a page of a
converted PDF from a page of an uploaded one.

## Limits and failures

- Input and output byte bounds, a timeout, and the instance's concurrency.
- A conversion that fails, times out or returns something other than a PDF
  is `extraction_failed` or `timeout`, with nothing published.
- The converted PDF is checked by the existing PDF processor before use, as
  any upload is.
- A converter that is configured but unreachable makes render
  `provider_unavailable`, retryable; one that is not configured keeps the
  current refusal.

## Decisions it would need

1. Whether a provider may send content outside the parser worker's boundary
   to an operator-approved endpoint at all, and under which disclosure rule.
2. The `converter` family, its capability name and its contract types.
3. The `converted` representation and how its provenance chains into page
   records.
4. Whether `document_render` and PDF page reading may route through a
   conversion implicitly, or only when the caller asks.
5. The licensing position on documenting, but not shipping, an MPL-2.0
   engine.

## Alternatives

- **Keep conversion outside Grenslan** (current). No new boundary, no new
  disclosure; the PDF has no recorded link to its source.
- **Bundle LibreOffice in the parser worker.** Rejected for D05: it is a
  large attack surface inside the worker, slow to start per request, and
  makes the base image much larger.
