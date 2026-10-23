"""Independent, read-only residual audit, deliberately not the token scanner.

Walks XML paragraphs (including tables and textboxes) with stdlib ElementTree;
delimiter scanning reports unknown forms as well as unresolved certified IDs.
This is placement evidence only, never a factual validator.
"""
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
ALTERNATES = {
    "UDYAM_REGISTRATION_NUMBER, IF APPLICABLE",
    "SECURITY_CLASSIFICATION — e.g., Restricted / Company Confidential",
}


def audit_residual_placeholders(path: Path, certified_ids=()) -> dict:
    residuals = []
    parts = []
    known = set(certified_ids)
    with ZipFile(path) as archive:
        for part in archive.namelist():
            name = part.removeprefix("word/")
            if not part.startswith("word/") or not (
                name == "document.xml" or
                any(name.startswith(p) and name[len(p):-4].isdigit()
                    and name.endswith(".xml") for p in ("header", "footer"))
            ):
                continue
            parts.append(part)
            root = ET.fromstring(archive.read(part))
            for index, paragraph in enumerate(root.iter(W + "p")):
                # Nested textbox paragraphs are audited separately.
                def texts(node):
                    for child in node:
                        if child.tag == W + "p":
                            continue
                        if child.tag == W + "t":
                            yield child.text or ""
                        else:
                            yield from texts(child)
                visible = "".join(texts(paragraph))
                for opening, closing in (("{{", "}}"), ("[", "]")):
                    cursor = 0
                    while (start := visible.find(opening, cursor)) >= 0:
                        end = visible.find(closing, start + len(opening))
                        if end < 0:
                            if opening == "{{":
                                residuals.append(dict(part=part, paragraph=index, kind="UNKNOWN", token="UNCLOSED_MUSTACHE"))
                            break
                        token = visible[start + len(opening):end].strip()
                        cursor = end + len(closing)
                        if opening == "[" and token not in known | ALTERNATES and not (
                            "_" in token and any(c.isupper() for c in token)
                        ):
                            continue  # citations and prose brackets are not fields
                        kind = "ALTERNATE" if token in ALTERNATES else "CERTIFIED" if token in known else "UNKNOWN"
                        residuals.append(dict(part=part, paragraph=index, kind=kind, token=token))
    return {"parts": parts, "residuals": residuals,
            "counts": {kind: sum(r["kind"] == kind for r in residuals)
                       for kind in ("CERTIFIED", "ALTERNATE", "UNKNOWN")}}
