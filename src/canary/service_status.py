"""Read-only runtime discovery, distinct from login and scientific readiness."""
from pathlib import Path
import os
import shutil
import subprocess
from typing import TypedDict

from .codex_execution import ExecutionStatus


class PdfExtractionStatus(TypedDict):
    engine: str
    layout_preserved: bool
    concurrent_pdf_conversions: int
    capacity_scope: str
    skip_superseded_copies: bool


class SourceReadStatus(TypedDict):
    simple_queries: str
    complex_patterns: str


class SourceConfiguration(TypedDict):
    local_text: bool
    epo: bool
    legaldatahunter: bool


class ServiceStatus(TypedDict):
    service: str
    data_directory: str
    dashboard_enabled: bool
    codex: dict
    pdf_extraction: PdfExtractionStatus
    source_reads: SourceReadStatus
    source_configuration: SourceConfiguration
    execution: ExecutionStatus
    readiness_note: str


def service_status(root: Path, dashboard_enabled: bool, *, execution=None) -> ServiceStatus:
    from .source_adapters import epo_configured, legaldatahunter_configured

    try:
        epo = epo_configured(root)
    except (OSError, ValueError):
        epo = False
    try:
        legaldatahunter = legaldatahunter_configured(root)
    except (OSError, ValueError):
        legaldatahunter = False
    executable = shutil.which('codex')
    version = None
    if executable:
        try:
            version = subprocess.run([executable, '--version'], capture_output=True,
                                     text=True, check=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return {'service': 'available', 'data_directory': str(Path(root).resolve()),
            'dashboard_enabled': dashboard_enabled,
            'codex': {'available': bool(executable and version), 'version': version},
            'execution': execution or {'backend': 'shared_codex_app_server', 'running': False,
                                       'active_shared_sessions': 0, 'active_exec_sessions': 0},
            'pdf_extraction': {'engine': 'pdftotext' if shutil.which('pdftotext') else 'pypdf',
                               'layout_preserved': bool(shutil.which('pdftotext')),
                               'concurrent_pdf_conversions': 1, 'capacity_scope': 'service_data_directory',
                               'skip_superseded_copies': True},
            'source_reads': {'simple_queries': 'api_process', 'complex_patterns': 'isolated_worker'},
            'source_configuration': {'local_text': any(os.environ.get('CANARY_LOCAL_TEXT_ROOTS', '').split(os.pathsep)),
                                     'epo': epo, 'legaldatahunter': legaldatahunter},
            'readiness_note': 'Runtime availability only. See /api/auth/status for login; model access and source availability are checked during research.'}
