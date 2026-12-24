"""JSON and XML parsing, walked without recursion. Runs only inside the parser worker.

JSON is parsed by the standard library. Each scalar becomes a ``value``
block, its text the scalar's JSON encoding and its path a JSON Pointer
(RFC 6901); each object and array becomes a node with its number of members.
A name repeated in one object keeps every value, each a block with the same
path. A document that is one scalar has a single block without a path.

XML is parsed by defusedxml with document type declarations forbidden, so no
DTD is loaded and no entity, internal or external, is ever expanded. Each
element's attributes, then its own text (its text and its children's tails),
become blocks; paths are restricted element paths of local names with
one-based positions among same-named siblings, such as
``/feed[1]/entry[2]/@id``. Namespace URIs and prefixes are not part of a
path; attributes of one element that share a local name get one-based
positions too (``@id[2]``).

In both formats nesting deeper than the request's ``max_recursion`` is a
limit, not a parse.
"""

from __future__ import annotations

import json
from typing import Any
from xml.etree.ElementTree import Element, ParseError

import defusedxml
import defusedxml.ElementTree

from grenslan.extraction.document import DocumentBuilder, LimitExceeded, Malformed, Unsupported, clean


def _pointer(parent: str, key: str | int) -> str:
    return f"{parent}/{str(key).replace('~', '~0').replace('/', '~1')}"


def _too_deep(max_depth: int) -> LimitExceeded:
    return LimitExceeded(f"the content nests deeper than {max_depth} levels")


class _Members(list[tuple[str, Any]]):
    """An object's members in order, duplicate names included."""


def extract_json(text: str, builder: DocumentBuilder, max_depth: int) -> None:
    try:
        value = json.loads(text, object_pairs_hook=_Members)
    except RecursionError as error:
        raise LimitExceeded("the content nests deeper than the parser can follow") from error
    except ValueError as error:
        raise Malformed("the content is not valid JSON") from error
    if not isinstance(value, list):
        builder.add("value", json.dumps(value, ensure_ascii=False))
        return
    pending: list[tuple[str, Any, int]] = [("", value, 1)]
    while pending:
        path, item, depth = pending.pop()
        if isinstance(item, list):
            if depth > max_depth:
                raise _too_deep(max_depth)
            is_object = isinstance(item, _Members)
            members: list[tuple[str | int, Any]] = list(item) if is_object else list(enumerate(item))
            builder.node(path, "object" if is_object else "array", len(members))
            pending.extend((_pointer(path, key), child, depth + 1) for key, child in reversed(members))
        elif not builder.add("value", json.dumps(item, ensure_ascii=False), path=path):
            return


def _local(name: str) -> str:
    return name.rpartition("}")[2]


def extract_xml(data: bytes, builder: DocumentBuilder, max_depth: int) -> None:
    try:
        root = defusedxml.ElementTree.fromstring(data, forbid_dtd=True)
    except defusedxml.DefusedXmlException as error:
        raise Unsupported("document type declarations and entities are not processed") from error
    except ParseError as error:
        raise Malformed(f"the content is not well-formed XML ({error.code})") from error
    pending: list[tuple[str, Element, int]] = [(f"/{_local(root.tag)}[1]", root, 1)]
    while pending:
        path, element, depth = pending.pop()
        if depth > max_depth:
            raise _too_deep(max_depth)
        locals_ = [_local(name) for name in element.attrib]
        seen: dict[str, int] = {}
        for local, value in zip(locals_, element.attrib.values(), strict=True):
            seen[local] = seen.get(local, 0) + 1
            position = f"[{seen[local]}]" if locals_.count(local) > 1 else ""
            if not builder.add("attribute", value, path=f"{path}/@{local}{position}"):
                return
        own = clean("".join([element.text or "", *(child.tail or "" for child in element)]))
        if not builder.add("element", own, path=path):
            return
        children = list(element)
        if children:
            builder.node(path, "element", len(children))
        positions: dict[str, int] = {}
        named = []
        for child in children:
            local = _local(child.tag)
            positions[local] = positions.get(local, 0) + 1
            named.append((f"{path}/{local}[{positions[local]}]", child, depth + 1))
        pending.extend(reversed(named))
