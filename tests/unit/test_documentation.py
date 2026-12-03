"""Verify that the README's document index resolves in the checked-out repository."""
from pathlib import Path
import re


def test_readme_document_index_links_exist():
    root = Path(__file__).resolve().parents[2]
    readme = (root / 'README.md').read_text(encoding='utf-8')
    index = readme.split('## Document Index\n', 1)[1].split('\n## ', 1)[0]
    links = re.findall(r'\]\(([^)]+)\)', index)
    assert links
    for target in links:
        if '://' not in target:
            assert (root / target.split('#', 1)[0]).exists(), target
