"""Validate the GitHub-only development archive under docs/development-archive.

Stdlib only. Checks the versioned INDEX.json, the per-entry Markdown contract,
evidence file:line references, commit presence and dates, Markdown link
resolution, private-material patterns, and that no runtime source references
the archive.

Usage:
    python tools/check_development_archive.py
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

SCHEMA = 'ls5-development-archive/1'
INDEX_NAME = 'INDEX.json'
ARCHIVE_REL = 'docs/development-archive'
CATEGORY_STATUS = {
    'adopted': {'current'},
    'tested': {'opt_in'},
    'retired': {'retired'},
    'research': {'isolated'},
}
REQUIRED_FIELDS = ('id', 'path', 'title', 'category', 'status', 'verified',
                   'commits', 'evidence', 'en_summary')
REQUIRED_HEADINGS = (
    '## 問題',
    '## 原則',
    '## 試過與失敗',
    '## 決策',
    '## 目前狀態',
    '## 授權與來源',
    '## 證據',
    '## 相關',
    '## English summary',
)
METADATA_ROWS = ('| 分類 |', '| 狀態 |', '| 驗證日期 |', '| 授權 |')
MIN_ENTRIES = 8
MAX_ENTRIES = 12
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
COMMIT_RE = re.compile(r'^[0-9a-f]{7,40}$')
EVIDENCE_RE = re.compile(
    r'^(?P<path>[A-Za-z0-9_./-]+\.(?:py|js|json|md|cmd))'
    r'(?::(?P<start>\d+)(?:-(?P<end>\d+))?)?$'
)
LINK_RE = re.compile(r'\[[^\]]+\]\(([^)]+)\)')
HEADING_RE = re.compile(r'^(#{1,6})\s+(.*)$')
RUNTIME_FILES = ('studio.py', 'server.py', 'onboarding.py', 'i18n.py')
RUNTIME_DIRS = ('web', 'production')
RUNTIME_SUFFIXES = {'.py', '.js', '.json', '.css', '.html', '.mjs'}
PRIVATE_PATTERNS = (
    ('absolute drive path', re.compile(r'(?<![A-Za-z])[A-Za-z]:[\\/]')),
    ('UNC path', re.compile(r'\\\\[A-Za-z0-9_.-]+\\')),
    ('local worktree path', re.compile(r'\.local[\\/]|\.worktrees')),
    ('credential-like token', re.compile(r'\b(?:sk|ghp|github_pat)_[A-Za-z0-9_]{8,}')),
    ('bearer token', re.compile(r'\bBearer\s+[A-Za-z0-9._-]{8,}')),
    ('loopback address', re.compile(r'\b127\.0\.0\.1\b')),
    ('private network address', re.compile(r'\b(?:10\.\d{1,3}|192\.168)\.\d{1,3}\.\d{1,3}\b')),
    ('insecure http link', re.compile(r'http://')),
    ('user profile path', re.compile(r'[A-Za-z]:[\\\\/][Uu]sers[\\\\/]')),
    ('dispatch identifier', re.compile(r'\\b(?:ctx|task|msg)_[0-9a-f]{6,}\\b')),
)
CJK = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')


class Checker:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.archive = self.root / ARCHIVE_REL
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.stats = {'entries': 0, 'evidence': 0, 'commits': 0,
                      'relative_links': 0, 'external_links': 0, 'anchors': 0}
        self.headings_cache: dict[Path, set[str]] = {}
        self._git_ok: bool | None = None
        self._head_date: str | None = None

    # ------------------------------------------------------------------ git
    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(['git', '-C', str(self.root), *args],
                              capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=60)

    @property
    def git_ok(self) -> bool:
        if self._git_ok is None:
            try:
                probe = self.git('rev-parse', '--is-inside-work-tree')
                self._git_ok = probe.returncode == 0 and probe.stdout.strip() == 'true'
            except (OSError, subprocess.SubprocessError):
                self._git_ok = False
            if not self._git_ok:
                self.warnings.append('git is unavailable; commit and date checks were skipped')
        return self._git_ok

    def commit_date(self, sha: str) -> str | None:
        result = self.git('show', '-s', '--format=%ad', '--date=short', sha)
        if result.returncode != 0:
            return None
        return result.stdout.strip()

    def commit_in_history(self, sha: str) -> bool:
        return self.git('merge-base', '--is-ancestor', sha, 'HEAD').returncode == 0

    @property
    def head_date(self) -> str | None:
        if self._head_date is None and self.git_ok:
            self._head_date = self.commit_date('HEAD')
        return self._head_date

    # ----------------------------------------------------------- markdown
    @staticmethod
    def slug(text: str) -> str:
        text = re.sub(r'\x60([^\x60]*)\x60', r'\1', text)
        text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
        text = re.sub(r'[*_~]', '', text)
        text = text.strip().lower()
        text = re.sub(r'[^\w\u3400-\u9fff\- ]', '', text)
        return text.replace(' ', '-')

    def headings(self, path: Path) -> set[str]:
        if path not in self.headings_cache:
            found: set[str] = set()
            try:
                text = path.read_text(encoding='utf-8')
            except OSError:
                text = ''
            for line in text.splitlines():
                match = HEADING_RE.match(line)
                if match:
                    found.add(self.slug(match.group(2)))
            self.headings_cache[path] = found
        return self.headings_cache[path]

    def check_links(self, path: Path, text: str) -> None:
        label = path.relative_to(self.root).as_posix()
        for raw in LINK_RE.findall(text):
            target = raw.strip()
            if not target:
                continue
            if target.startswith('#'):
                anchor = target[1:]
                if anchor and anchor not in self.headings(path):
                    self.errors.append(f'{label}: missing anchor {target}')
                else:
                    self.stats['anchors'] += 1
                continue
            if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', target):
                if not target.lower().startswith('https://'):
                    self.errors.append(f'{label}: external link must use https: {target}')
                else:
                    self.stats['external_links'] += 1
                continue
            file_part, _, anchor = target.partition('#')
            if not file_part:
                continue
            resolved = (path.parent / unquote(file_part)).resolve()
            try:
                resolved.relative_to(self.root)
            except ValueError:
                self.errors.append(f'{label}: link escapes the repository: {target}')
                continue
            if not resolved.exists():
                self.errors.append(f'{label}: link target does not exist: {target}')
                continue
            self.stats['relative_links'] += 1
            if anchor and resolved.suffix == '.md' and anchor not in self.headings(resolved):
                self.errors.append(f'{label}: link anchor does not exist: {target}')

    # -------------------------------------------------------------- checks
    def scan_private(self, path: Path, text: str) -> None:
        label = path.relative_to(self.root).as_posix()
        for name, pattern in PRIVATE_PATTERNS:
            match = pattern.search(text)
            if match:
                self.errors.append(f'{label}: forbidden {name}: {match.group(0)!r}')

    def check_runtime_references(self) -> None:
        targets: list[Path] = []
        for name in RUNTIME_FILES:
            candidate = self.root / name
            if candidate.is_file():
                targets.append(candidate)
        for name in RUNTIME_DIRS:
            folder = self.root / name
            if folder.is_dir():
                targets.extend(p for p in folder.rglob('*')
                               if p.is_file() and p.suffix in RUNTIME_SUFFIXES)
        for path in targets:
            try:
                text = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            if 'development-archive' in text:
                self.errors.append(
                    f'{path.relative_to(self.root).as_posix()}: runtime source references '
                    'the GitHub-only archive; keep it out of the software payload')

    def check_evidence(self, label: str, entries: list[str], text: str) -> None:
        for reference in entries:
            match = EVIDENCE_RE.match(reference)
            if not match:
                self.errors.append(f'{label}: malformed evidence reference: {reference}')
                continue
            path = self.root / match.group('path')
            if not path.is_file():
                self.errors.append(f'{label}: evidence file does not exist: {reference}')
                continue
            if reference not in text:
                self.errors.append(f'{label}: evidence reference is not cited in the entry: {reference}')
            self.stats['evidence'] += 1
            if match.group('start') is None:
                continue
            try:
                total = len(path.read_text(encoding='utf-8', errors='replace').splitlines())
            except OSError:
                continue
            start = int(match.group('start'))
            end = int(match.group('end') or start)
            if start < 1 or end < start or end > total:
                self.errors.append(
                    f'{label}: evidence line outside {total} lines: {reference}')

    def check_commits(self, label: str, commits: list[str], text: str,
                      verified: str) -> None:
        dates: list[str] = []
        for sha in commits:
            if not COMMIT_RE.match(sha):
                self.errors.append(f'{label}: malformed commit id: {sha}')
                continue
            self.stats['commits'] += 1
            if sha not in text:
                self.errors.append(f'{label}: commit is not cited in the entry: {sha}')
            if not self.git_ok:
                continue
            if not self.commit_in_history(sha):
                self.warnings.append(
                    f'{label}: commit {sha} is recorded provenance from the internal history; '
                    'it is not present in this exported repository history')
                continue
            date = self.commit_date(sha)
            if date:
                dates.append(date)
        if not self.git_ok:
            return
        if not dates:
            return
        if verified not in dates:
            self.errors.append(
                f'{label}: verified date {verified} is not a cited commit date '
                f'(cited: {sorted(set(dates))})')
        if self.head_date and verified > self.head_date:
            self.errors.append(
                f'{label}: verified date {verified} is after HEAD commit date {self.head_date}')

    def load_index(self) -> dict:
        path = self.archive / INDEX_NAME
        if not path.is_file():
            self.errors.append(f'{ARCHIVE_REL}/{INDEX_NAME}: missing')
            return {}
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError) as error:
            self.errors.append(f'{ARCHIVE_REL}/{INDEX_NAME}: unreadable: {error}')
            return {}
        if not isinstance(payload, dict):
            self.errors.append(f'{ARCHIVE_REL}/{INDEX_NAME}: root must be an object')
            return {}
        if payload.get('schema') != SCHEMA:
            self.errors.append(f'{ARCHIVE_REL}/{INDEX_NAME}: schema must be {SCHEMA!r}')
        if not isinstance(payload.get('version'), str) or not payload['version'].strip():
            self.errors.append(f'{ARCHIVE_REL}/{INDEX_NAME}: version must be a non-empty string')
        if payload.get('distribution') != 'github-only':
            self.errors.append(f'{ARCHIVE_REL}/{INDEX_NAME}: distribution must be github-only')
        if not isinstance(payload.get('entries'), list):
            self.errors.append(f'{ARCHIVE_REL}/{INDEX_NAME}: entries must be a list')
            return payload
        return payload

    def check(self) -> dict:
        if not self.archive.is_dir():
            self.errors.append(f'{ARCHIVE_REL}: directory is missing')
            return {'ok': False, 'errors': self.errors, 'warnings': self.warnings,
                    'stats': self.stats}
        index = self.load_index()
        entries = index.get('entries') if isinstance(index.get('entries'), list) else []
        self.stats['entries'] = len(entries)
        if not MIN_ENTRIES <= len(entries) <= MAX_ENTRIES:
            self.errors.append(
                f'entry count {len(entries)} is outside {MIN_ENTRIES}..{MAX_ENTRIES}')
        readme = self.archive / 'README.md'
        readme_text = readme.read_text(encoding='utf-8') if readme.is_file() else ''
        if not readme.is_file():
            self.errors.append(f'{ARCHIVE_REL}/README.md: missing')
        else:
            self.scan_private(readme, readme_text)
            self.check_links(readme, readme_text)
        index_text = (self.archive / INDEX_NAME).read_text(encoding='utf-8') \
            if (self.archive / INDEX_NAME).is_file() else ''
        self.scan_private(self.archive / INDEX_NAME, index_text)
        indexed_paths: list[str] = []
        ids: set[str] = set()
        for position, entry in enumerate(entries, start=1):
            label = f'entry #{position}'
            if not isinstance(entry, dict):
                self.errors.append(f'{label}: must be an object')
                continue
            missing = [field for field in REQUIRED_FIELDS if field not in entry]
            if missing:
                self.errors.append(f'{label}: missing fields {missing}')
                continue
            label = f'{entry["id"]}'
            identifier = entry['id']
            if not isinstance(identifier, str) or not re.match(r'^[a-z0-9][a-z0-9-]{2,63}$', identifier):
                self.errors.append(f'{label}: id must be lower-case kebab-case')
                continue
            if identifier in ids:
                self.errors.append(f'{label}: duplicate id')
            ids.add(identifier)
            category = entry['category']
            status = entry['status']
            if category not in CATEGORY_STATUS:
                self.errors.append(f'{label}: unknown category {category!r}')
            elif status not in CATEGORY_STATUS[category]:
                self.errors.append(
                    f'{label}: status {status!r} is not valid for category {category!r}')
            if not isinstance(entry['title'], str) or not entry['title'].strip():
                self.errors.append(f'{label}: title must be a non-empty string')
            if not isinstance(entry['en_summary'], str) or len(entry['en_summary'].strip()) < 40:
                self.errors.append(f'{label}: en_summary must be a sentence-level string')
            elif CJK.search(entry['en_summary']):
                self.errors.append(f'{label}: en_summary must not contain Chinese text')
            verified = entry['verified']
            if not isinstance(verified, str) or not DATE_RE.match(verified):
                self.errors.append(f'{label}: verified must be a YYYY-MM-DD date')
                verified = ''
            else:
                try:
                    _dt.date.fromisoformat(verified)
                except ValueError:
                    self.errors.append(f'{label}: verified is not a real date: {verified}')
            commits = entry['commits']
            if not isinstance(commits, list) or not commits:
                self.errors.append(f'{label}: commits must be a non-empty list')
                commits = []
            evidence = entry['evidence']
            if not isinstance(evidence, list) or not evidence:
                self.errors.append(f'{label}: evidence must be a non-empty list')
                evidence = []
            entry_path = self.root / entry['path']
            if not isinstance(entry['path'], str) or not entry['path'].startswith(ARCHIVE_REL + '/entries/'):
                self.errors.append(f'{label}: path must live under {ARCHIVE_REL}/entries/')
                continue
            resolved = entry_path.resolve()
            try:
                resolved.relative_to(self.archive.resolve())
            except ValueError:
                self.errors.append(f'{label}: entry path escapes the archive directory')
                continue
            indexed_paths.append(entry['path'])
            if not resolved.is_file():
                self.errors.append(f'{label}: entry markdown is missing: {entry["path"]}')
                continue
            text = resolved.read_text(encoding='utf-8')
            self.scan_private(resolved, text)
            self.check_links(resolved, text)
            first_line = next((line for line in text.splitlines() if line.strip()), '')
            if first_line.strip() != '# ' + entry['title'].strip():
                self.errors.append(f'{label}: first heading must be the title')
            for heading in REQUIRED_HEADINGS:
                if heading not in text:
                    self.errors.append(f'{label}: missing heading {heading!r}')
            for row in METADATA_ROWS:
                if row not in text:
                    self.errors.append(f'{label}: missing metadata row {row!r}')
            if f'entries/{Path(entry["path"]).name}' not in readme_text:
                self.errors.append(f'{label}: README index table does not link the entry')
            self.check_evidence(label, evidence, text)
            if verified:
                self.check_commits(label, commits, text, verified)
        actual = sorted(p.name for p in (self.archive / 'entries').glob('*.md')) \
            if (self.archive / 'entries').is_dir() else []
        expected = sorted(Path(p).name for p in indexed_paths)
        if actual != expected:
            self.errors.append(
                'entries directory and INDEX.json differ: '
                f'indexed={expected} present={actual}')
        self.check_runtime_references()
        root_readme = self.root / 'README.md'
        if root_readme.is_file() and ARCHIVE_REL + '/README.md' not in root_readme.read_text(encoding='utf-8'):
            self.errors.append('README.md: repository README does not link ' + ARCHIVE_REL + '/README.md')
        for warning in self.warnings:
            print(f'warning: {warning}')
        for error in self.errors:
            print(f'error: {error}', file=sys.stderr)
        return {'ok': not self.errors, 'errors': self.errors,
                'warnings': self.warnings, 'stats': self.stats}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Validate the GitHub-only development archive.')
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1],
                        help='repository root (default: the parent of tools/)')
    args = parser.parse_args(argv)
    checker = Checker(args.root)
    result = checker.check()
    stats = result['stats']
    print(f"entries: {stats['entries']}  evidence refs: {stats['evidence']}  "
          f"commits: {stats['commits']}  relative links: {stats['relative_links']}  "
          f"https links: {stats['external_links']}")
    if not result['ok']:
        print(f"FAIL: {len(result['errors'])} error(s)", file=sys.stderr)
        return 1
    print('OK: development archive structure, evidence, dates and links are valid')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
