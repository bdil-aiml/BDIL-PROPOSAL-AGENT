"""Scoped deterministic assembly polish and advisory QA, separate from prose validation."""
from collections import Counter
import re
from lxml import etree
from .assembly_contracts import PolishV1

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
NS = {'w': W}


def _property(parent, name):
    node = parent.find(f'w:{name}', NS)
    if node is None:
        node = etree.Element(f'{{{W}}}{name}')
        order = ['pStyle', 'keepNext', 'keepLines', 'pageBreakBefore', 'framePr', 'widowControl', 'numPr', 'suppressLineNumbers', 'pBdr', 'shd', 'tabs', 'suppressAutoHyphens', 'kinsoku', 'wordWrap', 'overflowPunct', 'topLinePunct', 'autoSpaceDE', 'autoSpaceDN', 'bidi', 'adjustRightInd', 'snapToGrid', 'spacing', 'ind', 'contextualSpacing', 'mirrorIndents', 'suppressOverlap', 'jc', 'textDirection', 'textAlignment', 'textboxTightWrap', 'outlineLvl', 'divId', 'cnfStyle', 'rPr', 'sectPr', 'pPrChange']
        rank = order.index(name) if name in order else len(order)
        position = next((i for i, child in enumerate(parent) if etree.QName(child).localname in order and order.index(etree.QName(child).localname) > rank), len(parent))
        parent.insert(position, node)
    return node


def polish_paragraph(paragraph, rule, *, cell=None):
    rule = PolishV1.model_validate(rule)
    properties = paragraph.find('w:pPr', NS)
    if properties is None:
        properties = etree.Element(f'{{{W}}}pPr'); paragraph.insert(0, properties)
    if rule.role == 'heading':
        _property(properties, 'keepNext').set(f'{{{W}}}val', '1')
    if rule.role == 'body':
        _property(properties, 'widowControl').set(f'{{{W}}}val', '1')
    if rule.max_spacing_twips is not None:
        spacing = properties.find('w:spacing', NS)
        if spacing is not None:
            for field in ('before', 'after'):
                value = spacing.get(f'{{{W}}}{field}')
                if value is not None and value.isdigit() and int(value) > rule.max_spacing_twips:
                    spacing.set(f'{{{W}}}{field}', str(rule.max_spacing_twips))
    if rule.horizontal:
        _property(properties, 'jc').set(f'{{{W}}}val', rule.horizontal)
    if cell is not None and rule.vertical:
        props = cell.find('w:tcPr', NS)
        if props is None:
            props = etree.Element(f'{{{W}}}tcPr'); cell.insert(0, props)
        _property(props, 'vAlign').set(f'{{{W}}}val', rule.vertical)


def text_quality(values):
    """Advisory only. Counts surplus occurrences; no semantic rewrite or severity policy."""
    texts = [str(v) for v in values if str(v).strip()]
    sentences = [s.strip().casefold() for t in texts for s in re.split(r'(?<=[.!?])\s+', t) if s.strip()]
    openings = [' '.join(t.casefold().split()[:5]) for t in texts if len(t.split()) >= 5]
    result = []
    for code, seq in [('DUPLICATE_PROSE', sentences), ('REPEATED_OPENING_PHRASE', openings)]:
        count = sum(n - 1 for n in Counter(seq).values() if n > 1)
        if count:
            result.append({'code': code, 'duplicate_count': count, 'advisory': True})
    return result


def paragraph_quality(paragraph, rule):
    rule = PolishV1.model_validate(rule)
    findings = []
    if not ''.join(paragraph.xpath('.//w:t/text()', namespaces=NS)).strip():
        findings.append('EMPTY_GENERATED_PARAGRAPH')
    spacing = paragraph.find('w:pPr/w:spacing', NS)
    if spacing is not None and rule.max_spacing_twips is not None:
        if any((spacing.get(f'{{{W}}}{k}') or '').isdigit() and int(spacing.get(f'{{{W}}}{k}')) > rule.max_spacing_twips for k in ('before', 'after')):
            findings.append('EXCESSIVE_PARAGRAPH_GAP')
    keep = paragraph.find('w:pPr/w:keepNext', NS)
    if rule.role == 'heading' and (keep is None or keep.get(f'{{{W}}}val') in ('0', 'false', 'off')):
        findings.append('HEADING_ORPHAN_RISK')
    return findings
