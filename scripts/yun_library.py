"""Build the local text library of the Yun et al. 2024 extraction reference from PubMed Central.

Each article the reference names is fetched as JATS XML from Europe PMC, or from NCBI when Europe PMC refuses it, and
written as UTF-8 text with its title, abstract, body, tables and back matter, leaving out the reference list. Articles
go into one folder per split with a metadata JSONL file beside it, ready for a run with corpus local_text. The raw
XML is kept so the conversion can be repeated without downloading again.
"""
import argparse
import json
from pathlib import Path
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

SOURCES = ('https://www.ebi.ac.uk/europepmc/webservices/rest/PMC{}/fullTextXML',
           'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={}&retmode=xml')
AGENT = 'canary-evaluation'
NESTED = ('sec', 'app', 'app-group', 'boxed-text')


def text(node: ET.Element | None) -> str:
    """The node's text with whitespace collapsed."""
    return ' '.join(''.join(node.itertext()).split()) if node is not None else ''


def table(wrap: ET.Element) -> str:
    """A table as its label, caption, one tab-separated line per row and its footnotes."""
    lines = [text(wrap.find(part)) for part in ('label', 'caption') if wrap.find(part) is not None]
    lines += ['\t'.join(text(cell) for cell in row if cell.tag in ('td', 'th')) for row in wrap.iter('tr')]
    lines += [text(foot) for foot in wrap.iter('table-wrap-foot')]
    return '\n'.join(line for line in lines if line)


def section(node: ET.Element, out: list[str]) -> None:
    """Append the readable text of a section and everything nested in it, leaving out reference lists."""
    for child in node:
        if child.tag == 'title':
            out.append('\n' + text(child))
        elif child.tag == 'p':
            for wrap in child.findall('.//table-wrap'):
                out.append(table(wrap))
                for part in list(wrap):
                    wrap.remove(part)
            out.append(text(child))
        elif child.tag == 'table-wrap':
            out.append(table(child))
        elif child.tag in NESTED:
            section(child, out)
        elif child.tag == 'preformat':
            out.append('\n'.join(' '.join(line.split()) for line in ''.join(child.itertext()).splitlines()))
        elif child.tag != 'ref-list':
            out.append(text(child))


def author(contrib: ET.Element) -> str:
    """A contributor's name: given names and surname, a name written as one string, or a group's name."""
    name = contrib.find('name')
    if name is not None:
        return ' '.join(filter(None, (text(name.find('given-names')), text(name.find('surname')))))
    return text(contrib.find('string-name')) or text(contrib.find('collab'))


def convert(raw: bytes) -> tuple[str, dict]:
    """The article's text and its metadata: title, DOI, year, authors and abstract."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as error:
        raise ValueError(f'Malformed XML: {error}') from error
    root = root.find('article') if root.tag == 'pmc-articleset' else root
    if root is None or root.find('front/article-meta') is None:
        raise ValueError('No article metadata')
    meta = root.find('front/article-meta')
    title = text(meta.find('title-group/article-title'))
    parts = []
    for node in meta.findall('abstract'):
        if node.get('abstract-type') in ('graphical', 'teaser'):
            continue
        lines: list[str] = []
        section(node, lines)
        parts.append('\n'.join(line.strip() for line in lines if line.strip()))
    abstract = '\n'.join(part for part in parts if part)
    doi = next((i.text.strip() for i in meta.findall('article-id') if i.get('pub-id-type') == 'doi' and i.text), None)
    year = next((int(d.find('year').text) for d in meta.findall('pub-date')
                 if d.find('year') is not None and (d.find('year').text or '').strip().isdigit()), None)
    authors = [name for c in meta.findall('contrib-group/contrib') if c.get('contrib-type') in (None, 'author')
               for name in [author(c)] if name]
    body = [title, '', 'Abstract', abstract]
    for part in ('body', 'back'):
        if root.find(part) is not None:
            section(root.find(part), body)
    body += [table(wrap) for wrap in root.findall('floats-group/table-wrap')]
    return '\n'.join(body).strip() + '\n', {'title': title, 'doi': doi, 'year': year, 'authors': authors, 'abstract': abstract or None}


def fetch(pmcid: str, attempts: int = 6) -> tuple[bytes, str]:
    """The article's XML and the source that supplied it, trying each source with backoff."""
    errors = []
    for source in SOURCES:
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(urllib.request.Request(source.format(pmcid), headers={'User-Agent': AGENT}), timeout=60) as response:
                    raw = response.read()
                convert(raw)
                return raw, source.split('/')[2]
            except ValueError as error:
                errors.append(f'{source.split("/")[2]}: {error}')
                break
            except OSError as error:
                errors.append(f'{source.split("/")[2]}: {type(error).__name__}: {error}')
                time.sleep(5 * 2 ** attempt)
    raise ValueError('; '.join(errors[-2:]))


def build(reference: Path, out: Path) -> dict:
    """Fetch, convert and write every article the reference names, by split, and report what each split holds."""
    splits: dict[str, set[str]] = {}
    for row in json.loads(reference.read_text(encoding='utf-8')):
        splits.setdefault(row['split'], set()).add(str(row['pmcid']))
    raw_dir = out / 'raw'
    raw_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {'splits': {}, 'failed': [], 'abstract_only': []}
    for split, ids in sorted(splits.items()):
        target = out / split.lower()
        target.mkdir(exist_ok=True)
        metadata = []
        for pmcid in sorted(ids, key=int):
            raw_path = raw_dir / f'PMC{pmcid}.xml'
            try:
                if not raw_path.is_file():
                    raw, _ = fetch(pmcid)
                    raw_path.write_bytes(raw)
                    time.sleep(1)
                body, fields = convert(raw_path.read_bytes())
            except ValueError as error:
                report['failed'].append({'pmcid': pmcid, 'split': split, 'error': str(error)})
                continue
            root = ET.fromstring(raw_path.read_bytes())
            article = root.find('article') if root.tag == 'pmc-articleset' else root
            if article.find('body') is None:
                report['abstract_only'].append({'pmcid': pmcid, 'split': split})
            (target / f'PMC{pmcid}.txt').write_text(body, encoding='utf-8')
            metadata.append({'file': f'PMC{pmcid}.txt', **fields})
        (out / f'{split.lower()}-metadata.jsonl').write_text(''.join(json.dumps(m, ensure_ascii=False) + '\n' for m in metadata), encoding='utf-8')
        report['splits'][split] = {'articles': len(ids), 'written': len(metadata)}
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('reference', type=Path, help='evaluation/data/annotated_rct_dataset.json from the pinned Yun et al. checkout')
    parser.add_argument('out', type=Path, help='library folder, outside the reference checkout and the Canary data root')
    args = parser.parse_args()
    report = build(args.reference, args.out)
    sys.stdout.write(json.dumps(report, indent=1) + '\n')
    return 1 if report['failed'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
