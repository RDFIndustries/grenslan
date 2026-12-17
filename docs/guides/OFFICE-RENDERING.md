# Rendering Office documents outside Grenslan

Grenslan reads DOCX, XLSX and PPTX files as they are stored: their text,
tables, formulas with the values the file stored, slides, notes and images.
It does not lay them out, so `document_render` refuses them and points to the
original. For most work the original is what an agent or a person should get:
`document_read` with `representation: "original"` returns the file unchanged,
and the reading tools answer from its structure.

When you need page images or a PDF, convert the file yourself, outside
Grenslan, with a LibreOffice-based converter in its own container, and upload
the PDF. Grenslan then reads, renders and searches that PDF as it does any
other.

## What this does and does not give you

- The PDF is a separate upload. Grenslan does not record it as derived from
  the Office file, and nothing links the two except what you name them.
- The PDF is LibreOffice's layout of the file, not the author's application's.
  Fonts, page breaks and chart rendering can differ.
- The original Office file is still delivered unchanged by `document_read`
  with `representation: "original"`.

## Run a converter on its own network

The converter parses the same untrusted files Grenslan does, with far more
code, so give it its own confinement: no network route out, no shared network
with Grenslan, no added privileges, and bounded memory and processes. This
example uses [Gotenberg](https://gotenberg.dev/), which wraps LibreOffice
behind an HTTP API. `unoserver` works the same way.

```yaml
# compose.converter.yaml: a converter with no published ports and no route out
services:
  office-converter:
    image: gotenberg/gotenberg:8   # pin a digest you have reviewed
    networks: [converter]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    mem_limit: 2g
    pids_limit: 256
    restart: unless-stopped

  # A one-off client on the same network: the only way to reach the converter.
  client:
    image: curlimages/curl:8.11.1
    networks: [converter]
    profiles: [client]
    volumes: ["./convert:/work"]
    working_dir: /work

networks:
  converter:
    internal: true   # no route to the host's networks or the internet
```

The `converter` network is `internal`, so the converter can reach nothing
outside it and nothing outside it can reach the converter. Do not attach
Grenslan's container to this network.

## Convert a file

Put the file in `./convert`, then:

```bash
docker compose -f compose.converter.yaml up -d office-converter
docker compose -f compose.converter.yaml run --rm client \
  --fail --silent --show-error \
  --form files=@report.docx \
  --output report.pdf \
  http://office-converter:3000/forms/libreoffice/convert
```

## Upload the PDF

Upload `./convert/report.pdf` as you would any file, with a credential that
holds `upload`:

```bash
curl --fail --cacert ca.pem \
  -H "Authorization: Bearer $GRENSLAN_TOKEN" \
  -H "Content-Type: application/pdf" \
  -H "Grenslan-File-Name: report.pdf" \
  --data-binary @convert/report.pdf \
  https://grenslan.example.internal:8443/api/v1/uploads
```

The answer names the new artifact's URI. `document_render`, `document_read`
and the other document tools take it as they take any PDF.

## Licenses and upkeep

LibreOffice is MPL-2.0; Gotenberg is MIT; the image bundles other components
under their own licenses. Check the image you use before you redistribute it.
Grenslan does not ship, start or call the converter, so it adds no obligation
to Grenslan's own distribution. Keep the converter image updated: it parses
hostile input, and its security fixes are yours to apply.

A provider that would call a converter from Grenslan itself is described in
[`PROPOSAL-OFFICE-CONVERTER.md`](../implementation/PROPOSAL-OFFICE-CONVERTER.md).
It is a proposal only and is not part of Grenslan.
