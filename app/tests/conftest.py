"""Shared test setup: the local model list cache of the API settings window goes to a
temporary folder, so one test's list never pre-fills another test's dialog."""
import gc
import os
import pytest

# No test may ever turn the PC (or a Windows build runner) off: the shutdown request of
# v2.6 is a no-op while this is set, whatever a test does.
os.environ['NOVEL_TRANSLATOR_NO_SHUTDOWN'] = '1'


@pytest.fixture(autouse=True)
def _isolated_local_models_cache(tmp_path, monkeypatch):
    try:
        from novel_translator.ui import api_dialog
    except Exception:          # a test run without Qt still works
        yield; return
    monkeypatch.setattr(api_dialog, 'LOCAL_MODELS_CACHE_DIR', tmp_path)
    try:
        # The refinement window remembers its size and place (v2.6.2): one test's window
        # never sets the size another test's window opens with.
        from novel_translator.ui import refinement_run_dialog
        monkeypatch.setattr(refinement_run_dialog, 'DATA_DIR', tmp_path / 'window-state')
    except Exception:
        pass
    try:
        # 이전 작업 이어 열기 (v2.6.8): one test's unfinished-work note never reaches another test.
        from novel_translator import resume_work
        monkeypatch.setattr(resume_work, 'DATA_DIR', tmp_path / 'resume')
    except Exception:
        pass
    yield


def pytest_configure(config):
    config.addinivalue_line('markers', 'overview: the test exercises the automatic 작품 개요 step')


@pytest.fixture(autouse=True)
def _isolated_book_overviews(tmp_path, monkeypatch, request):
    """작품 개요 (2026-12): stored in a temporary folder. Tests written before the overview
    existed check the speech-table requests exactly, so the automatic overview step is off
    for them; tests marked `overview` run it."""
    try:
        from novel_translator import book_overview
    except Exception:
        yield; return
    store_dir = tmp_path / 'overviews'
    real_init = book_overview.OverviewStore.__init__
    monkeypatch.setattr(book_overview.OverviewStore, '__init__', lambda self, base: real_init(self, store_dir))
    if request.node.get_closest_marker('overview') is None:
        try:
            from novel_translator.ui import main_window
            monkeypatch.setattr(main_window.MainWindow, '_overview_request', lambda self, *a, **k: None)
        except Exception:
            pass
    yield


@pytest.fixture(autouse=True)
def _collect_qt_garbage_on_the_main_thread():
    """Free each test's leftover Qt objects here, on the main thread. Left to Python's cyclic
    garbage collector they may be freed later on whatever thread happens to run it (a later
    test's provider thread), and PySide 6.12 then crashes the whole test run when it hands
    the deletion back to the main thread (Shiboken::BindingManager::runDeletionInMainThread)."""
    yield
    gc.collect()
